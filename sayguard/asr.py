"""Speech -> text for spoken safety rules.

Three backends, chosen with `asr.backend` (docs/INTERFACES.md, section 9); `make_asr(cfg)` builds the one this
process uses:

- `transformers` (SpeechToText): Whisper-Small through transformers and PyTorch, on the GPU when there is room and
  on the CPU otherwise. Development only: the installer carries no PyTorch.
- `hailo` (HailoSpeechToText): the Whisper-Small HEF of the Hailo GenAI Model Zoo on the UGen300, through HailoRT
  GenAI's Speech2Text on the process's one VDevice (chip_session.py, user "asr"). No PyTorch.
- `cpu` (CpuSpeechToText): Whisper-Small converted for CTranslate2, through faster-whisper, on the CPU. No PyTorch:
  the fallback when the chip cannot take speech.
- `hailo_sensevoice` (sensevoice.HailoSenseVoice): SenseVoice-Small with its encoder on the UGen300 and the rest in
  numpy on the host. Whisper-Small on the chip turns Chinese characters that its tokenizer splits into two byte tokens
  (庫, 戴, ...) into U+FFFD; SenseVoice's tokens are whole characters. No PyTorch.

Every backend loads its model on the first request (most sessions never speak a rule). Browsers record webm/opus,
ogg, mp4 or wav, so ffmpeg turns everything into the 16 kHz mono float32 Whisper expects. Whisper tends to write
Mandarin in Simplified characters; site managers here read Traditional (Taiwan), so OpenCC converts. torch,
transformers, faster-whisper and hailo_platform are imported lazily, so decoding can be tested without them and the
hailo and cpu backends never import torch or transformers.

The language is chosen per request (the dashboard sends its UI language). A forced wrong language makes Whisper
translate or garble the rule, and its own detector picks from ~100 languages, so a short accented sentence can come
out as Japanese or Cantonese; "auto" therefore only compares the Mandarin and English language tokens where the
backend lets it (transformers, cpu). HailoRT's Speech2Text gives no language scores, so on the chip "auto" lets
Whisper detect, and transcribes again as Mandarin when the text comes back in neither Chinese nor Latin script.

The site's words (server.site_vocabulary) go to Whisper as a decoder prompt, per request; without them short rules
lose their key words ("A區" came back as "H" in testing). HailoRT 5.3's Speech2Text takes no prompt (its generator
parameters are task, language and repetition penalty only), so the hailo backend cannot use them.
"""
from __future__ import annotations

import atexit
import gc
import importlib.util
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from . import codes, resources

log = logging.getLogger("sayguard.asr")


class ModelNotFound(resources.ResourceError):
    """A model file or folder is not there: status code no_model. Still a ResourceError, so callers treat it as
    before."""


SAMPLE_RATE = 16000
MIN_SECONDS = 0.3
MAX_SECONDS = 30.0
FFMPEG_TIMEOUT_S = 30.0
_CJK = re.compile(r"[㐀-鿿]")
# Letters of a script that is neither Chinese nor Latin: kana, hangul, Cyrillic, Greek, Arabic, Hebrew, Thai and the
# Indic scripts. Whisper writes Mandarin this way when its own language detection picked the wrong language.
_OTHER_SCRIPT = re.compile(r"[Ͱ-ϿЀ-ӿ֐-׿؀-ۿऀ-෿฀-๿"
                           r"぀-ヿᄀ-ᇿ가-힯]")
_SUFFIX = re.compile(r"\.[a-z0-9]{1,8}")
AUTO_LANGUAGES = ("zh", "en")   # what "auto" chooses between: the site speaks Mandarin or English
BACKENDS = ("transformers", "hailo", "cpu", "hailo_sensevoice")
DEFAULT_HEF = "@work/models/genai/Whisper-Small.hef"
DEFAULT_CPU_MODEL = "@work/models/faster-whisper-small"
DEFAULT_TIMEOUT_S = 30.0         # one transcription on the chip (the audio is at most MAX_SECONDS long)
CLOSE_WAIT_S = 5.0               # how long close() waits for a request that is running


