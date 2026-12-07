"""Unit tests for LLM client, make_llm factory, and fallback behavior (Task A8 / Issue #23)."""
from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import httpx
import pytest

from sayguard.llm import LLMClient, make_llm
from sayguard.genai import GenAILLMClient
from sayguard.rules.model import Rule
from sayguard.rules.parser import parse
from sayguard.report import build_report
from sayguard.rules.engine import CameraInfo


def test_make_llm_defaults():
    client = make_llm()
    assert isinstance(client, LLMClient)
    assert client.base_url == "http://127.0.0.1:11434"
    assert client.model == "qwen2.5:1.5b"
    assert client.timeout == 60


def test_make_llm_backends():
    """The two values of INTERFACES section 9: ollama (an HTTP server) and hailo (GenAI in this process, D4 a)."""
    cfg_ollama = {"llm": {"backend": "ollama", "base_url": "http://localhost:11434", "model": "qwen2.5:1.5b", "timeout_s": 45}}
    c1 = make_llm(cfg_ollama)
    assert isinstance(c1, LLMClient) and c1.backend == "ollama"
    assert c1.base_url == "http://localhost:11434"
    assert c1.timeout == 45
    assert isinstance(make_llm({"llm": {"backend": " Hailo "}}), GenAILLMClient)
    for other in ("unsupported_backend", "hailo_ollama", "cpu", "genai"):
        with pytest.raises(ValueError, match="unknown llm backend"):
            make_llm({"llm": {"backend": other}})


def test_llm_available_online_and_offline():
    client = LLMClient("http://127.0.0.1:11434", "qwen2.5:1.5b")

    with patch("httpx.get") as mock_get:
        mock_get.return_value = MagicMock(status_code=200)
        assert client.available() is True

        mock_get.return_value = MagicMock(status_code=500)
        assert client.available() is False

        mock_get.side_effect = httpx.ConnectError("Connection refused")
        assert client.available() is False


def test_llm_chat_success():
    client = LLMClient("http://127.0.0.1:11434", "qwen2.5:1.5b")
    messages = [{"role": "user", "content": "hello"}]

    with patch("httpx.post") as mock_post:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"message": {"content": "world"}}
        mock_post.return_value = mock_resp

        res = client.chat(messages)
        assert res == "world"
        body = mock_post.call_args[1]["json"]
        assert body["model"] == "qwen2.5:1.5b"
        assert body["messages"] == messages


def test_llm_chat_sends_the_schema_as_the_format_and_does_not_retry_a_server_error():
    """As on main: Ollama holds the reply to the schema; an error of the server is raised once, not retried."""
    fmt = {"type": "object", "properties": {"name": {"type": "string"}}}
    req = httpx.Request("POST", "http://x/api/chat")
    err = httpx.HTTPStatusError("boom", request=req, response=httpx.Response(500, request=req, text="oom"))
    with patch("httpx.post", side_effect=[err]) as post:
        with pytest.raises(httpx.HTTPStatusError):
            LLMClient("http://x", "m").chat([{"role": "user", "content": "hi"}], fmt=fmt)
    assert post.call_count == 1 and post.call_args.kwargs["json"]["format"] == fmt


def test_genai_client_available_and_chat_without_chip(monkeypatch):
    monkeypatch.setattr("sayguard.genai.is_available", lambda: False)      # whether or not this machine has HailoRT
    client = GenAILLMClient()
    # In test environment without chip/hailort_genai, available is False
    assert client.available() is False
    with pytest.raises(RuntimeError, match="not available"):
        client.chat([{"role": "user", "content": "hi"}])


def test_parser_fallback_when_llm_returns_non_json():
    # Verify that when LLM returns non-JSON or invalid output, parse() smoothly falls back to rule-based parser
    mock_llm = MagicMock()
    mock_llm.available.return_value = True
    mock_llm.chat.return_value = "Sorry, I am just an AI and cannot produce JSON."

    cams = [{"id": "cam01", "name": "入口", "zone": "entrance"}]
    zones = {"entrance": {"en": "entrance"}}

    res = parse("入口晚上10點後不能有人", cams, zones, llm=mock_llm)
    assert res.rule is not None
    assert res.rule.type == "person_present"
    assert res.parser == "rules"   # Successfully fell back to deterministic rule extractor


def _report_store(tmp_path):
    """tests/test_report.py's day: three cameras, two kinds of violation, so the report asks the LLM for actions
    (with no violations it never calls it)."""
    from sayguard.events import EventStore
    from tests.test_report import ROWS, _event, at
    store = EventStore(tmp_path / "events.db", tmp_path / "snaps")
    for i, (cam, rule, ver, h, m) in enumerate(ROWS):
        store.add(_event(i, cam, rule, ver, at(h, m)))
    return store


def test_report_fallback_when_llm_fails(tmp_path):
    from tests.test_report import CAMS, NOW
    mock_llm = MagicMock()
    mock_llm.available.return_value = True
    mock_llm.chat.side_effect = RuntimeError("LLM exploded")
    rep = build_report(_report_store(tmp_path), mock_llm, cameras=CAMS, lang="zh", now=NOW)
    assert mock_llm.chat.call_count >= 1                                # the LLM really was asked
    assert "工地安全" in rep["markdown"]
    assert rep["generator"] == "template" and "RuntimeError" in rep["note"]


def test_report_fallback_when_llm_returns_non_json(tmp_path):
    from tests.test_report import CAMS, NOW
    mock_llm = MagicMock()
    mock_llm.available.return_value = True
    mock_llm.chat.return_value = "Today had several safety issues, please check cameras."
    rep = build_report(_report_store(tmp_path), mock_llm, cameras=CAMS, lang="zh", now=NOW)
    assert mock_llm.chat.call_count >= 1
    assert rep["generator"] == "template" and "JSONDecodeError" in rep["note"]


# ---------------------------------------------------------------------------- genai backend (ChipSession as in INTERFACES.md section 8)

HEF = "@work/models/q.hef"


@pytest.fixture(autouse=True)
def _work_dir_with_a_hef_and_no_cached_clients(monkeypatch, tmp_path):
    """HEF exists in every test (the client says no_model without the file); make_llm's clients do not outlive a test."""
    import sayguard.llm as llm_mod
    (tmp_path / "models").mkdir(exist_ok=True)
    (tmp_path / "models" / "q.hef").write_bytes(b"hef")
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path))
    llm_mod.close_all()
    yield
    llm_mod.close_all()


