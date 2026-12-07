"""status()["code"] of the model parts other than the detector: verifier, speech model, language model,
open vocabulary (docs/INTERFACES.md, section 6). The detector's codes are in test_hailo_backend.py.
Every part reports {"ok", "code", "error", "retry_in_s"} at least; no model is loaded here, the loads fail or
succeed on purpose."""
from __future__ import annotations

import logging
import os
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from sayguard import asr, codes, verify
from sayguard.llm import LLMClient
from sayguard.pipeline import Pipeline
from sayguard.resources import ResourceError
from sayguard.site_pipeline import SitePipeline

FIELDS = {"ok", "code", "error", "retry_in_s"}


# ------------------------------------------------------------------ the one rule for a failed load
@pytest.mark.parametrize("error, code", [
    (ImportError("No module named 'torch'"), "no_runtime"),
    (ModuleNotFoundError("No module named 'clip'"), "no_runtime"),
    (FileNotFoundError("probe.npz"), "no_model"),
    (ResourceError("not enough GPU memory"), "error"),
    (RuntimeError("CUDA error"), "error"),
    (OSError("cannot read the file"), "error"),
])
def test_for_load_error(error, code):
    assert codes.for_load_error(error) == code
    assert code in codes.CODES


# ------------------------------------------------------------------ verifier
class Backend:
    label = "Fake"
    device = "cpu"

    def __init__(self, error=None, gate=None):
        self.error, self.gate, self.loads = error, gate, 0

    def load(self):
        self.loads += 1
        if self.gate:
            self.gate.wait(5)
        if self.error:
            raise self.error

    def judge(self, crop):
        return True, "p=1"

    def unload(self):
        pass


def test_verifier_idle_and_disabled():
    s = verify.Verifier(Backend(), SimpleNamespace()).status()
    assert FIELDS <= set(s) and (s["code"], s["ok"], s["error"], s["retry_in_s"]) == ("idle", True, None, None)
    s = verify.Verifier(Backend(), SimpleNamespace(), enabled=False).status()
    assert (s["code"], s["ok"], s["error"]) == ("disabled", False, None)      # switched off: not "ok", but not broken
    assert codes.level(s["code"], "verifier") == "ok"


@pytest.mark.parametrize("error, code", [
    (ImportError("No module named 'transformers'"), "no_runtime"),
    (FileNotFoundError("clip probe not found"), "no_model"),
    (ResourceError("not enough GPU memory"), "error"),
    (RuntimeError("boom"), "error"),
])
def test_verifier_unavailable_says_why(error, code):
    v = verify.Verifier(Backend(error), SimpleNamespace())
    assert v._ensure_model() is False
    s = v.status()
    assert s["state"] == "unavailable" and s["code"] == code and not s["ok"]
    assert str(error) in s["error"] and 0 < s["retry_in_s"] <= verify.RETRY_S


def test_verifier_loading_then_ok():
    gate = threading.Event()
    v = verify.Verifier(Backend(gate=gate), SimpleNamespace())
    t = threading.Thread(target=v._ensure_model)
    t.start()
    deadline = time.time() + 5
    while v.status()["state"] != "loading" and time.time() < deadline:
        time.sleep(0.01)
    s = v.status()
    assert (s["code"], s["ok"], s["error"]) == ("loading", False, None)
    gate.set()
    t.join(5)
    s = v.status()
    assert (s["state"], s["code"], s["ok"], s["error"], s["retry_in_s"]) == ("ready", "ok", True, None, None)


def test_verifier_recovers_after_a_failed_load():
    v = verify.Verifier(Backend(FileNotFoundError("probe")), SimpleNamespace())
    v._ensure_model()
    assert v.status()["code"] == "no_model"
    v.backend.error = None
    v._fail_ts = 0.0                              # the retry time has passed
    assert v._ensure_model() is True
    assert v.status()["code"] == "ok" and v.status()["error"] is None


