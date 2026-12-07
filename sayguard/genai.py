"""In-process GenAI LLM client (HailoRT-GenAI) for Qwen2.5 on ASUS UGen300.

The same interface as LLMClient (available(), status(), chat(messages, fmt, ...), close()). It runs on the one
VDevice of the process through ChipSession (docs/INTERFACES.md section 8): get_session().attach("llm", build,
release) on the first request, then handle.run(fn) for every request, so that a failure of the chip is reported to
the session only after the model has left the request's frame. Until the first request, status() says "idle".

The calls to hailo_platform.genai are LLM(vdevice, hef), clear_context(), generate(messages, temperature=,
max_generated_tokens=) read token by token, and release(). hailo/probe_share.py makes the same calls on the chip with
generate_all instead of generate; chat() explains why it streams.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time

from . import codes

log = logging.getLogger("sayguard.genai")

# What the model leaves at the end of a reply (seen with generate_all in task #16, and as the last token of generate in
# #23): without removing it json.loads fails on every reply and the rule parser silently falls back to its plain rules.
END_OF_TURN = ("<|im_end|>", "<|endoftext|>")

# HailoRT's own failures reach Python as HailoRTException or one of its subclasses (pyhailort turns every hailo_status
# into one), and those are the chip's. Not this one: it is the request's (a prompt longer than the model's context,
# an argument the model refuses), and it fails the same way every time.
NOT_THE_CHIPS = ("HailoRTInvalidArgumentException",)


def is_chip_failure(e: BaseException) -> bool:
    """True for an error of a chip call that the session must hear about (it may drop and reopen the VDevice, which
    stops the detector for a moment). Anything that is not a HailoRTException (a token that is not valid UTF-8, a
    Python error) and the request's own errors (NOT_THE_CHIPS) are raised to the caller without that. Told apart by
    class name, as chip_session does, so that this module does not import hailo_platform."""
    names = {c.__name__ for c in type(e).__mro__}
    return "HailoRTException" in names and type(e).__name__ not in NOT_THE_CHIPS


# Reading the reply (task #26). One read() of LLMGeneratorCompletion keeps Python's GIL while it waits for the next
# token, so reading token by token still left the other threads of the process (the detector's loop, the cameras, the
# server) almost no time while the model was generating: on the chip the detector all but stopped for the whole reply.
# A read now waits at most READ_POLL_MS; when no token is ready yet it gives up (HailoRTTimeout, which is not a
# failure here) and the thread sleeps READ_GAP_S without the GIL before it asks again. The tokens are the same.
READ_POLL_MS = 5
READ_GAP_S = 0.02
TOKEN_WAIT_S = 10.0     # no token for this long is the chip's timeout, as with read()'s own default wait before


def read_tokens(stream, deadline: float, limit: float):
    """Yield the tokens of a generate() stream until the model is done, polling as above. No token for TOKEN_WAIT_S
    raises HailoRT's timeout (a failure of the chip, for the session). Raises TimeoutError once time.monotonic() is
    past `deadline` (`limit` is only for the message); leaving early lets the reply go."""
    last = time.monotonic()
    while str(stream.generation_status).rsplit(".", 1)[-1] == "GENERATING":
        try:
            token = stream.read(READ_POLL_MS)
        except Exception as e:
            if type(e).__name__ != "HailoRTTimeout" or time.monotonic() - last > TOKEN_WAIT_S:
                raise
            token = None
        else:
            last = time.monotonic()
        if time.monotonic() > deadline:
            raise TimeoutError(f"the reply took longer than {limit:g} s")
        if token is None:
            time.sleep(READ_GAP_S)
        else:
            yield token


def strip_end_of_turn(text):
    """The reply without the end-of-turn marker(s) GenAI leaves at its end, in any order and number, and without the
    white space after the text (and between markers); anything else (a marker in the middle, text that is not a string)
    is untouched."""
    if not isinstance(text, str):
        return text
    out = text.rstrip()
    while True:
        for tok in END_OF_TURN:
            if out.endswith(tok):
                out = out[:-len(tok)].rstrip()
                break
        else:
            return out


def _shape(schema, depth: int = 0) -> str:
    """The JSON a schema asks for, on one line: {"actions": [{"issue": integer, "fix": integer}, ...]}. An array of a
    fixed length (minItems = maxItems, up to 5) is written out item by item: given "[item, ...]" the 1.5B model gave
    2 actions where the report asks for 3 (on the chip, #23)."""
    if not isinstance(schema, dict) or depth > 5:
        return "value"
    kind, props = schema.get("type"), schema.get("properties")
    if kind == "object" and isinstance(props, dict) and props:
        return "{" + ", ".join(f'"{k}": {_shape(v, depth + 1)}' for k, v in props.items()) + "}"
    if kind == "array":
        item = _shape(schema.get("items"), depth + 1)
        n = schema.get("minItems")
        if isinstance(n, int) and n == schema.get("maxItems") and 1 <= n <= 5:
            return "[" + ", ".join([item] * n) + "]"
        return "[" + item + ", ...]"
    return kind if isinstance(kind, str) else "value"


def keys_note(messages: list[dict], fmt) -> str | None:
    """The line chat() adds to the prompt for a schema whose keys the prompt does not name, else None.

    GenAI cannot hold a reply to a schema (it has no format option). A prompt that leaves the keys to the schema (the
    daily report's menu question says only "Reply with JSON only") then gets a reply its caller cannot read: on the
    chip in #23 the report always fell back to its template actions. A prompt that names every top-level key (the rule
    parser's) is sent as it is: the whole schema in that prompt made the 1.5B model worse (task #16)."""
    if not isinstance(fmt, dict):
        return None
    props = fmt.get("properties")
    if not isinstance(props, dict) or not props:
        return None
    text = "\n".join(str(m.get("content", "")) for m in messages if isinstance(m, dict))
    if all(re.search(rf"\b{re.escape(str(k))}\b", text) for k in props):
        return None
    return "Reply with JSON of this shape: " + _shape(fmt)


_FENCE = re.compile(r"\A```[A-Za-z]*\s*(.*?)\s*```\Z", re.S)


def strip_fence(text):
    """A reply wrapped in a ```json ... ``` block without the block; anything else as it is."""
    if not isinstance(text, str):
        return text
    m = _FENCE.match(text.strip())
    return m.group(1) if m else text


def is_available() -> bool:
    """True if the HailoRT-GenAI package can be imported (says nothing about the chip)."""
    try:
        import importlib.util
        return importlib.util.find_spec("hailo_platform.genai") is not None
    except Exception:
        return False


class GenAILLMClient:
    backend = "hailo"

    def __init__(self, cfg: dict | None = None, group_id: str | None = None):
        self.cfg = cfg or {}
        self.model = self.cfg.get("model", "qwen2.5:1.5b")
        self.timeout = float(self.cfg.get("timeout_s", 60))
        self.hef = self.cfg.get("hef")
        self.group_id = group_id                # chip.group_id, for a session this client would be the first to open
        self._handle = None
        self._attaching = False                 # the first request is opening the chip and building the model
        self._closed = False
        self._lock = threading.Lock()          # one request at a time: the language object serializes its calls

    def _hef_path(self) -> str:
        from .config import resolve
        return str(resolve(self.hef))           # '@work/models/x.hef' like every other model path

    def _runtime_problem(self) -> tuple[str, str] | None:
        """(code, why) when this backend cannot run, or None when it can. Never raises, never touches the chip: a
        look at the package and at the HEF file. The reason carries no path (/api/state can be read over the LAN)."""
        if not is_available():
            return codes.NO_RUNTIME, "hailo_platform.genai is not installed"
        if not self.hef:
            return codes.NO_MODEL, "llm.hef is not set"
        try:
            if not os.path.isfile(self._hef_path()):
                return codes.NO_MODEL, "the llm.hef file is missing"
        except Exception as e:                  # a value resolve() cannot take
            return codes.ERROR, f"llm.hef cannot be read ({type(e).__name__})"
        return None

    def available(self) -> bool:
        return not self._closed and self._runtime_problem() is None

    def status(self) -> dict:
        """Same shape as LLMClient.status() (docs/INTERFACES.md, sections 6 and 7). Never raises and never blocks:
        /api/state calls it. Before the first request the model is not on the chip yet: "idle"; while the first request
        opens the chip and builds the model: "loading" (INTERFACES section 6: a model loading on its first request).
        After that it is the model's own build status when the chip refused the model (no_model, ...), else the
        session's (unplugged, busy, fault, ...), with retry_in_s and, while busy, holder, as HailoDetector reports it.
        A chip that is not usable is tried again by the next request."""
        problem = self._runtime_problem()
        handle = self._handle
        retry = holder = None
        if self._closed:
            code, error = codes.DISABLED, None
        elif problem is not None:
            code, error = problem
        elif handle is None:
            code, error = (codes.LOADING, None) if self._attaching else (codes.IDLE, None)
        else:
            code, error, retry, holder = self._chip_status(handle)
        ok = code in codes.USABLE
        s = {"ok": ok, "code": code, "error": error, "retry_in_s": retry, "online": ok,
             "model": self.model, "backend": self.backend}
        if code == codes.BUSY and holder:
            s["holder"] = dict(holder)
        return s

    @staticmethod
    def _chip_status(handle) -> tuple[str, str | None, int | None, dict | None]:
        """(code, error, retry_in_s, holder) of the model on the session."""
        try:
            st = handle._build_st
            if st.code == codes.OK:
                st = handle._session._st
            code, error, holder = st.code, st.error, getattr(st, "holder", None)
            expiry = getattr(st, "expiry", None)
            if expiry is not None and time.monotonic() > expiry[0]:     # "loading" turns into what it really is
                code, error, holder = expiry[1:]
            retry = None
            retry_in_s = getattr(handle._session, "_retry_in_s", None)
            if code not in codes.USABLE and error and callable(retry_in_s):
                retry = retry_in_s()
            return code, error, retry, holder
        except Exception as e:                  # status() must answer whatever state the session is in
            return codes.ERROR, f"chip status unreadable ({type(e).__name__})", None, None

    def _attach(self):
        from .chip_session import get_session
        hef = self._hef_path()

        def build(vdevice):
            if not os.path.isfile(hef):         # the session reports FileNotFoundError as no_model
                raise FileNotFoundError("the llm.hef file is missing")
            from hailo_platform.genai import LLM
            return LLM(vdevice, hef)

        def release(llm):
            llm.release()

        return get_session(group_id=self.group_id).attach("llm", build, release)

    def chat(self, messages: list[dict], fmt: dict | str | None = None,
             temperature: float = 0.2, max_tokens: int = 512) -> str:
        """Run the messages on the chip and return the reply without its end-of-turn marker.

        `fmt` cannot be enforced: the GenAI API has no format option (no constrained decoding). The whole schema is
        not written into the prompt either: that made the 1.5B model copy schema fragments into its reply and drop
        required fields (compared on the same development sentences, task #16). A prompt that names every key of the
        schema (the rule parser's) is sent as it is; one that does not (the daily report's menu question) gets one line
        with the shape of the JSON (keys_note). With a `fmt`, a reply wrapped in a ```json block is unwrapped. The
        caller parses the reply and falls back to its plain code when it cannot.

        The reply is read token by token (LLM.generate), not with LLM.generate_all: generate_all is one call into
        HailoRT that keeps Python's GIL until the whole reply is done, so for that time no other thread of the process
        runs (the server, the cameras, the detector waiting for its own results; on the chip the detector's waits ran
        out and the session went to fault). Reading a token at a time gives the other threads their turn in between,
        and each read waits only a few milliseconds (read_tokens), since one read keeps the GIL while it waits.

        timeout_s bounds the wait for another request that is still running, and the generation itself: once it has
        run longer than that, the reply is let go between two tokens and TimeoutError is raised (not the chip's: the
        session is not told). max_tokens caps the length. The temperature is raised to 0.01 when it is 0: the GenAI C++ side refuses 0,
        and the rule parser asks for 0.

        A failure of the chip calls (is_chip_failure) is reported to the session (Handle.run: after the model has left
        this frame) and raised; any other error of the request is raised without telling the session, so that it
        does not drop the chip (and stop the detector) for it. ChipUnavailable (no chip, chip busy, model refused) is
        the session's own answer and is raised as is. While the first request opens the chip and builds the model,
        status() says "loading"."""
        if self._closed:
            raise RuntimeError("GenAI LLM client is closed")
        problem = self._runtime_problem()
        if problem is not None:
            raise RuntimeError(f"GenAI LLM client is not available: {problem[1]}")
        from .chip_session import ChipRunError

        msgs = [dict(m) for m in messages]
        note = keys_note(msgs, fmt)
        if note:
            i = next((i for i, m in enumerate(msgs) if m.get("role") == "system"), None)
            if i is None:
                msgs.insert(0, {"role": "system", "content": note})
            else:
                msgs[i]["content"] = f"{msgs[i].get('content', '')}\n{note}"
        temp = max(temperature, 0.01)
        limit = self.timeout

        def generate(llm):
            # Only the chip calls are in here. A failure that is the chip's goes to Handle.run as ChipRunError, which
            # reports it once this frame, which holds the model, is gone; any other is raised as it is. The tokens are
            # joined outside, so that is never a chip failure.
            try:
                llm.clear_context()                      # every request on its own, as with the HTTP clients
                deadline = time.monotonic() + limit
                with llm.generate(msgs, temperature=temp, max_generated_tokens=max_tokens) as stream:
                    return list(read_tokens(stream, deadline, limit))    # leaving the block lets the reply go
            except Exception as e:
                if is_chip_failure(e):
                    raise ChipRunError(e) from e
                raise

        if not self._lock.acquire(timeout=self.timeout):
            raise TimeoutError(f"the language model is busy with another request (waited {self.timeout:g} s)")
        try:
            if self._closed:           # close() was called while this request waited for the lock: do not reopen the chip
                raise RuntimeError("GenAI LLM client is closed")
            if self._handle is None:
                self._attaching = True
                try:
                    self._handle = self._attach()
                finally:
                    self._attaching = False
            try:
                tokens = self._handle.run(generate)
            except Exception as e:
                log.warning("GenAILLMClient chat failed: %s", type(e).__name__)
                raise
        finally:
            try:
                if self._closed:       # a close() that gave up waiting for this request leaves the handle to it
                    self._drop_handle()
            finally:
                self._lock.release()
        text = strip_end_of_turn("".join(tokens))
        return strip_fence(text) if fmt is not None else text

    def _drop_handle(self) -> None:
        """Close the handle, if there is one. The caller holds the lock: no request is running on it."""
        handle, self._handle = self._handle, None
        if handle is not None:
            try:
                handle.close()
            except Exception as e:
                log.warning("GenAILLMClient could not close its handle: %s", type(e).__name__)

    def close(self) -> None:
        """After this, chat() raises. Waits (up to timeout_s) for a request that is running and closes the handle
        once that request is over. If the wait runs out the handle is NOT closed under the running request (INTERFACES
        section 8: close() waits for the request); the request closes it itself as soon as it ends. make_llm closes
        it once at process exit (INTERFACES section 9); Pipeline.stop() does not."""
        self._closed = True
        if not self._lock.acquire(timeout=self.timeout):
            log.warning("GenAILLMClient.close(): a request is still running after %g s; its handle is closed when it ends",
                        self.timeout)
            return
        try:
            self._drop_handle()
        finally:
            self._lock.release()