class _Handle:
    """Stand-in for chip_session.Handle: use(), run() as Handle.run does it, failed(), close()."""

    def __init__(self, llm, log):
        import types
        self.llm, self.log = llm, log
        self.failures = []
        self.closed = False
        self._build_st = types.SimpleNamespace(code="ok", error=None)
        self._session = types.SimpleNamespace(_st=types.SimpleNamespace(code="ok", error=None, expiry=None),
                                              _retry_in_s=lambda: None)

    def use(self):
        import contextlib

        @contextlib.contextmanager
        def cm():
            self.log.append("use")
            yield self.llm
        return cm()

    def run(self, fn, after_failed=None):
        from sayguard.chip_session import ChipRunError
        with self.use() as llm:
            try:
                return fn(llm)
            except ChipRunError as e:
                error = e.error
        self.failed(error)
        raise error

    def failed(self, exc):
        self.failures.append(exc)

    def close(self):
        self.closed = True


# Stand-ins for pyhailort's exceptions: genai.is_chip_failure tells them apart by class name, as chip_session does.
class HailoRTException(Exception):
    pass


class HailoRTTimeout(HailoRTException):
    pass


class HailoRTStreamAborted(HailoRTException):
    pass


class HailoRTInvalidArgumentException(HailoRTException):
    pass


class _Stream:
    """Stand-in for hailo_platform's LLMGeneratorCompletion: a context manager whose read(timeout_ms) gives the reply a
    few characters at a time (a token per read) while generation_status says GENERATING. Before each token, read()
    first raises HailoRTTimeout `not_ready` times (no token yet); it raises `error` before the second token when there
    is one, and only times out when `never_ready`."""

    def __init__(self, reply, log, error=None, not_ready=0, never_ready=False):
        self.parts = [reply[i:i + 4] for i in range(0, len(reply), 4)] if isinstance(reply, str) else [reply]
        self.log, self.error, self.not_ready, self.never_ready = log, error, not_ready, never_ready
        self.i, self.waiting, self.reads = 0, 0, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.log.append("stream released")
        return False

    @property
    def generation_status(self):
        done = self.i >= len(self.parts)
        return "LLMGeneratorCompletionStatus." + ("LOGICAL_END_OF_GENERATION" if done else "GENERATING")

    def read(self, timeout_ms=10000):
        self.reads.append(timeout_ms)
        if self.never_ready or self.waiting < self.not_ready:
            self.waiting += 1
            raise HailoRTTimeout("no token yet")
        self.waiting = 0
        if self.i == 1 and self.error is not None:
            raise self.error
        self.i += 1
        return self.parts[self.i - 1]

    def __iter__(self):
        raise AssertionError("iterating reads with HailoRT's 10 s wait and keeps the GIL: chat() must poll read()")


def _no_generate_all(*args, **kwargs):
    raise AssertionError("generate_all keeps the GIL for the whole reply: chat() must read token by token")


class _FakeLLM:
    def __init__(self, log, reply='{"ok": true}', error=None, **stream):
        self.log, self.reply, self.error, self.stream_kw = log, reply, error, stream
        self.calls, self.streams = [], []

    def clear_context(self):
        self.log.append("clear")

    def generate(self, messages, temperature=None, max_generated_tokens=None):
        self.log.append("generate")
        self.calls.append((messages, temperature, max_generated_tokens))
        if self.error:
            raise self.error
        self.streams.append(_Stream(self.reply, self.log, **self.stream_kw))
        return self.streams[-1]

    generate_all = _no_generate_all

    def release(self):
        self.log.append("llm released")


def _chip(monkeypatch, llm=None, log=None):
    """A fake sayguard.chip_session and hailo_platform.genai; returns (log, handle, attach calls)."""
    import sys
    import types
    log = [] if log is None else log
    llm = llm or _FakeLLM(log)
    handle = _Handle(llm, log)
    attached = []

    class Session:
        def attach(self, user, build, release):
            attached.append((user, build, release))
            return handle

    from sayguard.chip_session import ChipRunError, ChipUnavailable
    mod = types.ModuleType("sayguard.chip_session")
    mod.get_session = lambda group_id=None: Session()
    mod.ChipRunError, mod.ChipUnavailable = ChipRunError, ChipUnavailable
    monkeypatch.setitem(sys.modules, "sayguard.chip_session", mod)
    monkeypatch.setattr("sayguard.genai.is_available", lambda: True)
    return log, handle, attached


def test_genai_status_says_no_runtime_when_the_hailo_package_is_missing(monkeypatch):
    monkeypatch.setattr("sayguard.genai.is_available", lambda: False)      # whether or not this machine has HailoRT
    st = GenAILLMClient({"model": "m", "hef": HEF}).status()
    assert st["ok"] is False and st["code"] == "no_runtime" and st["model"] == "m"
    assert "hailo_platform.genai" in st["error"] and st["retry_in_s"] is None


def test_genai_status_says_no_model_without_a_hef(monkeypatch):
    """A setting that is missing, not software (no_runtime would send the user to install HailoRT)."""
    _chip(monkeypatch)
    st = GenAILLMClient({}).status()
    assert st["code"] == "no_model" and "llm.hef" in st["error"]


def test_genai_status_says_no_model_when_the_hef_file_is_missing_and_never_attaches(monkeypatch, tmp_path):
    log, handle, attached = _chip(monkeypatch)
    (tmp_path / "models" / "q.hef").unlink()
    client = GenAILLMClient({"hef": HEF})
    st = client.status()
    assert st["ok"] is False and st["code"] == "no_model" and "llm.hef" in st["error"]
    assert str(tmp_path) not in st["error"]                             # no path: /api/state is read over the LAN
    assert client.available() is False
    with pytest.raises(RuntimeError, match="not available"):
        client.chat([{"role": "user", "content": "hi"}])
    assert attached == []


def test_genai_status_is_idle_before_the_first_request_and_does_not_open_the_chip(monkeypatch):
    log, handle, attached = _chip(monkeypatch)
    st = GenAILLMClient({"hef": HEF}).status()
    assert st["ok"] is True and st["online"] is True and st["code"] == "idle" and st["backend"] == "hailo"
    assert attached == [] and log == []


def test_genai_status_after_a_request_is_the_chip_status(monkeypatch):
    log, handle, attached = _chip(monkeypatch)
    client = GenAILLMClient({"hef": HEF})
    client.chat([{"role": "user", "content": "hi"}])
    assert client.status()["code"] == "ok"
    handle._session._st.code, handle._session._st.error = "unplugged", "UGen300 not found"
    st = client.status()
    assert st["ok"] is False and st["code"] == "unplugged" and st["error"] == "UGen300 not found"
    handle._build_st.code, handle._build_st.error = "no_model", "refused"     # the model's own status comes first
    assert client.status()["code"] == "no_model"
    client.close()
    assert client.status()["code"] == "disabled" and client.available() is False