# ------------------------------------------------------------------ speech model
def speech(monkeypatch, load=None, device=("cpu", "")):
    s = asr.SpeechToText("models/whisper")
    monkeypatch.setattr(s, "_pick_device", lambda: device)
    monkeypatch.setattr(s, "_load", load or (lambda dev: setattr(s, "_model", object())))
    return s


def test_asr_idle_before_its_first_request():
    s = asr.SpeechToText("models/whisper").status()
    assert FIELDS <= set(s) and (s["state"], s["code"], s["ok"], s["error"], s["retry_in_s"]) == \
        ("idle", "idle", True, None, None)


def test_asr_loading_then_ok(monkeypatch):
    seen = []
    stt = speech(monkeypatch, load=lambda dev: (seen.append(stt.status()), setattr(stt, "_model", object())))
    stt._ensure_loaded()
    assert (seen[0]["code"], seen[0]["ok"]) == ("loading", False)
    s = stt.status()
    assert (s["state"], s["code"], s["ok"], s["error"], s["device"]) == ("ready", "ok", True, None, "cpu")


def test_asr_no_model(monkeypatch):
    def missing(dev):
        raise asr.ModelNotFound("ASR model folder not found: models/whisper")

    stt = speech(monkeypatch, load=missing)
    with pytest.raises(ResourceError):               # still a ResourceError, as callers expect
        stt._ensure_loaded()
    s = stt.status()
    assert s["code"] == "no_model" and not s["ok"] and "not found" in s["error"]


def test_asr_no_runtime_when_torch_or_transformers_are_missing(monkeypatch):
    def not_installed(dev):
        raise ImportError("No module named 'transformers'")

    stt = speech(monkeypatch, load=not_installed)
    with pytest.raises(ResourceError, match="failed to load"):
        stt._ensure_loaded()
    s = stt.status()
    assert s["code"] == "no_runtime" and not s["ok"] and "transformers" in s["error"]


def test_asr_not_enough_memory_is_an_error_that_the_next_request_retries(monkeypatch):
    def full(dev):
        raise ResourceError("ASR needs 1.5 GB of GPU memory")

    stt = speech(monkeypatch, load=full)
    with pytest.raises(ResourceError):
        stt._ensure_loaded()
    s = stt.status()
    assert s["code"] == "error" and s["retry_in_s"] is None and "1.5 GB" in s["error"]
    monkeypatch.setattr(stt, "_load", lambda dev: setattr(stt, "_model", object()))
    stt._ensure_loaded()
    assert stt.status()["code"] == "ok"


def test_asr_any_other_failure_is_an_error(monkeypatch):
    def broken(dev):
        raise RuntimeError("weights are corrupt")

    stt = speech(monkeypatch, load=broken)
    with pytest.raises(ResourceError):
        stt._ensure_loaded()
    s = stt.status()
    assert s["code"] == "error" and "weights are corrupt" in s["error"]


def test_asr_error_is_scrubbed_before_it_is_cut_to_300(monkeypatch, caplog):
    text = straddling("C:\\Users\\Jane Doe\\models\\whisper.bin", "Jane D", "RuntimeError: ", 300)

    def broken(dev):
        raise RuntimeError(text)

    stt = speech(monkeypatch, load=broken)
    with caplog.at_level(logging.WARNING), pytest.raises(ResourceError):
        stt._ensure_loaded()
    s = stt.status()
    for shown in (s["error"], s["reason"]):
        assert "Jane" not in shown and shown.endswith("whisper.bin") and len(shown) <= 300
    assert "Jane Doe" in caplog.text                                  # the log keeps the whole text


def test_asr_a_very_long_error_is_cut(monkeypatch):
    def broken(dev):
        raise RuntimeError("x" * 1_000_000)

    stt = speech(monkeypatch, load=broken)
    with pytest.raises(ResourceError):
        stt._ensure_loaded()
    s = stt.status()
    assert len(s["error"]) == 300 and len(s["reason"]) == 300