def _ffmpeg(src: str, data: bytes | None, timeout_s: float) -> subprocess.CompletedProcess:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", src,
           "-t", f"{MAX_SECONDS:g}", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "pipe:1"]
    stdin = {"input": data} if data is not None else {"stdin": subprocess.DEVNULL}
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout_s, check=False,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **stdin)
    except FileNotFoundError:
        raise ValueError("ffmpeg is not on PATH; it is needed to decode audio") from None
    except subprocess.TimeoutExpired:
        raise ValueError(f"ffmpeg did not decode the audio within {timeout_s:.0f} s") from None


def _ffmpeg_from_file(data: bytes, suffix: str, timeout_s: float) -> subprocess.CompletedProcess:
    """Safety net for inputs ffmpeg can only probe when it can seek (odd mp4/mov muxes)."""
    suffix = suffix if _SUFFIX.fullmatch(suffix) else ".bin"
    fd, path = tempfile.mkstemp(suffix=suffix, prefix="sayguard_asr_")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        return _ffmpeg(path, None, timeout_s)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _release_partial() -> None:
    """Return memory a failed model load left behind (never imports torch just for this)."""
    torch = sys.modules.get("torch")
    try:
        gc.collect()
        if torch is not None and torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


def _error_text(proc: subprocess.CompletedProcess) -> str:
    lines = proc.stderr.decode("utf-8", "replace").strip().splitlines()
    return lines[-1] if lines else f"ffmpeg exit code {proc.returncode}"