def test_genai_chat_attaches_as_llm_clears_the_context_and_sends_the_messages(monkeypatch):
    log, handle, attached = _chip(monkeypatch)
    client = GenAILLMClient({"hef": HEF})
    out = client.chat([{"role": "system", "content": "S"}, {"role": "user", "content": "U"}],
                      fmt={"type": "object"}, temperature=0.3, max_tokens=99)
    assert out == '{"ok": true}'
    assert [a[0] for a in attached] == ["llm"] and log == ["use", "clear", "generate", "stream released"]
    messages, temperature, tokens = handle.llm.calls[0]
    assert (temperature, tokens) == (0.3, 99)
    assert [m["role"] for m in messages] == ["system", "user"] and messages[0]["content"] == "S"
    assert messages[1]["content"] == "U"                                # `fmt` is ignored: no schema in the prompt
    client.chat([{"role": "user", "content": "again"}])
    assert len(attached) == 1                                           # one handle for the life of the client
    client.chat([], fmt="json")                                         # no messages and a format must not raise


def test_genai_build_creates_the_model_on_the_session_vdevice_and_release_frees_it(monkeypatch):
    import sys
    import types
    log, handle, attached = _chip(monkeypatch)
    made = []

    class LLM:
        def __init__(self, vdevice, hef):
            made.append((vdevice, hef))

        def release(self):
            made.append("released")

    genai = types.ModuleType("hailo_platform.genai")
    genai.LLM = LLM
    monkeypatch.setitem(sys.modules, "hailo_platform", types.ModuleType("hailo_platform"))
    monkeypatch.setitem(sys.modules, "hailo_platform.genai", genai)
    GenAILLMClient({"hef": HEF}).chat([{"role": "user", "content": "hi"}])
    _, build, release = attached[0]
    model = build("VDEVICE")
    from sayguard.config import resolve
    assert made == [("VDEVICE", str(resolve(HEF)))]
    release(model)
    assert made[-1] == "released"


def test_genai_a_failed_generation_is_reported_to_the_session_and_raised(monkeypatch):
    log = []
    log, handle, attached = _chip(monkeypatch, llm=_FakeLLM(log, error=HailoRTTimeout("timeout")), log=log)
    with pytest.raises(HailoRTTimeout):
        GenAILLMClient({"hef": HEF}).chat([{"role": "user", "content": "hi"}])
    assert len(handle.failures) == 1


def test_genai_reads_each_token_with_a_short_wait_and_sleeps_between_tries(monkeypatch):
    """One read() keeps the GIL while it waits (task #26): every read waits at most READ_POLL_MS, a read that finds no
    token yet is tried again after a sleep (which lets the other threads run), and is not a failure of the chip."""
    from sayguard import genai
    log = []
    llm = _FakeLLM(log, not_ready=2)
    log, handle, attached = _chip(monkeypatch, llm=llm, log=log)
    slept = []
    monkeypatch.setattr(genai.time, "sleep", slept.append)
    assert GenAILLMClient({"hef": HEF}).chat([{"role": "user", "content": "hi"}]) == '{"ok": true}'
    stream = llm.streams[0]
    assert genai.READ_POLL_MS <= 10 and set(stream.reads) == {genai.READ_POLL_MS}
    assert len(stream.reads) == 3 * len(stream.parts)          # two tries with no token before each token
    assert slept == [genai.READ_GAP_S] * (2 * len(stream.parts))
    assert handle.failures == [] and "stream released" in log


def test_genai_a_reply_that_never_comes_ends_at_the_timeout_without_telling_the_session(monkeypatch):
    from sayguard import genai
    log = []
    log, handle, attached = _chip(monkeypatch, llm=_FakeLLM(log, never_ready=True), log=log)
    clock = iter(range(0, 10_000, 1))                           # one second per look at the clock
    monkeypatch.setattr(genai.time, "monotonic", lambda: float(next(clock)))
    monkeypatch.setattr(genai.time, "sleep", lambda s: None)
    with pytest.raises(TimeoutError, match="longer than 5 s"):
        GenAILLMClient({"hef": HEF, "timeout_s": 5}).chat([{"role": "user", "content": "hi"}])
    assert handle.failures == [] and "stream released" in log


def test_genai_no_token_for_the_token_wait_is_the_chips_timeout(monkeypatch):
    from sayguard import genai
    log = []
    log, handle, attached = _chip(monkeypatch, llm=_FakeLLM(log, never_ready=True), log=log)
    monkeypatch.setattr(genai, "TOKEN_WAIT_S", 0.05)
    with pytest.raises(HailoRTTimeout):
        GenAILLMClient({"hef": HEF, "timeout_s": 60}).chat([{"role": "user", "content": "hi"}])
    assert len(handle.failures) == 1 and "stream released" in log


@pytest.mark.parametrize("error", [HailoRTInvalidArgumentException("prompt longer than the context"),
                                   UnicodeDecodeError("utf-8", b"\xe5", 0, 1, "unexpected end of data"),
                                   ValueError("not the chip")])
def test_genai_an_error_that_is_not_the_chips_is_raised_without_telling_the_session(monkeypatch, error):
    """Reported, the session would drop the VDevice and stop the detector, for a request that fails the same way
    every time (review of #23, round 5)."""
    log = []
    log, handle, attached = _chip(monkeypatch, llm=_FakeLLM(log, error=error), log=log)
    with pytest.raises(type(error)):
        GenAILLMClient({"hef": HEF}).chat([{"role": "user", "content": "hi"}])
    assert handle.failures == []


def test_genai_is_chip_failure_goes_by_the_hailort_class_names():
    from sayguard.genai import is_chip_failure

    class HailoCommunicationClosedException(HailoRTException):
        pass

    for e in (HailoRTException("x"), HailoRTTimeout("x"), HailoRTStreamAborted("x"),
              HailoCommunicationClosedException("x")):
        assert is_chip_failure(e), type(e).__name__
    for e in (HailoRTInvalidArgumentException("x"), RuntimeError("HAILO_STREAM_ABORTED"), TypeError("x"),
              UnicodeDecodeError("utf-8", b"\xe5", 0, 1, "x")):
        assert not is_chip_failure(e), type(e).__name__


def test_genai_a_chip_that_is_not_there_is_the_sessions_answer_not_a_failure(monkeypatch):
    class ChipUnavailable(Exception):
        pass

    log, handle, attached = _chip(monkeypatch)
    handle.use = lambda: (_ for _ in ()).throw(ChipUnavailable("loading"))
    with pytest.raises(ChipUnavailable):
        GenAILLMClient({"hef": HEF}).chat([{"role": "user", "content": "hi"}])
    assert handle.failures == []