# ------------------------------------------------------------------ language model
def test_llm_ok_and_unreachable(monkeypatch):
    monkeypatch.setattr("sayguard.llm.STATUS_TTL_S", 0)      # status() keeps its answer a few seconds (#23); not here
    llm = LLMClient("http://llm.invalid:11434", "qwen")
    monkeypatch.setattr("sayguard.llm.httpx.get", lambda *a, **k: SimpleNamespace(status_code=200))
    s = llm.status()
    assert FIELDS <= set(s)
    assert (s["ok"], s["code"], s["error"], s["online"], s["model"]) == (True, "ok", None, True, "qwen")

    def refused(*a, **k):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr("sayguard.llm.httpx.get", refused)
    s = llm.status()
    assert (s["ok"], s["code"], s["online"]) == (False, "unreachable", False) and s["error"]
    assert "llm.invalid" not in str(s)                  # /api/state can be read over the LAN: no server address
    monkeypatch.setattr("sayguard.llm.httpx.get", lambda *a, **k: SimpleNamespace(status_code=500))
    assert llm.status()["code"] == "unreachable"
    assert codes.level("unreachable", "llm") == "warning"      # rules still work through the code-only parser


# ------------------------------------------------------------------ open vocabulary
class FakeOV:
    def __init__(self, ready=True):
        self.ready = ready

    def ready_for(self, names):
        return self.ready

    def set_classes(self, names):
        pass


def ov_pipe(wanted=("forklift",), enabled=True, busy=False, ov=None, error=None, retry_at=0.0, code=codes.ERROR):
    fake = SimpleNamespace(
        engine=SimpleNamespace(all_objects=lambda: set(wanted)), _ov_wanted=lambda: set(wanted),
        _ov_lock=threading.Lock(), _ov_enabled=enabled, _ov=ov, _ov_error=error, _ov_retry_at=retry_at,
        _ov_code=code, _ov_busy=lambda: busy, stats={"ov_ms": 0.0})
    fake._ov_status_code = lambda ready, b, err, err_code=None: Pipeline._ov_status_code(fake, ready, b, err, err_code)
    fake._ov_failed = lambda *a, **k: Pipeline._ov_failed(fake, *a, **k)
    return fake


@pytest.mark.parametrize("status_of", [Pipeline._ov_status, SitePipeline._ov_status])
def test_open_vocab_codes_by_state(status_of):
    def code_of(**kw):
        s = status_of(ov_pipe(**kw), time.time())
        assert FIELDS <= set(s) and s["ok"] == (s["code"] in codes.USABLE)
        return s["code"], s

    assert code_of(enabled=False)[0] == "disabled"
    assert code_of(wanted=())[0] == "idle"                                  # no rule asks for objects
    assert code_of(busy=True)[0] == "loading"                               # the background thread is building it
    assert code_of(ov=FakeOV(ready=True))[0] == "ok"
    assert code_of()[0] == "idle"                                           # wanted, not loaded yet, nothing failed
    code, s = code_of(error="ImportError: ultralytics", code=codes.NO_RUNTIME, retry_at=time.time() + 60)
    assert code == "no_runtime" and s["error"] and 0 < s["retry_in_s"] <= 60 and not s["ok"]
    assert code_of(error="x", code=codes.NO_MODEL)[0] == "no_model"
    assert code_of(error="x", code=codes.ERROR)[0] == "error"
    assert code_of(error="x", code=codes.ERROR, wanted=())[0] == "idle"     # an old error nobody needs any more


@pytest.mark.parametrize("status_of", [Pipeline._ov_status, SitePipeline._ov_status])
def test_open_vocab_error_and_loading_at_once_is_loading(status_of):
    """A retry that is building the model right now hides the error of the one before."""
    s = status_of(ov_pipe(error="x", code=codes.NO_MODEL, busy=True), time.time())
    assert s["code"] == "loading" and s["error"] is None
    # and the code on its own does not depend on _ov_status having dropped the error first
    assert Pipeline._ov_status_code(ov_pipe(), False, True, "x", codes.NO_MODEL) == "loading"