def decode_audio(data: bytes, filename: str = "", timeout_s: float = FFMPEG_TIMEOUT_S) -> np.ndarray:
    """Any audio ffmpeg can read -> mono 16 kHz float32 samples, truncated to 30 s."""
    if not data:
        raise ValueError("empty audio")
    proc = _ffmpeg("pipe:0", data, timeout_s)
    if proc.returncode != 0 or not proc.stdout:
        proc = _ffmpeg_from_file(data, Path(filename or "").suffix.lower(), timeout_s)
    if proc.returncode != 0:
        raise ValueError(f"could not decode audio ({filename or 'upload'}): {_error_text(proc)}")
    raw = proc.stdout[: len(proc.stdout) // 4 * 4]
    audio = np.frombuffer(raw, dtype="<f4")
    if audio.size < MIN_SECONDS * SAMPLE_RATE:
        raise ValueError(f"audio too short ({audio.size / SAMPLE_RATE:.2f} s); "
                         f"need at least {MIN_SECONDS} s of speech")
    return audio[: int(MAX_SECONDS * SAMPLE_RATE)].astype(np.float32)


def missing_files(folder: str | os.PathLike, needed: tuple[tuple[str, ...], ...]) -> list[str]:
    """The entries of `needed` that `folder` lacks. Each entry is a group of names, any one of which will do
    ("model.safetensors" or "pytorch_model.bin"); a missing group is shown as "a or b"."""
    root = Path(folder)
    return [" or ".join(group) for group in needed if not any((root / name).is_file() for name in group)]


def check_model_folder(what: str, folder: str | os.PathLike, needed: tuple[tuple[str, ...], ...]) -> None:
    """ModelNotFound naming the folder and the missing files, before any library is asked to load it. A folder
    that is there but half copied (or empty) is as missing as no folder: the libraries would raise a plain OSError
    for it, which status() could only call "error"."""
    if not Path(folder).is_dir():
        raise ModelNotFound(f"{what} folder not found: {folder}")
    lost = missing_files(folder, needed)
    if lost:
        raise ModelNotFound(f"{what} folder {folder} is missing {', '.join(lost)}")


def _clean_vocabulary(vocabulary: dict[str, str] | None) -> dict[str, str]:
    return {k: v for k, v in (vocabulary or {}).items() if v}


def _strip_prompt(text: str, vocab: str) -> str:
    """Some versions return the prompt with the transcript."""
    vocab = vocab.strip()
    if vocab and text.startswith(vocab):
        return text[len(vocab):].strip()
    return text


class _SpeechBase:
    """What every backend shares: the status dict, the language choice, decoding before loading, one request at a
    time, and close(). A backend adds _loaded(), _load_model() -> (device, note), _infer() and _unload()."""

    backend = ""

    def __init__(self, language: str | None = "zh", vocabulary: dict[str, str] | None = None):
        self.language = language or None
        self.vocabulary = _clean_vocabulary(vocabulary)
        self._lock = threading.Lock()
        self._converter = None
        self._closed = False
        self._st = ("idle", codes.IDLE, "")      # (state, code, reason): stored and read as one
        self._device: str | None = None
        self._calls = 0
        self._total_ms = 0.0

    # ---------------------------------------------------------------- status
    def status(self) -> dict:
        """{"state", "ok", "code", "error", "retry_in_s", ...} (docs/INTERFACES.md, section 6). The model loads
        on the first request, so "idle" is the normal state before that; a failed load is tried again by the
        next request, so there is no countdown (retry_in_s is None)."""
        state, code, reason = self._st
        avg = self._total_ms / self._calls if self._calls else 0.0
        return {"state": state, "ok": code in codes.USABLE, "code": code,
                "error": reason if state == "error" else None, "retry_in_s": None, "backend": self.backend,
                "device": self._device, "reason": reason, "calls": self._calls, "avg_ms": round(avg, 1)}

    def _set_state(self, state: str, code: str, reason: str = "") -> None:
        # Scrubbed and cut once here, not on every status() call: that is read on every /api/state poll, and
        # a load error can be long. Scrub first, cut after (codes.scrub_paths).
        self._st = (state, code, codes.scrub_paths(reason)[:300])

    # ---------------------------------------------------------------- requests
    def transcribe(self, data: bytes, filename: str = "audio.webm", language: str | None = None,
                   vocabulary: dict[str, str] | None = None) -> dict:
        """Decode first so a bad upload never triggers a model load; ms excludes the one-off load.
        language: "zh" | "en" | "auto" (Mandarin or English, detected); None -> the configured default.
        vocabulary: {"zh": "...", "en": "..."} site words for the decoder prompt (server.site_vocabulary, current
        config); None -> the words given to the constructor."""
        language = self._pick_language(language)
        vocab = self.vocabulary if vocabulary is None else _clean_vocabulary(vocabulary)
        t0 = time.perf_counter()
        audio = decode_audio(data, filename)
        decode_s = time.perf_counter() - t0
        with self._lock:
            try:
                if self._closed:
                    raise resources.ResourceError("the speech model is closed")
                self._ensure_loaded()
                t1 = time.perf_counter()
                text, lang = self._infer(audio, language, vocab)
                ms = int((decode_s + time.perf_counter() - t1) * 1000)
                self._calls += 1
                self._total_ms += ms
            finally:
                if self._closed:        # a close() that gave up waiting for this request leaves the model to it
                    self._unload()
        return {"text": text, "language": lang, "ms": ms, "device": self._device}

    def _pick_language(self, language: str | None) -> str:
        """Request value -> a Whisper language code or "auto"; ValueError (HTTP 400) for anything else.
        A configured default of None means "auto" too."""
        if not language:
            return self.language or "auto"
        code = language.strip().lower().replace("_", "-").split("-")[0]   # "zh-TW" -> "zh"
        if code == "auto" or code in AUTO_LANGUAGES:
            return code
        raise ValueError(f"unsupported language {language!r}; use one of {', '.join(AUTO_LANGUAGES)} or auto")

    def _to_traditional(self, text: str) -> str:
        if _CJK.search(text):
            return self._converter.convert(text).strip()
        return text

    @staticmethod
    def _make_converter():
        from opencc import OpenCC
        return OpenCC("s2twp")

    # ---------------------------------------------------------------- loading
    def _loaded(self) -> bool:
        raise NotImplementedError

    def _load_model(self) -> tuple[str, str]:
        raise NotImplementedError

    def _infer(self, audio: np.ndarray, language: str, vocab: dict[str, str]) -> tuple[str, str | None]:
        raise NotImplementedError

    def _unload(self) -> None:
        """Drop the model (a failed load, close()). The lock is held or nobody else can run."""

    def _ensure_loaded(self) -> None:
        if self._loaded():
            return
        self._set_state("loading", codes.LOADING)
        failed: str | None = None
        code = codes.ERROR
        try:
            device, note = self._load_model()
        except ModelNotFound as e:
            self._set_state("error", codes.NO_MODEL, str(e))
            raise
        except resources.ResourceError as e:          # not enough memory, which may be there next time
            self._set_state("error", codes.ERROR, str(e))
            raise
        except Exception as e:
            failed = f"{type(e).__name__}: {e}"
            code = codes.for_load_error(e)      # no_runtime when torch, transformers, faster-whisper or opencc is missing
            log.warning("ASR model failed to load", exc_info=True)
        if failed is not None:
            # Clean up only after the handler has exited: until then e.__traceback__ pins the
            # from_pretrained frames and the half-loaded model, so gc/empty_cache free nothing
            # and the VRAM stays reserved for every later require() (same fix as verify.py).
            self._unload()
            self._set_state("error", code, failed)
            raise resources.ResourceError(f"ASR model failed to load: {failed}")
        self._device = device
        self._set_state("ready", codes.OK, note)

    def close(self) -> None:
        """After this, transcribe() raises ResourceError. Waits up to CLOSE_WAIT_S for a request that is running;
        if it is still running then, that request drops the model when it ends. make_asr closes the object it
        replaces and, once, the one that is left at process exit."""
        self._closed = True
        if not self._lock.acquire(timeout=CLOSE_WAIT_S):
            log.warning("speech model close(): a request is still running; it drops the model when it ends")
            return
        try:
            self._unload()
            self._set_state("closed", codes.DISABLED)
        finally:
            self._lock.release()


# ==================================================================== transformers (PC, PyTorch)
TRANSFORMERS_FILES = (
    ("config.json",),
    ("preprocessor_config.json",),
    ("tokenizer.json", "vocab.json"),
    ("model.safetensors", "model.safetensors.index.json", "pytorch_model.bin", "pytorch_model.bin.index.json"),
)


class SpeechToText(_SpeechBase):
    """Whisper through transformers and PyTorch: on the GPU when the memory guard agrees, else on the CPU."""

    backend = "transformers"

    def __init__(self, model_dir: str, language: str | None = "zh", vocabulary: dict[str, str] | None = None):
        super().__init__(language, vocabulary)
        self.model_dir = model_dir
        self._model = None
        self._processor = None

    def _loaded(self) -> bool:
        return self._model is not None

    def _load_model(self) -> tuple[str, str]:
        device, note = self._pick_device()
        self._load(device)
        return device, note

    def _unload(self) -> None:
        self._model = self._processor = None
        _release_partial()

    def _infer(self, audio: np.ndarray, language: str, vocab: dict[str, str]) -> tuple[str, str | None]:
        try:
            return self._generate(audio, language, vocab)
        except RuntimeError as e:
            if "out of memory" not in str(e).lower():
                raise
            raise resources.ResourceError(f"ASR ran out of memory on {self._device}: {e}") from e

    def _pick_device(self) -> tuple[str, str]:
        import torch
        try:
            resources.require("ASR", gpu_gb=1.5, ram_gb=3.0)
        except resources.ResourceError as gpu_err:
            try:
                resources.require("ASR (CPU)", ram_gb=3.0)
            except resources.ResourceError:
                raise gpu_err from None
            return "cpu", f"running on CPU: {gpu_err}"
        return ("cuda", "") if torch.cuda.is_available() else ("cpu", "no CUDA device")

    def _load(self, device: str) -> None:
        check_model_folder("ASR model", self.model_dir, TRANSFORMERS_FILES)
        import torch
        converter = self._make_converter()
        with resources.IMPORT_LOCK:
            from transformers import WhisperForConditionalGeneration, WhisperProcessor

        dtype = torch.float16 if device == "cuda" else torch.float32
        processor = WhisperProcessor.from_pretrained(self.model_dir)
        model = WhisperForConditionalGeneration.from_pretrained(self.model_dir, dtype=dtype, device_map=device)
        model.eval()
        self._converter = converter
        self._processor, self._model = processor, model

    def _detect_zh_en(self, feats) -> str | None:
        """Mandarin or English, whichever language token scores higher.  Same single decoder
        step as WhisperGenerationMixin.detect_language (start token -> logits of the next
        token), but the argmax is taken over <|zh|> and <|en|> only.  None (let generate()
        decide) if the checkpoint has no such tokens, e.g. an English-only model."""
        import torch

        gc_ = self._model.generation_config
        lang_to_id = getattr(gc_, "lang_to_id", None) or {}
        ids = [lang_to_id.get(f"<|{c}|>") for c in AUTO_LANGUAGES]
        if None in ids:
            return None
        start = torch.full((feats.shape[0], 1), gc_.decoder_start_token_id, dtype=torch.long, device=self._model.device)
        logits = self._model(input_features=feats[:, :, :3000], decoder_input_ids=start, use_cache=False).logits[:, -1]
        return AUTO_LANGUAGES[int(logits[0, ids].argmax())]

    def _generate(self, audio: np.ndarray, language: str, vocabulary: dict[str, str]) -> tuple[str, str | None]:
        import torch

        feats = self._processor.feature_extractor(audio, sampling_rate=SAMPLE_RATE,
                                                  return_tensors="pt").input_features
        feats = feats.to(self._model.device, dtype=self._model.dtype)
        with torch.inference_mode():
            lang = self._detect_zh_en(feats) if language == "auto" else language
            vocab = vocabulary.get(lang or "", "")
            kwargs = {}
            if vocab:
                kwargs["prompt_ids"] = self._processor.get_prompt_ids(vocab, return_tensors="pt").to(self._model.device)
            ids = self._model.generate(feats, language=lang, task="transcribe", **kwargs)
        text = self._processor.tokenizer.batch_decode(ids, skip_special_tokens=True)[0].strip()
        text = _strip_prompt(text, vocab)
        return self._to_traditional(text), lang


# ==================================================================== hailo (UGen300, HailoRT GenAI)
def hailo_genai_installed() -> bool:
    """True if HailoRT's GenAI package can be imported (says nothing about the chip)."""
    try:
        return importlib.util.find_spec("hailo_platform.genai") is not None
    except Exception:
        return False


class HailoSpeechToText(_SpeechBase):
    """Whisper-Small's HEF through HailoRT GenAI's Speech2Text, on the process's one VDevice (ChipSession).

    The first request attaches the "asr" user to the session (which opens the chip if nobody has yet) and builds
    Speech2Text(vdevice, hef) there; every request is one Handle.run(), so a failure of the chip reaches the session
    only after the model has left the request's frame. While the chip cannot take the request (unplugged, busy, the
    HEF refused, ...) transcribe() raises the session's ChipUnavailable as it is: /api/asr answers 503 with
    Retry-After. status() then shows the chip's code, as the detector's does."""

    backend = "hailo"

    def __init__(self, hef: str, language: str | None = "zh", vocabulary: dict[str, str] | None = None,
                 group_id: str | None = None, timeout_s: float = DEFAULT_TIMEOUT_S):
        super().__init__(language, vocabulary)
        self.hef = hef
        self.group_id = group_id
        self.timeout_s = float(timeout_s)
        self._handle = None

    def _loaded(self) -> bool:
        return self._handle is not None

    def _load_model(self) -> tuple[str, str]:
        if not hailo_genai_installed():
            raise ImportError("hailo_platform.genai is not installed (HailoRT 5.x wheel)")
        if not os.path.isfile(self.hef):
            raise ModelNotFound(f"speech model HEF not found: {self.hef}")
        self._converter = self._make_converter()
        from .chip_session import get_session
        hef = self.hef

        def build(vdevice):
            from hailo_platform.genai import Speech2Text
            return Speech2Text(vdevice, hef)

        def release(model):
            model.release()

        self._handle = get_session(group_id=self.group_id).attach("asr", build, release)
        return "hailo", ""

    def _unload(self) -> None:
        handle, self._handle = self._handle, None
        if handle is not None:
            try:
                handle.close()
            except Exception as e:
                log.warning("speech model could not close its chip handle: %s", type(e).__name__)

    def _run(self, audio: np.ndarray, language: str | None) -> str:
        from hailo_platform.genai import Speech2TextTask

        from .chip_session import ChipRunError
        timeout_ms = int(self.timeout_s * 1000)

        def fn(model):
            # Only the chip call is in here, and its failure is the chip's: Handle.run reports it to the session
            # once this frame, which holds the model, is gone.
            try:
                return model.generate_all_text(audio, task=Speech2TextTask.TRANSCRIBE, language=language,
                                               timeout_ms=timeout_ms)
            except Exception as e:
                # Only HailoRT's own errors are the chip's (genai.is_chip_failure); anything else, such as a bad
                # argument or a Python error, is raised as it is and does not reset the chip (the detector shares it).
                from .genai import is_chip_failure
                if is_chip_failure(e):
                    raise ChipRunError(e) from e
                raise

        from .chip_session import ChipUnavailable
        try:
            text = self._handle.run(fn)
        except ChipUnavailable:
            raise
        except Exception as e:
            # Reported to the session already (it reopens the chip on the next request); the request gets a 503.
            raise resources.ResourceError(f"speech on the UGen300 failed: {type(e).__name__}: {e}") from None
        return str(text or "").strip()

    def _infer(self, audio: np.ndarray, language: str, vocab: dict[str, str]) -> tuple[str, str | None]:
        audio = np.ascontiguousarray(audio, dtype=np.float32)
        if language != "auto":
            return self._to_traditional(self._run(audio, language)), language
        text = self._run(audio, None)
        if _OTHER_SCRIPT.search(text):         # neither Mandarin nor English: Whisper picked the wrong language
            text, lang = self._run(audio, "zh"), "zh"
        else:
            lang = "zh" if _CJK.search(text) else "en"
        return self._to_traditional(text), lang

    def status(self) -> dict:
        """As the other backends, but once the model is attached the code is the chip's: the model's own build
        status when the chip refused the HEF, else the session's (unplugged, busy, fault, ...)."""
        s = super().status()
        handle = self._handle
        if handle is None or self._closed or s["state"] != "ready":
            return s
        try:
            st = handle._build_st if handle._build_st.code != codes.OK else handle._session._st
            code, error, held = st.code, st.error, st.holder
            expiry = getattr(st, "expiry", None)
            if expiry is not None and time.monotonic() > expiry[0]:     # "loading" turns into what it really is
                code, error, held = expiry[1:]
        except Exception as e:                  # status() answers whatever state the session is in
            code, error, held = codes.ERROR, f"chip status unreadable ({type(e).__name__})", None
        ok = code in codes.USABLE
        s.update(ok=ok, code=code, error=None if ok else codes.scrub_paths(error or code)[:300])
        if not ok:
            s["state"] = "error"
        if code == codes.BUSY and held:
            s["holder"] = dict(held)
        return s


# ==================================================================== cpu (faster-whisper, no PyTorch)
CPU_FILES = (
    ("model.bin",),
    ("config.json",),
    ("tokenizer.json",),
    ("vocabulary.json", "vocabulary.txt"),
)


class CpuSpeechToText(_SpeechBase):
    """Whisper-Small converted for CTranslate2 (int8), through faster-whisper, on the CPU. Needs no PyTorch.
    Keeps what the PC path does: the site's words as initial prompt, and "auto" decided between the Mandarin and
    English language scores only."""

    backend = "cpu"

    def __init__(self, model_dir: str, language: str | None = "zh", vocabulary: dict[str, str] | None = None,
                 compute_type: str = "int8", threads: int = 0):
        super().__init__(language, vocabulary)
        self.model_dir = model_dir
        self.compute_type = compute_type
        self.threads = int(threads or 0)
        self._model = None

    def _loaded(self) -> bool:
        return self._model is not None

    def _load_model(self) -> tuple[str, str]:
        check_model_folder("ASR model", self.model_dir, CPU_FILES)
        resources.require("ASR (CPU)", ram_gb=1.5)
        converter = self._make_converter()
        with resources.IMPORT_LOCK:
            from faster_whisper import WhisperModel
        self._model = WhisperModel(self.model_dir, device="cpu", compute_type=self.compute_type,
                                   cpu_threads=self.threads, local_files_only=True)
        self._converter = converter
        return "cpu", ""

    def _unload(self) -> None:
        self._model = None
        gc.collect()

    def _detect_zh_en(self, audio: np.ndarray) -> str | None:
        """Mandarin or English, whichever scores higher in faster-whisper's language detection; None (let Whisper
        decide) when neither is among the scores."""
        _lang, _prob, scores = self._model.detect_language(audio)
        probs = dict(scores or [])
        known = [c for c in AUTO_LANGUAGES if c in probs]
        return max(known, key=probs.__getitem__) if known else None

    def _infer(self, audio: np.ndarray, language: str, vocabulary: dict[str, str]) -> tuple[str, str | None]:
        lang = self._detect_zh_en(audio) if language == "auto" else language
        vocab = vocabulary.get(lang or "", "")
        segments, _info = self._model.transcribe(audio, language=lang, task="transcribe",
                                                 initial_prompt=vocab or None, beam_size=5,
                                                 condition_on_previous_text=False, vad_filter=False)
        text = "".join(seg.text for seg in segments).strip()
        return self._to_traditional(_strip_prompt(text, vocab)), lang


# ==================================================================== misconfigured
class _Misconfigured(_SpeechBase):
    """`asr.backend` names no backend: status() says so, every request is refused with a 503."""

    def __init__(self, backend: str, language: str | None = "zh"):
        super().__init__(language)
        self.backend = backend
        self._set_state("error", codes.ERROR, f"unknown asr.backend {backend!r}; use one of {', '.join(BACKENDS)}")

    def _loaded(self) -> bool:
        return False

    def _ensure_loaded(self) -> None:
        raise resources.ResourceError(self._st[2])


# ==================================================================== make_asr
_made: tuple[tuple, Any] | None = None
_made_lock = threading.Lock()


def _settings(cfg: dict | None) -> tuple[tuple, Any]:
    """(key, factory) for the speech object `cfg` asks for. The key holds what needs a new model when it changes;
    the default language and the words do not (the language is updated in place, the words come per request)."""
    from .config import resolve
    cfg = cfg or {}
    a = cfg.get("asr") or {}
    backend = str(a.get("backend") or "transformers").strip().lower()
    language = a.get("language", "zh")
    if backend == "transformers":
        model = str(resolve(a.get("model", "")))
        return (backend, model), lambda: SpeechToText(model, language)
    if backend == "hailo":
        hef = str(resolve(a.get("hef") or DEFAULT_HEF))
        group = (cfg.get("chip") or {}).get("group_id")
        group = None if group is None else str(group)
        timeout = float(a.get("timeout_s") or DEFAULT_TIMEOUT_S)
        return (backend, hef, group, timeout), lambda: HailoSpeechToText(hef, language, group_id=group,
                                                                         timeout_s=timeout)
    if backend == "hailo_sensevoice":
        from .sensevoice import DEFAULT_DIR, HailoSenseVoice
        folder = str(resolve(a.get("sensevoice_dir") or DEFAULT_DIR))
        group = (cfg.get("chip") or {}).get("group_id")
        group = None if group is None else str(group)
        timeout = float(a.get("timeout_s") or DEFAULT_TIMEOUT_S)
        return (backend, folder, group, timeout), lambda: HailoSenseVoice(folder, language, group_id=group,
                                                                           timeout_s=timeout)
    if backend == "cpu":
        model = str(resolve(a.get("cpu_model") or DEFAULT_CPU_MODEL))
        compute = str(a.get("compute_type") or "int8")
        threads = int(a.get("threads") or 0)
        return (backend, model, compute, threads), lambda: CpuSpeechToText(model, language, compute_type=compute,
                                                                            threads=threads)
    return ("?", backend), lambda: _Misconfigured(backend, language)


def make_asr(cfg: dict | None = None):
    """The speech object for `cfg` (docs/INTERFACES.md, section 9): transcribe(data, filename, language,
    vocabulary=None) -> dict, status() -> dict, close().

    One object per process for the same settings, so a pipeline rebuild (a camera change) gets the same object back
    and never reloads the model. Settings that need another model (asr.backend, the model or HEF path, chip.group_id)
    give a new object and close the old one; a change of asr.language only changes the default of the object there
    is. The object left at process exit is closed once (atexit)."""
    global _made
    key, factory = _settings(cfg)
    language = ((cfg or {}).get("asr") or {}).get("language", "zh")
    old = None
    with _made_lock:
        if _made is not None and _made[0] == key and not _made[1]._closed:
            obj = _made[1]
            obj.language = language or None
            return obj
        if _made is not None:
            old = _made[1]
        obj = factory()
        _made = (key, obj)
    if old is not None:
        old.close()
    return obj


def _close_at_exit() -> None:
    global _made
    with _made_lock:
        made, _made = _made, None
    if made is not None:
        try:
            made[1].close()
        except Exception:
            log.warning("error closing the speech model at exit", exc_info=True)


def _reset_for_tests() -> None:
    """Close and forget the object make_asr keeps. Tests only."""
    _close_at_exit()


atexit.register(_close_at_exit)