def test_genai_a_second_request_waits_and_then_gives_up(monkeypatch):
    _chip(monkeypatch)
    client = GenAILLMClient({"hef": HEF, "timeout_s": 0.05})
    assert client._lock.acquire(timeout=1)                               # another request is in flight
    try:
        with pytest.raises(TimeoutError, match="busy"):
            client.chat([{"role": "user", "content": "hi"}])
    finally:
        client._lock.release()


def test_genai_close_closes_the_handle(monkeypatch):
    log, handle, attached = _chip(monkeypatch)
    client = GenAILLMClient({"hef": HEF})
    client.chat([{"role": "user", "content": "hi"}])
    client.close()
    assert handle.closed is True


def test_the_rules_parser_falls_back_when_the_genai_client_answers_with_prose(monkeypatch):
    log = []
    _chip(monkeypatch, llm=_FakeLLM(log, reply="Sorry, I am just an AI and cannot produce JSON."), log=log)
    cams = [{"id": "cam01", "name": "入口", "zone": "entrance"}]
    zones = {"entrance": {"en": "entrance"}}
    res = parse("入口晚上10點後不能有人", cams, zones, llm=GenAILLMClient({"hef": HEF}))
    assert res.rule is not None and res.rule.type == "person_present" and res.parser == "rules"
    assert "generate" in log                                            # the chip path really was asked first


def test_a_server_error_is_not_retried_when_the_format_was_already_json():
    req = httpx.Request("POST", "http://x/api/chat")
    err = httpx.HTTPStatusError("boom", request=req, response=httpx.Response(500, request=req, text="oom"))
    with patch("httpx.post", side_effect=[err]) as post:
        with pytest.raises(httpx.HTTPStatusError):
            LLMClient("http://x", "m").chat([{"role": "user", "content": "hi"}], fmt="json")
    assert post.call_count == 1


def test_make_llm_keeps_the_longer_of_the_config_and_the_minimum_timeout():
    assert make_llm({"llm": {"timeout_s": 60}}, min_timeout_s=120).timeout == 120
    assert make_llm({"llm": {"timeout_s": 300}}, min_timeout_s=120).timeout == 300
    assert make_llm({"llm": {"timeout_s": 60}}).timeout == 60


def test_the_pipeline_builds_its_language_model_with_make_llm():
    import inspect
    from sayguard import pipeline
    assert "self.llm = make_llm(cfg)" in inspect.getsource(pipeline.Pipeline.__init__)


def test_available_is_false_when_the_server_is_unreachable_by_an_os_error():
    with patch("httpx.get", side_effect=OSError("network is unreachable")):
        assert LLMClient("http://x", "m").available() is False


def test_genai_never_sends_temperature_zero_to_the_chip(monkeypatch):
    class StrictLLM(_FakeLLM):
        def generate(self, messages, temperature=None, max_generated_tokens=None):
            assert temperature > 0, "HailoRT GenAI C++ requires temperature > 0"
            return super().generate(messages, temperature, max_generated_tokens)

    log = []
    _chip(monkeypatch, llm=StrictLLM(log), log=log)
    client = GenAILLMClient({"hef": HEF})
    assert client.chat([{"role": "user", "content": "hi"}], temperature=0.0) == '{"ok": true}'


def test_genai_resolves_the_hef_like_every_other_model_path(monkeypatch, tmp_path):
    import sys
    import types
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path))
    log, handle, attached = _chip(monkeypatch)
    seen = []
    genai = types.ModuleType("hailo_platform.genai")
    genai.LLM = lambda vdevice, hef: seen.append(hef) or _FakeLLM([])
    monkeypatch.setitem(sys.modules, "hailo_platform", types.ModuleType("hailo_platform"))
    monkeypatch.setitem(sys.modules, "hailo_platform.genai", genai)
    GenAILLMClient({"hef": "@work/models/q.hef"}).chat([{"role": "user", "content": "hi"}])
    attached[0][1]("VDEVICE")
    assert seen == [str(tmp_path / "models" / "q.hef")]


def test_genai_chat_after_close_raises_instead_of_reopening_the_chip(monkeypatch):
    log, handle, attached = _chip(monkeypatch)
    client = GenAILLMClient({"hef": HEF})
    client.chat([{"role": "user", "content": "hi"}])
    client.close()
    with pytest.raises(RuntimeError, match="closed"):
        client.chat([{"role": "user", "content": "again"}])
    assert len(attached) == 1


def test_make_llm_gives_the_genai_client_the_minimum_timeout_too():
    assert make_llm({"llm": {"backend": "hailo", "timeout_s": 60}}, min_timeout_s=120).timeout == 120


# ---------------------------------------------------------------------------- review of task #23, round 3: end marker, no schema note, close race

def test_genai_strips_the_end_of_turn_marker_so_the_reply_is_json(monkeypatch):
    for reply, want in [('{"a": 1}<|im_end|>', '{"a": 1}'),
                        ('{"a": 1}<|endoftext|><|im_end|>', '{"a": 1}'),
                        ('{"a": 1}<|im_end|><|endoftext|>', '{"a": 1}'),
                        ('{"a": 1}<|im_end|><|im_end|>', '{"a": 1}'),
                        ('{"a": 1}<|im_end|> ', '{"a": 1}'),
                        ('{"a": 1}<|im_end|> <|endoftext|>', '{"a": 1}'),          # white space between the markers
                        ('no marker <|im_end|> inside', 'no marker <|im_end|> inside'),
                        ('{"a": 1}', '{"a": 1}')]:
        log = []
        _chip(monkeypatch, llm=_FakeLLM(log, reply=reply), log=log)
        assert GenAILLMClient({"hef": HEF}).chat([{"role": "user", "content": "hi"}]) == want, reply


def test_genai_strip_end_of_turn_leaves_what_is_not_a_string_alone():
    from sayguard.genai import strip_end_of_turn
    assert strip_end_of_turn(None) is None and strip_end_of_turn("") == ""


def test_the_rules_parser_takes_a_genai_reply_that_ends_with_the_marker(monkeypatch):
    """The reason for the strip: with the marker json.loads failed and the parser silently used its plain rules."""
    import json
    rule = {"name": "入口有人", "type": "person_present", "cameras": ["*"], "zones": ["entrance"],
            "min_duration_s": 1, "severity": "medium", "message": "入口有人"}
    cams = [{"id": "cam01", "name": "入口", "zone": "entrance"}]
    zones = {"entrance": {"en": "entrance"}}
    log = []
    _chip(monkeypatch, llm=_FakeLLM(log, reply=json.dumps(rule, ensure_ascii=False) + "<|im_end|>"), log=log)
    res = parse("入口晚上10點後不能有人", cams, zones, llm=GenAILLMClient({"hef": HEF}))
    assert res.parser == "llm+check" and res.rule is not None