def test_open_vocab_code_is_the_one_read_together_with_the_error():
    """A load that fails again after _ov_status read the error must not change the code shown with it (the
    background thread writes _ov_code at any moment; _ov_status reads both under the lock)."""
    pipe = ov_pipe(error="x", code=codes.ERROR)      # what a new failure has just written
    assert Pipeline._ov_status_code(pipe, False, False, "x", codes.NO_MODEL) == "no_model"      # what was read with it
    assert Pipeline._ov_status_code(pipe, False, False, "x") == "error"      # nothing was handed over: the current one


@pytest.mark.parametrize("error, code, permanent", [
    (ImportError("No module named 'ultralytics'"), "no_runtime", True),
    (FileNotFoundError("yolov8s-worldv2.pt"), "no_model", True),
    (ResourceError("not enough GPU memory"), "error", False),
    (RuntimeError("CUDA error"), "error", False),
])
def test_open_vocab_load_failure_is_sorted_into_a_code(error, code, permanent):
    pipe = ov_pipe()

    def fail():
        raise error

    pipe._build_ov = fail
    Pipeline._ov_prepare(pipe, {"forklift"})
    s = Pipeline._ov_status(pipe, time.time())
    assert s["code"] == code and not s["ok"] and type(error).__name__ in s["error"]
    assert (s["retry_in_s"] is None) == permanent                   # a missing wheel or file is not retried


def test_open_vocab_a_failed_inference_is_an_error_not_a_missing_model():
    pipe = ov_pipe()
    Pipeline._ov_failed(pipe, "RuntimeError: CUDA error", False, retry_s=30)
    assert pipe._ov_code == "error"
    Pipeline._ov_failed(pipe, "FileNotFoundError: x", True, retry_s=30, code=codes.NO_MODEL)
    assert pipe._ov_code == "no_model"


# ------------------------------------------------------------------ the PC detector
def test_the_pc_detector_has_nothing_to_report_but_ok():
    """Its constructor loads torch and the weights and raises when it cannot, so a running one is ok."""
    from sayguard.detectors.ultralytics_backend import UltralyticsDetector

    s = object.__new__(UltralyticsDetector).status()          # no weights are loaded here
    assert s == {"ok": True, "code": "ok", "error": None, "retry_in_s": None}


def test_the_pc_detector_that_was_closed_is_disabled_like_the_chip_one():
    """close() is how B4's rebuild() switches a detector off on purpose: no error text, so no red on the dashboard."""
    from sayguard.detectors.ultralytics_backend import UltralyticsDetector

    d = object.__new__(UltralyticsDetector)
    d.close()
    s = d.status()
    assert s == {"ok": False, "code": "disabled", "error": None, "retry_in_s": None}


# ------------------------------------------------------------------ "error" names no folder of this machine
@pytest.mark.parametrize("text, want", [
    ("HEF not found: C:\\Users\\Jane Doe\\m\\x.hef", "HEF not found: x.hef"),
    ("not found: C:/Users/Jane Doe/m/x.hef", "not found: x.hef"),
    ("/home/jane/models/a b/x.pt not found", "x.pt not found"),
    ("cannot open 'C:\\a b\\c.bin' for reading", "cannot open 'c.bin' for reading"),
    ("[Errno 2] No such file or directory: 'C:\\Users\\Jane Doe\\w\\probe.pt'",
     "[Errno 2] No such file or directory: 'probe.pt'"),
    ("failed (D:\\work\\models\\y.onnx)", "failed (y.onnx)"),
    ("a\nC:\\x y\\z.txt\nb", "a\nz.txt\nb"),
    ("\\\\server\\share\\dir\\f.hef missing", "f.hef missing"),
    ("ModuleNotFoundError: No module named 'hailo_platform'", "ModuleNotFoundError: No module named 'hailo_platform'"),
    ("http://host:11434/api/tags", "http://host:11434/api/tags"),             # a URL is not a file path
    ("1/2 of it, and/or 50 s / 60 s", "1/2 of it, and/or 50 s / 60 s"),
    ("x.hef", "x.hef"),
    ("", ""),
])
def test_scrub_paths(text, want):
    assert codes.scrub_paths(text) == want


def test_verifier_error_shows_the_file_not_the_folder():
    v = verify.Verifier(Backend(FileNotFoundError("probe not found: C:\\Users\\Jane Doe\\w\\probe.npz")), SimpleNamespace())
    v._ensure_model()
    s = v.status()
    assert s["code"] == "no_model" and s["error"].endswith("probe.npz") and "Jane Doe" not in s["error"]


def test_asr_error_shows_the_file_not_the_folder(monkeypatch):
    def missing(dev):
        raise asr.ModelNotFound("ASR model folder not found: C:\\Users\\Jane Doe\\models\\whisper")

    stt = speech(monkeypatch, load=missing)
    with pytest.raises(ResourceError):
        stt._ensure_loaded()
    s = stt.status()
    assert s["code"] == "no_model" and s["error"] == "ASR model folder not found: whisper"


@pytest.mark.parametrize("status_of", [Pipeline._ov_status, SitePipeline._ov_status])
def test_open_vocab_error_shows_the_file_not_the_folder(status_of):
    pipe = ov_pipe(error="FileNotFoundError: C:\\Users\\Jane Doe\\w\\yolo.pt", code=codes.NO_MODEL)
    s = status_of(pipe, time.time())
    assert s["code"] == "no_model" and s["error"] == "FileNotFoundError: yolo.pt"


# ------------------------------------------------------------------ a real pipeline, end to end
def test_a_real_pipeline_on_a_pc_without_hailort_reports_no_runtime(monkeypatch, tmp_path):
    """The second acceptance check of the status codes, without a script: the detector the pipeline built
    says why it cannot run, in the dict the dashboard reads (/api/state's detector_state)."""
    import json
    import sys

    from sayguard.config import DEFAULT_CONFIG, load_config
    from sayguard.pipeline import make_pipeline

    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path))
    monkeypatch.setitem(sys.modules, "hailo_platform", None)          # what a PC without the HailoRT wheel looks like
    cfg = load_config(DEFAULT_CONFIG)
    cfg["detector"].update(backend="hailo", hef="@work/models/none.hef")
    cfg["cameras"] = []
    p = make_pipeline(cfg)
    try:
        s = p.status()
    finally:
        p.stop()
    d = s["detector_state"]
    assert (d["ok"], d["code"], d["retry_in_s"]) == (False, "no_runtime", None) and "hailo_platform" in d["error"]
    assert s["verifier"]["code"] == "idle" and s["open_vocab"]["code"] in ("idle", "disabled")
    assert str(tmp_path) not in json.dumps(s)


# ------------------------------------------------------------------ second round of review
@pytest.mark.parametrize("text, want", [
    ("Can't load tokenizer for 'C:\\Users\\Jane Doe (work)\\models\\whisper'", "Can't load tokenizer for 'whisper'"),
    ("HEF not found: C:\\Users\\O'Brien\\models\\x.hef", "HEF not found: x.hef"),
    ("cannot load C:\\Program Files (x86)\\HailoRT\\bin\\hailort.dll: not found", "cannot load hailort.dll: not found"),
    ("HEF C:\\Users\\Jane\\m\\x.hef: read/write error", "HEF x.hef: read/write error"),
    ("file:///home/jane/models/x.hef", "x.hef"),
    ("//server/share/dir/f.hef missing", "f.hef missing"),
    ("~/models/x.hef", "x.hef"),
    ("see \"C:\\Users\\Jane Doe\\a.txt\" and go on", "see \"a.txt\" and go on"),
    ("models\\x.hef is relative and names no folder here", "models\\x.hef is relative and names no folder here"),
    ("an answer like a // b is not a path", "an answer like a // b is not a path"),
    ("cannot open 'C:\\a b\\c.bin' (read/write)", "cannot open 'c.bin' (read/write)"),     # the closing quote ends the path
])
def test_scrub_paths_second_round(text, want):
    assert codes.scrub_paths(text) == want