def test_genai_does_not_write_the_schema_into_the_prompt(monkeypatch):
    log, handle, attached = _chip(monkeypatch)
    messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "U"}]
    GenAILLMClient({"hef": HEF}).chat(messages, fmt={"type": "object", "required": ["name"]})
    sent = handle.llm.calls[0][0]
    assert sent == [{"role": "system", "content": "S"}, {"role": "user", "content": "U"}]
    assert messages == [{"role": "system", "content": "S"}, {"role": "user", "content": "U"}]   # the caller's list is untouched


class _BlockingLLM(_FakeLLM):
    """generate waits until the test lets it go."""

    def __init__(self, log):
        import threading
        super().__init__(log)
        self.entered, self.go = threading.Event(), threading.Event()

    def generate(self, messages, temperature=None, max_generated_tokens=None):
        self.entered.set()
        assert self.go.wait(10)
        return super().generate(messages, temperature, max_generated_tokens)


def _run_in_thread(fn, out):
    import threading

    def run():
        try:
            out.append(fn())
        except Exception as e:                       # the test reads what the call raised
            out.append(e)
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


def test_genai_a_request_that_waited_for_the_lock_does_not_reopen_the_chip_after_close(monkeypatch):
    import time
    log = []
    llm = _BlockingLLM(log)
    log, handle, attached = _chip(monkeypatch, llm=llm, log=log)
    client = GenAILLMClient({"hef": HEF, "timeout_s": 10})
    first, second, closing = [], [], []
    t1 = _run_in_thread(lambda: client.chat([{"role": "user", "content": "one"}]), first)
    assert llm.entered.wait(5)                                          # request one is on the chip
    t2 = _run_in_thread(lambda: client.chat([{"role": "user", "content": "two"}]), second)
    t3 = _run_in_thread(client.close, closing)
    time.sleep(0.3)                                                     # two and close() are waiting for the lock
    llm.go.set()
    for t in (t1, t2, t3):
        t.join(10)
    assert first == ['{"ok": true}']
    assert len(second) == 1 and isinstance(second[0], RuntimeError) and "closed" in str(second[0])
    assert len(attached) == 1 and len(llm.calls) == 1                   # no second handle, no second generation
    assert handle.closed is True


def test_genai_close_that_runs_out_of_patience_leaves_the_handle_to_the_running_request(monkeypatch):
    import types
    monkeypatch.setattr("sayguard.genai.time", types.SimpleNamespace(monotonic=lambda: 100.0))   # no reply timeout
    log = []
    llm = _BlockingLLM(log)
    log, handle, attached = _chip(monkeypatch, llm=llm, log=log)
    client = GenAILLMClient({"hef": HEF, "timeout_s": 0.1})
    out = []
    t = _run_in_thread(lambda: client.chat([{"role": "user", "content": "one"}]), out)
    assert llm.entered.wait(5)
    client.close()                                                      # gives up after 0.1 s
    assert handle.closed is False                                       # NOT closed under the running generation
    llm.go.set()
    t.join(10)
    assert out == ['{"ok": true}']                                      # the request itself was not harmed
    assert handle.closed is True                                        # and it closed the handle when it ended


def test_genai_close_without_a_request_closes_the_handle_and_a_second_close_is_harmless(monkeypatch):
    log, handle, attached = _chip(monkeypatch)
    client = GenAILLMClient({"hef": HEF})
    client.chat([{"role": "user", "content": "hi"}])
    client.close()
    client.close()
    assert handle.closed is True


def test_genai_a_handle_that_will_not_close_does_not_make_close_raise(monkeypatch):
    log, handle, attached = _chip(monkeypatch)
    client = GenAILLMClient({"hef": HEF})
    client.chat([{"role": "user", "content": "hi"}])
    handle.close = lambda: (_ for _ in ()).throw(RuntimeError("busy"))
    client.close()                                                      # logged, not raised


# ---------------------------------------------------------------------------- after #77: the real ChipSession, a fake chip

@pytest.fixture
def real_session(monkeypatch, tmp_path):
    """sayguard.chip_session as merged (#77) over a fake hailo_platform: a VDevice and genai.LLM that log what the
    chip would see. Returns (calls, models, LLM); models holds weak references, so the VDevice can tell when it is
    released under a model that is still alive (on the chip that resets the device, INTERFACES section 8)."""
    import gc
    import sys
    import types
    import weakref
    from sayguard import chip_session
    calls, models = [], []

    class VDevice:
        def __init__(self, params):
            calls.append("open")

        def release(self):
            gc.collect()
            alive = any(ref() is not None for ref in models)
            calls.append("VDEVICE RELEASED UNDER A LIVE MODEL" if alive else "vdevice released")

        @staticmethod
        def create_params():
            return types.SimpleNamespace(scheduling_algorithm=None)

    class LLM:
        error = None                                    # raised by generate()
        stream_error = None                             # raised after the first token
        reply = '{"ok": true}<|im_end|>'

        def __init__(self, vdevice, hef):
            calls.append("llm built")
            self.hef = hef
            models.append(weakref.ref(self))

        def clear_context(self):
            calls.append("clear")

        def generate(self, messages, temperature=None, max_generated_tokens=None):
            calls.append("generate")
            if LLM.error is not None:
                raise LLM.error
            return _Stream(LLM.reply, calls, LLM.stream_error)

        generate_all = _no_generate_all

        def release(self):
            calls.append("llm released")

    genai = types.ModuleType("hailo_platform.genai")
    genai.LLM = LLM
    hp = types.SimpleNamespace(VDevice=VDevice, HailoSchedulingAlgorithm=types.SimpleNamespace(ROUND_ROBIN=1),
                               FormatType=types.SimpleNamespace(FLOAT32=1), genai=genai)
    monkeypatch.setitem(sys.modules, "hailo_platform", hp)
    monkeypatch.setitem(sys.modules, "hailo_platform.genai", genai)
    monkeypatch.setattr("sayguard.genai.is_available", lambda: True)
    monkeypatch.setenv("SAYGUARD_CHIP_LOCK", str(tmp_path / "chip.lock"))
    monkeypatch.delenv("SAYGUARD_CHIP_HELD", raising=False)
    monkeypatch.setattr(chip_session, "REOPEN_EVERY_S", 0.0)
    chip_session._reset_session()
    yield calls, models, LLM
    chip_session._reset_session()