def test_the_reason_beside_the_error_names_no_folder_either():
    """The dashboard shows "reason" as the second line under the component, so it is read over the LAN too."""
    v = verify.Verifier(Backend(FileNotFoundError("probe not found: C:\\Users\\Jane Doe\\w\\probe.npz")), SimpleNamespace())
    v._ensure_model()
    assert "Jane Doe" not in v.status()["reason"] and "probe.npz" in v.status()["reason"]


def test_asr_reason_names_no_folder_and_is_read_as_one_state(monkeypatch):
    def missing(dev):
        raise asr.ModelNotFound("ASR model folder not found: C:\\Users\\Jane Doe\\models\\whisper")

    stt = speech(monkeypatch, load=missing)
    with pytest.raises(ResourceError):
        stt._ensure_loaded()
    s = stt.status()
    assert s["reason"] == "ASR model folder not found: whisper"
    assert (s["state"], s["code"]) == ("error", "no_model")


def test_a_language_model_address_httpx_cannot_parse_is_just_unreachable():
    s = LLMClient("http://[::1", "qwen").status()          # httpx.InvalidURL used to reach /api/state
    assert (s["ok"], s["code"], s["online"]) == (False, "unreachable", False)


# ------------------------------------------------------------------ third round of review
@pytest.mark.parametrize("text, want", [
    ("cannot open 'C:\\Users\\王小明'", "cannot open '~'"),                  # it stops at the user's folder: the name would be left
    ("cannot open 'C:\\Users\\Jane Doe'.", "cannot open '~'."),
    ("no such directory: /home/jane", "no such directory: ~"),
    ("no such directory: /Users/Jane Doe", "no such directory: ~"),
    ("no such directory: C:\\Users\\Jane Doe\\models", "no such directory: models"),     # one level down: that folder's name
    ("找不到C:\\Users\\Jane\\m\\x.hef", "找不到x.hef"),                         # a drive letter right after CJK text
    ("error 4C:\\Users\\Jane\\m\\x.hef", "error 4x.hef"),                      # ... or after a digit
    ("找不到/home/jane/m/x.hef", "找不到x.hef"),                                # the same for a "/" path
    ("找不到file:///home/jane/x.hef", "找不到x.hef"),
    ("error 1/2 and a/b", "error 1/2 and a/b"),                                # a digit before "/" is not a path start
    ("HEF \\\\?\\C:\\Users\\Jane Doe\\m\\x.hef missing", "HEF x.hef missing"),
    ("HEF \\\\.\\C:\\Users\\Jane\\x.hef missing", "HEF x.hef missing"),
    ("HEF \\\\?\\UNC\\server\\share\\dir\\f.hef missing", "HEF f.hef missing"),
    ("HEF //?/C:/Users/Jane/x.hef missing", "HEF x.hef missing"),
    ("http://host:11434/home/alice", "http://host:11434/home/alice"),         # a URL is still not a file path
    ("see ab:/x and 1/2", "see ab:/x and 1/2"),
])
def test_scrub_paths_third_round(text, want):
    assert codes.scrub_paths(text) == want


def test_a_path_that_stops_at_this_accounts_home_becomes_a_tilde(monkeypatch):
    """Not every home is under Users or home, so this account's own is compared as well."""
    home = "D:\\profiles\\jane" if os.name == "nt" else "/srv/profiles/jane"
    monkeypatch.setenv("USERPROFILE", home)
    monkeypatch.setenv("HOME", home)
    assert codes.scrub_paths(f"cannot open '{home}'") == "cannot open '~'"
    assert codes.scrub_paths(f"cannot open '{home.replace(chr(92), '/')}'") == "cannot open '~'"
    assert codes.scrub_paths(f"cannot open '{home}{os.sep}x.hef'") == "cannot open 'x.hef'"
    assert codes.scrub_paths(f"cannot open '{home}2'") == "cannot open 'jane2'"       # another folder, not the home
    assert codes.scrub_paths(f"cannot find {home} anywhere") == "cannot find ~"       # words after it go too: lossy