def test_genai_on_the_real_chip_session_attaches_as_llm_and_close_lets_the_chip_go(real_session):
    from sayguard.chip_session import get_session
    calls, models, LLM = real_session
    client = GenAILLMClient({"hef": HEF})
    assert client.chat([{"role": "user", "content": "hi"}]) == '{"ok": true}'
    assert calls == ["open", "llm built", "clear", "generate", "stream released"]
    st = get_session().status()
    assert st["users"] == ["llm"] and st["active"] == [] and client.status()["code"] == "ok"
    client.close()
    assert calls[-2:] == ["llm released", "vdevice released"]           # the model first, then the VDevice
    assert get_session().status()["users"] == []


def test_genai_a_chip_failure_reaches_the_real_session_after_the_run_and_the_next_request_reopens(real_session):
    calls, models, LLM = real_session
    client = GenAILLMClient({"hef": HEF})
    client.chat([{"role": "user", "content": "warm up"}])
    LLM.error = HailoRTStreamAborted("HAILO_STREAM_ABORTED")
    with pytest.raises(HailoRTStreamAborted, match="HAILO_STREAM_ABORTED"):
        client.chat([{"role": "user", "content": "hi"}])
    assert calls[-2:] == ["llm released", "vdevice released"]           # session fault: everything let go, in order
    LLM.error = None
    assert client.chat([{"role": "user", "content": "again"}]) == '{"ok": true}'
    assert calls.count("open") == 2 and calls.count("llm built") == 2   # reopened and rebuilt for the next request
    client.close()


def test_genai_a_failure_in_the_middle_of_the_reply_is_the_chips_and_the_stream_is_let_go_first(real_session):
    calls, models, LLM = real_session
    client = GenAILLMClient({"hef": HEF})
    LLM.stream_error = HailoRTStreamAborted("HAILO_STREAM_ABORTED")     # the second token never comes
    with pytest.raises(HailoRTStreamAborted):
        client.chat([{"role": "user", "content": "hi"}])
    assert calls[-3:] == ["stream released", "llm released", "vdevice released"]
    LLM.stream_error = None
    assert client.chat([{"role": "user", "content": "again"}]) == '{"ok": true}'
    client.close()


def test_genai_one_timeout_in_the_middle_of_the_reply_is_counted_not_a_fault(real_session, monkeypatch):
    """HailoRT's own timeout goes to the session, which counts it (MAX_TIMEOUTS in a row make a fault) instead of
    dropping the chip at once. Reads poll (task #26): it is HailoRT's timeout once no token came for TOKEN_WAIT_S."""
    from sayguard import genai
    monkeypatch.setattr(genai, "TOKEN_WAIT_S", 0.1)
    calls, models, LLM = real_session
    client = GenAILLMClient({"hef": HEF})
    LLM.stream_error = HailoRTTimeout("timeout")
    with pytest.raises(HailoRTTimeout):
        client.chat([{"role": "user", "content": "hi"}])
    assert "vdevice released" not in calls and calls.count("llm built") == 1
    LLM.stream_error = None
    assert client.chat([{"role": "user", "content": "again"}]) == '{"ok": true}'
    client.close()


def test_genai_a_reply_that_is_not_valid_text_does_not_drop_the_chip(real_session):
    calls, models, LLM = real_session
    client = GenAILLMClient({"hef": HEF})
    LLM.stream_error = UnicodeDecodeError("utf-8", b"\xe5", 0, 1, "unexpected end of data")
    with pytest.raises(UnicodeDecodeError):
        client.chat([{"role": "user", "content": "hi"}])
    assert "vdevice released" not in calls and "llm released" not in calls
    assert calls[-1] == "stream released"                               # the stream was still let go
    LLM.stream_error = None
    assert client.chat([{"role": "user", "content": "again"}]) == '{"ok": true}'
    assert calls.count("llm built") == 1
    client.close()


def test_genai_status_is_loading_while_the_first_request_builds_the_model(real_session):
    import threading
    calls, models, LLM = real_session
    building, go = threading.Event(), threading.Event()
    real_init = LLM.__init__

    def slow_init(self, vdevice, hef):
        building.set()
        assert go.wait(10)
        real_init(self, vdevice, hef)

    LLM.__init__ = slow_init
    client = GenAILLMClient({"hef": HEF, "timeout_s": 10})
    assert client.status()["code"] == "idle"
    out = []
    t = _run_in_thread(lambda: client.chat([{"role": "user", "content": "hi"}]), out)
    assert building.wait(5)
    st = client.status()
    assert st["code"] == "loading" and st["ok"] is False and st["online"] is False
    go.set()
    t.join(10)
    assert out == ['{"ok": true}'] and client.status()["code"] == "ok"
    client.close()


def test_genai_status_carries_retry_in_s_and_the_holder_while_busy(monkeypatch):
    import time
    import types
    log, handle, attached = _chip(monkeypatch)
    client = GenAILLMClient({"hef": HEF})
    client.chat([{"role": "user", "content": "hi"}])
    handle._session._retry_in_s = lambda: 7
    handle._session._st = types.SimpleNamespace(code="busy", error="held by another program",
                                                holder={"since": "04:00"}, expiry=None)
    st = client.status()
    assert (st["code"], st["ok"], st["retry_in_s"], st["holder"]) == ("busy", False, 7, {"since": "04:00"})
    # "loading" that has outlived its window turns into what it really is, holder included
    handle._session._st = types.SimpleNamespace(code="loading", error="device loading", holder=None,
                                                expiry=(time.monotonic() - 1, "busy", "held", {"since": "05:00"}))
    st = client.status()
    assert (st["code"], st["error"], st["holder"]) == ("busy", "held", {"since": "05:00"})
    handle._session._st = types.SimpleNamespace(code="loading", error="device loading", holder=None,
                                                expiry=(time.monotonic() + 60, "busy", "held", None))
    assert client.status()["code"] == "loading"                        # still within its window
    handle._session._st = types.SimpleNamespace(code="ok", error=None, holder=None, expiry=None)
    st = client.status()
    assert st["retry_in_s"] is None and "holder" not in st


def test_genai_a_parse_of_the_reply_is_not_a_chip_failure(real_session):
    """Only the chip calls count: what happens to the tokens afterwards (joining them, removing the end marker) never
    makes the session drop the chip."""
    calls, models, LLM = real_session
    LLM.reply = 12345                                                   # a token that is not a string: join fails
    client = GenAILLMClient({"hef": HEF})
    with pytest.raises(TypeError):
        client.chat([{"role": "user", "content": "hi"}])
    assert "vdevice released" not in calls and "llm released" not in calls
    LLM.reply = '{"ok": true}<|im_end|>'
    assert client.chat([{"role": "user", "content": "again"}]) == '{"ok": true}'
    assert calls.count("llm built") == 1                                # the same model answered
    client.close()


def test_genai_a_hef_that_goes_away_before_the_build_is_no_model_from_the_session(real_session, tmp_path):
    from sayguard.chip_session import ChipUnavailable
    calls, models, LLM = real_session
    client = GenAILLMClient({"hef": HEF})
    real_problem = client._runtime_problem
    client._runtime_problem = lambda: None                              # the file was there when chat() looked
    (tmp_path / "models" / "q.hef").unlink()
    with pytest.raises(ChipUnavailable):
        client.chat([{"role": "user", "content": "hi"}])
    assert "llm built" not in calls
    assert client._handle._build_st.code == "no_model"
    client._runtime_problem = real_problem
    assert client.status()["code"] == "no_model"
    client.close()


def test_genai_close_while_a_request_runs_on_the_real_session_releases_after_it(real_session):
    import threading
    calls, models, LLM = real_session
    entered, go = threading.Event(), threading.Event()

    def slow(messages, temperature=None, max_generated_tokens=None):
        entered.set()
        assert go.wait(10)
        return _Stream("done", calls)

    client = GenAILLMClient({"hef": HEF, "timeout_s": 10})
    client.chat([{"role": "user", "content": "warm up"}])
    models[0]().generate = slow
    out, closing = [], []
    t = _run_in_thread(lambda: client.chat([{"role": "user", "content": "hi"}]), out)
    assert entered.wait(5)
    c = _run_in_thread(client.close, closing)
    c.join(0.3)
    assert c.is_alive() and "llm released" not in calls                 # close() waits; the model is not pulled away
    go.set()
    t.join(10)
    c.join(10)
    assert not t.is_alive() and not c.is_alive()
    assert out == ["done"] and calls[-2:] == ["llm released", "vdevice released"]


# ---------------------------------------------------------------------------- INTERFACES section 9: one object per process

def test_make_llm_gives_the_same_object_for_the_same_settings_and_a_new_one_for_others():
    a = make_llm({"llm": {"backend": "ollama", "base_url": "http://x"}})
    assert make_llm({"llm": {"backend": "ollama", "base_url": "http://x"}}) is a        # a rebuild gets it back
    assert make_llm({"llm": {"backend": "ollama", "base_url": "http://y"}}) is not a
    assert make_llm({"llm": {"backend": "ollama", "base_url": "http://x"}}, min_timeout_s=120) is not a
    g = make_llm({"llm": {"backend": "hailo", "hef": HEF}})
    assert make_llm({"llm": {"backend": "hailo", "hef": HEF}}) is g and isinstance(g, GenAILLMClient)


def test_make_llm_closes_its_clients_at_exit_and_registers_that_once(monkeypatch):
    import sayguard.llm as llm_mod
    registered = []
    monkeypatch.setattr(llm_mod, "_atexit_registered", False)
    monkeypatch.setattr(llm_mod.atexit, "register", registered.append)
    g = make_llm({"llm": {"backend": "hailo", "hef": HEF}})
    make_llm({"llm": {"backend": "ollama"}})
    assert registered == [llm_mod.close_all]
    llm_mod.close_all()
    assert g._closed is True
    assert make_llm({"llm": {"backend": "hailo", "hef": HEF}}) is not g          # forgotten once closed


def test_make_llm_hands_the_chip_group_id_to_the_genai_client():
    g = make_llm({"llm": {"backend": "hailo", "hef": HEF}, "chip": {"group_id": "SHARED"}})
    assert g.group_id == "SHARED"


def test_pipeline_stop_does_not_close_the_language_model():
    import inspect
    from sayguard import pipeline
    assert ".llm" not in inspect.getsource(pipeline.Pipeline.stop)


# ---------------------------------------------------------------------------- lead on #23 (from the review of #66): status() is cached

def test_llm_status_checks_the_server_once_for_the_polls_of_a_few_seconds(monkeypatch):
    import sayguard.llm as llm_mod
    now = [1000.0]
    monkeypatch.setattr(llm_mod, "time", __import__("types").SimpleNamespace(monotonic=lambda: now[0]))
    client = LLMClient("http://x", "m")
    with patch("httpx.get", return_value=httpx.Response(200)) as get:
        st = client.status()
        now[0] += llm_mod.STATUS_TTL_S - 0.1
        assert client.status() == st and get.call_count == 1
        now[0] += 0.2
        client.status()
        assert get.call_count == 2
    assert st["online"] is True and st["code"] == "ok" and st["backend"] == "ollama"
    assert get.call_args.kwargs["timeout"] is llm_mod.CHECK_TIMEOUT                     # shorter than a request
    t = llm_mod.CHECK_TIMEOUT
    assert t.connect <= 1 and t.read <= 2
    st["online"] = False
    assert client.status()["online"] is True                                              # callers get a copy


def test_llm_status_a_caller_that_changes_its_answer_does_not_change_the_next_poll(monkeypatch):
    """Within the TTL too: the cached answer itself must not be handed out (review of #23, round 5)."""
    import sayguard.llm as llm_mod
    monkeypatch.setattr(llm_mod, "time", __import__("types").SimpleNamespace(monotonic=lambda: 1000.0))
    client = LLMClient("http://x", "m")
    with patch("httpx.get", return_value=httpx.Response(200)) as get:
        first = client.status()
        first["online"], first["code"] = False, "changed"
        again = client.status()
        assert get.call_count == 1                                          # still the cached check
    assert again["online"] is True and again["code"] == "ok"


def test_make_llm_tells_the_hef_apart_by_the_file_not_by_how_it_is_written(tmp_path):
    g = make_llm({"llm": {"backend": "hailo", "hef": "@work/models/q.hef"}})
    assert make_llm({"llm": {"backend": "hailo", "hef": str(tmp_path / "models" / "q.hef")}}) is g
    assert make_llm({"llm": {"backend": "hailo", "hef": "@work/models/other.hef"}}) is not g


def test_make_llm_takes_a_timeout_left_empty_as_the_default():
    assert make_llm({"llm": {"backend": "ollama", "timeout_s": None}}).timeout == 60
    assert make_llm({"llm": {"backend": "hailo", "hef": HEF, "timeout_s": None}}).timeout == 60


def test_llm_status_polls_that_come_in_together_share_one_check(monkeypatch):
    import threading
    entered, go = threading.Event(), threading.Event()
    calls = []

    def slow_get(url, timeout=None):
        calls.append(url)
        entered.set()
        assert go.wait(10)
        return httpx.Response(200)

    client = LLMClient("http://x", "m")
    outs = [[] for _ in range(5)]
    with patch("httpx.get", side_effect=slow_get):
        threads = [_run_in_thread(client.status, outs[0])]
        assert entered.wait(5)
        threads += [_run_in_thread(client.status, o) for o in outs[1:]]
        go.set()
        for t in threads:
            t.join(10)
    assert len(calls) == 1 and all(o and o[0]["online"] is True for o in outs)