def test_a_missing_probe_file_keeps_its_name_in_error_and_reason(tmp_path):
    """The real backend's message, not a stand-in: its own wording once put a "/" after the path, and the
    scrubbing then cut the file name off along with the folders."""
    probe = tmp_path / "Jane Doe" / "models" / "helmet_probe.npz"
    v = verify.Verifier(verify.ClipProbeBackend("clip.pt", str(probe)), SimpleNamespace())
    assert v._ensure_model() is False
    s = v.status()
    assert s["code"] == "no_model"
    for shown in (s["error"], s["reason"]):
        assert "helmet_probe.npz" in shown
        assert "Jane Doe" not in shown and str(tmp_path.parent) not in shown


def straddling(path: str, inside: str, prefix: str, limit: int) -> str:
    """Filler words and then `path`, placed so that a cut after `limit` characters of `prefix` + the text lands
    right after `inside`, a part of the path that must never show."""
    pad = limit - len(prefix) - (path.index(inside) + len(inside))
    text = ("word " * limit)[:pad - 1] + " " + path
    assert (prefix + text)[:limit].endswith(inside)
    return text


@pytest.mark.parametrize("error_type, prefix", [(RuntimeError, "RuntimeError: "), (ResourceError, "")])
def test_the_verifier_error_is_scrubbed_before_it_is_cut_to_200(error_type, prefix, caplog):
    text = straddling("C:\\Users\\Jane Doe\\models\\probe.npz", "Jane D", prefix, 200)
    v = verify.Verifier(Backend(error_type(text)), SimpleNamespace())
    with caplog.at_level(logging.WARNING):
        v._ensure_model()
    s = v.status()
    for shown in (s["error"], s["reason"]):
        assert "Jane" not in shown and shown.endswith("probe.npz")
    assert "Jane Doe" in caplog.text                                  # the log keeps the whole text


def test_the_open_vocab_load_error_is_scrubbed_before_it_is_cut_to_300(caplog):
    text = straddling("C:\\Users\\Jane Doe\\models\\yolo.pt", "Jane D", "FileNotFoundError: ", 300)
    pipe = ov_pipe()

    def fail():
        raise FileNotFoundError(text)

    pipe._build_ov = fail
    with caplog.at_level(logging.WARNING):
        Pipeline._ov_prepare(pipe, {"forklift"})
    s = Pipeline._ov_status(pipe, time.time())
    assert "Jane" not in s["error"] and s["error"].endswith("yolo.pt")
    assert "Jane Doe" in caplog.text


@pytest.mark.parametrize("run, status_of", [(Pipeline._run_open_vocab, Pipeline._ov_status),
                                            (SitePipeline._run_open_vocab, SitePipeline._ov_status)])
def test_the_open_vocab_inference_error_is_scrubbed_before_it_is_cut_to_300(run, status_of, caplog):
    text = straddling("C:\\Users\\Jane Doe\\models\\yolo.pt", "Jane D", "FileNotFoundError: ", 300)

    class Broken:
        def infer(self, frames):
            raise FileNotFoundError(text)

    pipe = ov_pipe()
    pipe.engine.objects_for_camera = lambda cam_id: {"forklift"}
    pipe._ov_for = lambda wanted: Broken()
    pipe.states = {}
    st = SimpleNamespace(info=SimpleNamespace(id="cam1"), ov_last=None)
    with caplog.at_level(logging.WARNING):
        run(pipe, [(st, SimpleNamespace(frame=None))])
    s = status_of(pipe, time.time())
    assert "Jane" not in s["error"] and s["error"].endswith("yolo.pt")
    assert "Jane Doe" in caplog.text                                  # the traceback in the log is whole