def test_llm_status_is_unreachable_when_the_server_does_not_answer():
    with patch("httpx.get", side_effect=httpx.ConnectError("refused")):
        st = make_llm({"llm": {"base_url": "http://x"}}).status()
    assert st["ok"] is False and st["code"] == "unreachable" and st["backend"] == "ollama"
    assert "http://x" not in (st["error"] or "")


# ---------------------------------------------------------------------------- review of #23, round 6: report keys, timeout

def test_genai_names_the_keys_for_a_prompt_that_leaves_them_to_the_schema(monkeypatch, tmp_path):
    """The daily report's menu question names no key ("Reply with JSON only"): GenAI cannot hold the reply to the
    schema, so the shape goes into the system message. The caller's messages are not changed."""
    from sayguard.report import compute_stats, menu_prompt
    from tests.test_report import CAMS, NOW
    store = _report_store(tmp_path)
    stats = compute_stats(list(store.between(NOW - 24 * 3600, NOW)), CAMS, NOW - 24 * 3600, NOW)
    msgs, issues, schema = menu_prompt(stats, "en")
    before = [dict(m) for m in msgs]
    log, handle, attached = _chip(monkeypatch)
    GenAILLMClient({"hef": HEF}).chat(msgs, fmt=schema)
    sent = handle.llm.calls[0][0]
    assert sent[0]["role"] == "system" and sent[0]["content"].startswith(before[0]["content"])
    item = '{"issue": integer, "fix": integer}'
    assert sent[0]["content"].endswith(f'Reply with JSON of this shape: {{"actions": [{item}, {item}, {item}]}}')
    assert sent[1:] == before[1:] and msgs == before


def test_genai_sends_the_rule_parsers_prompt_as_it_is(monkeypatch):
    """The rule parser's prompt names every key of its schema: nothing is added (task #16: more made it worse)."""
    from sayguard.genai import keys_note
    from sayguard.rules.parser import llm_prompt, llm_schema
    msgs = llm_prompt("B區超過3個人就提醒我", [{"id": "cam01", "name": "Gate", "zone": "zone_b"}],
                      {"zone_b": {"en": "Zone B", "zh": "B區"}})
    assert keys_note(msgs, llm_schema()) is None
    log, handle, attached = _chip(monkeypatch)
    GenAILLMClient({"hef": HEF}).chat(msgs, fmt=llm_schema())
    assert handle.llm.calls[0][0] == msgs


def test_genai_puts_the_keys_in_a_system_message_when_there_is_none(monkeypatch):
    from sayguard.genai import keys_note
    fmt = {"type": "object", "properties": {"a": {"type": "integer"}, "b": {"type": "array", "items": {"type": "string"}}}}
    assert keys_note([{"role": "user", "content": "the a and the b"}], fmt) is None
    assert keys_note([{"role": "user", "content": "x"}], "json") is None
    log, handle, attached = _chip(monkeypatch)
    GenAILLMClient({"hef": HEF}).chat([{"role": "user", "content": "x"}], fmt=fmt)
    sent = handle.llm.calls[0][0]
    assert sent == [{"role": "system", "content": 'Reply with JSON of this shape: {"a": integer, "b": [string, ...]}'},
                    {"role": "user", "content": "x"}]


def test_genai_unwraps_a_json_block_only_when_json_was_asked_for(monkeypatch):
    reply = '```json\n{"a": 1}\n```'
    log = []
    _chip(monkeypatch, llm=_FakeLLM(log, reply=reply + "<|im_end|>"), log=log)
    client = GenAILLMClient({"hef": HEF})
    assert client.chat([{"role": "user", "content": "a"}], fmt="json") == '{"a": 1}'
    assert client.chat([{"role": "user", "content": "a"}]) == reply


def test_the_daily_report_takes_the_genai_reply_for_its_actions(monkeypatch, tmp_path):
    """The report end to end on the GenAI client (a fake chip): the menu question reaches the chip with its keys, and
    the reply becomes the report's actions."""
    from tests.test_report import CAMS, NOW, plan
    log = []
    llm = _FakeLLM(log, reply="```json\n" + plan((0, 2), (1, 0), (2, 1)) + "\n```<|im_end|>")
    _chip(monkeypatch, llm=llm, log=log)
    rep = build_report(_report_store(tmp_path), GenAILLMClient({"hef": HEF}), cameras=CAMS, lang="en", now=NOW)
    assert rep["generator"] == "llm+template", rep["note"]
    assert len(llm.calls) == 1 and "shape" in llm.calls[0][0][0]["content"]


def test_genai_a_reply_that_runs_past_the_timeout_is_let_go_and_raised_not_reported(monkeypatch):
    import types
    now = [100.0]

    def tick():
        now[0] += 1.0                                                   # every look at the clock: a second later
        return now[0]
    monkeypatch.setattr("sayguard.genai.time", types.SimpleNamespace(monotonic=tick))
    log = []
    log, handle, attached = _chip(monkeypatch, llm=_FakeLLM(log, reply="x" * 400), log=log)
    client = GenAILLMClient({"hef": HEF, "timeout_s": 5})
    with pytest.raises(TimeoutError, match="longer than 5 s"):
        client.chat([{"role": "user", "content": "hi"}])
    assert log[-1] == "stream released" and handle.failures == []
    handle.llm.reply = "ok"
    assert client.chat([{"role": "user", "content": "again"}]) == "ok"     # the next request runs


def test_genai_a_reply_past_the_timeout_keeps_the_model_on_the_real_session(real_session, monkeypatch):
    import types
    calls, models, LLM = real_session
    client = GenAILLMClient({"hef": HEF, "timeout_s": 5})
    assert client.chat([{"role": "user", "content": "warm up"}]) == '{"ok": true}'
    now, step = [100.0], [1.0]

    def tick():
        now[0] += step[0]
        return now[0]
    monkeypatch.setattr("sayguard.genai.time", types.SimpleNamespace(monotonic=tick))
    LLM.reply = "y" * 400
    with pytest.raises(TimeoutError):
        client.chat([{"role": "user", "content": "hi"}])
    assert calls[-1] == "stream released" and "llm released" not in calls and calls.count("llm built") == 1
    LLM.reply, step[0] = '{"ok": true}<|im_end|>', 0.0
    assert client.chat([{"role": "user", "content": "again"}]) == '{"ok": true}'
    client.close()
