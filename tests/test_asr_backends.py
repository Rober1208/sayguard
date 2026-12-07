"""The speech backends (asr.backend: transformers, hailo, cpu) and make_asr, without a chip, PyTorch, transformers,
faster-whisper or ffmpeg: hailo_platform and faster_whisper are fakes, and decode_audio is replaced by a fixed
array. What runs on the real chip is checked by hand (A9's acceptance 2), not here."""
from __future__ import annotations

import subprocess
import sys
import textwrap
import types
from pathlib import Path

import numpy as np
import pytest

from sayguard import asr, codes
from sayguard.chip_session import ChipUnavailable, _reset_session, get_session
from sayguard.resources import ResourceError

ROOT = Path(__file__).resolve().parents[1]
AUDIO = np.zeros(asr.SAMPLE_RATE, dtype=np.float32)
VOCAB = {"zh": "A區、安全帽。", "en": "Zone A, hard hat."}


@pytest.fixture(autouse=True)
def _forget_made():
    asr._reset_for_tests()
    yield
    asr._reset_for_tests()


@pytest.fixture
def no_decode(monkeypatch):
    """transcribe() without ffmpeg: every upload decodes to one second of silence."""
    monkeypatch.setattr(asr, "decode_audio", lambda data, filename="", timeout_s=0: AUDIO)


# ==================================================================== a model folder that is there but incomplete
# The real text of transformers' utils/hub.py (cached_files) for a local folder without the file; checked against
# its source on 2026-11-18. The path comes twice, the second time inside a quoted URL.
def transformers_missing(folder: str, name: str) -> str:
    return (f"OSError: {folder} does not appear to have a file named {name}. Checkout "
            f"'https://huggingface.co/{folder}/tree/main' for available files.")


def test_scrub_paths_keeps_the_folder_and_the_file_of_transformers_message():
    """Before the fix only "OSError: main' for available files." was left: the first path ran on to the last "/"
    of the URL, so the folder and the missing file were gone."""
    text = codes.scrub_paths(transformers_missing(r"C:\Users\Jane Doe\SayGuard\models\hf\whisper-small",
                                                  "preprocessor_config.json"))
    assert "Jane" not in text and "Users" not in text
    assert text.startswith("OSError: whisper-small does not appear to have a file named preprocessor_config.json")
    assert text.endswith("for available files.")


@pytest.mark.parametrize("text, want", [
    (r"it is in C:\a\b.txt and 'C:\c\d.txt'", "it is in b.txt and 'd.txt'"),     # a quote that opens after a space
    (r"O'Brien said C:\a\b.txt", "O'Brien said b.txt"),                          # the one inside a word does not
    (r"Can't load tokenizer for 'C:\Users\Jane Doe (work)\m\whisper'", "Can't load tokenizer for 'whisper'"),
])
def test_scrub_paths_a_quote_after_a_space_ends_a_path(text, want):
    assert codes.scrub_paths(text) == want


def transformers_speech(monkeypatch, folder) -> asr.SpeechToText:
    s = asr.SpeechToText(str(folder))
    monkeypatch.setattr(s, "_pick_device", lambda: ("cpu", ""))     # no torch here: the files are checked first
    return s


def test_an_empty_model_folder_is_no_model_and_names_the_missing_files(monkeypatch, tmp_path):
    folder = tmp_path / "Jane Doe" / "whisper-small"
    folder.mkdir(parents=True)
    s = transformers_speech(monkeypatch, folder)
    with pytest.raises(asr.ModelNotFound):
        s._ensure_loaded()
    st = s.status()
    assert (st["code"], st["ok"], st["state"]) == ("no_model", False, "error")
    assert "config.json" in st["error"] and "preprocessor_config.json" in st["error"]
    assert "model.safetensors or" in st["error"] and "whisper-small" in st["error"]
    assert "Jane" not in st["error"] and str(tmp_path) not in st["error"]


def test_a_half_copied_model_folder_names_only_what_is_missing(monkeypatch, tmp_path):
    for name in ("config.json", "preprocessor_config.json", "tokenizer.json"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    s = transformers_speech(monkeypatch, tmp_path)
    with pytest.raises(asr.ModelNotFound, match="is missing model.safetensors or "):
        s._ensure_loaded()
    st = s.status()
    assert st["code"] == "no_model" and "config.json" not in st["error"].split("missing", 1)[1]


def test_no_model_folder_at_all_is_still_no_model(monkeypatch, tmp_path):
    s = transformers_speech(monkeypatch, tmp_path / "none")
    with pytest.raises(asr.ModelNotFound, match="folder not found"):
        s._ensure_loaded()
    assert s.status()["code"] == "no_model"


# ==================================================================== make_asr picks the backend
def cfg(**a) -> dict:
    return {"asr": a}


@pytest.mark.parametrize("settings, kind", [
    ({}, asr.SpeechToText),
    ({"backend": "transformers", "model": "models/w"}, asr.SpeechToText),
    ({"backend": "hailo"}, asr.HailoSpeechToText),
    ({"backend": "HAILO", "hef": "@work/models/genai/w.hef"}, asr.HailoSpeechToText),
    ({"backend": "cpu"}, asr.CpuSpeechToText),
])
def test_make_asr_builds_the_configured_backend(settings, kind):
    s = asr.make_asr(cfg(**settings))
    assert type(s) is kind
    assert s.status()["backend"] == kind.backend and s.status()["code"] == "idle"


def test_make_asr_paths_go_through_resolve(monkeypatch, tmp_path):
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path))
    h = asr.make_asr(cfg(backend="hailo"))
    assert Path(h.hef) == tmp_path / "models" / "genai" / "Whisper-Small.hef"
    c = asr.make_asr(cfg(backend="cpu", cpu_model="@work/m/fw"))
    assert Path(c.model_dir) == tmp_path / "m" / "fw"


def test_an_unknown_backend_is_an_error_that_refuses_every_request():
    s = asr.make_asr(cfg(backend="whisper.cpp"))
    st = s.status()
    assert (st["code"], st["ok"]) == ("error", False) and "whisper.cpp" in st["error"]
    with pytest.raises(ResourceError, match="unknown asr.backend"):
        s._ensure_loaded()


def test_make_asr_gives_the_same_object_for_the_same_settings():
    """A pipeline rebuild (a camera change) must not reload the model: the words are not part of the settings, and
    a new default language is taken over in place."""
    a = asr.make_asr({"asr": {"backend": "hailo", "language": "zh"}, "cameras": [{"name": "Dock"}]})
    b = asr.make_asr({"asr": {"backend": "hailo", "language": "en"}, "cameras": [{"name": "Gate"}]})
    assert a is b and b.language == "en"


def test_make_asr_closes_the_object_it_replaces():
    a = asr.make_asr(cfg(backend="hailo"))
    b = asr.make_asr(cfg(backend="cpu"))
    assert a is not b and a._closed and not b._closed
    assert a.status()["code"] == "disabled"


def test_the_object_left_at_exit_is_closed_once():
    a = asr.make_asr(cfg(backend="cpu"))
    asr._close_at_exit()
    assert a._closed
    asr._close_at_exit()                                  # nothing left: no second close, no error


# ==================================================================== hailo: Speech2Text on the ChipSession
@pytest.fixture
def chip(monkeypatch, tmp_path):
    """A fake hailo_platform with a fake GenAI Speech2Text; `chip.said` is what the model returns next."""
    calls: list = []

    class FakeVDevice:
        def __init__(self, params):
            calls.append("open")

        def release(self):
            calls.append("vdevice_release")

        @staticmethod
        def create_params():
            return types.SimpleNamespace(scheduling_algorithm=None)

    class Task:
        TRANSCRIBE = "transcribe"
        TRANSLATE = "translate"

    class FakeSpeech2Text:
        def __init__(self, vdevice, hef):
            calls.append(("build", Path(hef).name))
            self.released = False

        def generate_all_text(self, audio_data, task=Task.TRANSCRIBE, language=None, repetition_penalty=1.0,
                              timeout_ms=600000):
            calls.append(("generate", task, language, timeout_ms, audio_data.dtype.name, audio_data.shape))
            said = chip.said.pop(0) if chip.said else ""
            if isinstance(said, BaseException):
                raise said
            return said

        def release(self):
            calls.append("model_release")

    genai = types.SimpleNamespace(Speech2Text=FakeSpeech2Text, Speech2TextTask=Task)
    mod = types.ModuleType("hailo_platform")
    mod.VDevice = FakeVDevice
    mod.HailoSchedulingAlgorithm = types.SimpleNamespace(ROUND_ROBIN=1)
    mod.genai = genai
    monkeypatch.setitem(sys.modules, "hailo_platform", mod)
    monkeypatch.setitem(sys.modules, "hailo_platform.genai", genai)
    monkeypatch.setattr(asr, "hailo_genai_installed", lambda: True)
    monkeypatch.setenv("SAYGUARD_CHIP_LOCK", str(tmp_path / "chip.lock"))
    monkeypatch.delenv("SAYGUARD_CHIP_HELD", raising=False)
    from sayguard import chip_session
    monkeypatch.setattr(chip_session, "REOPEN_EVERY_S", 0.0)
    hef = tmp_path / "Whisper-Small.hef"
    hef.write_bytes(b"hef")
    chip = types.SimpleNamespace(calls=calls, said=[], hef=hef)
    _reset_session()
    yield chip
    asr._reset_for_tests()
    _reset_session()


def hailo(chip, **kw) -> asr.HailoSpeechToText:
    return asr.HailoSpeechToText(str(chip.hef), **kw)


def test_hailo_transcribes_on_the_chip_and_writes_traditional(chip, no_decode):
    chip.said = ["A区没戴安全帽超过5秒就警告"]
    s = hailo(chip, timeout_s=12)
    out = s.transcribe(b"x", "rec.webm", "zh-TW", vocabulary=VOCAB)
    assert out["text"] == "A區沒戴安全帽超過5秒就警告" and out["language"] == "zh" and out["device"] == "hailo"
    assert ("build", "Whisper-Small.hef") in chip.calls
    gen = [c for c in chip.calls if c[0] == "generate"]
    assert gen == [("generate", "transcribe", "zh", 12000, "float32", (asr.SAMPLE_RATE,))]
    st = s.status()
    assert (st["state"], st["code"], st["ok"], st["device"], st["calls"]) == ("ready", "ok", True, "hailo", 1)
    assert get_session().status()["users"] == ["asr"]
    s.close()
    assert "model_release" in chip.calls and get_session().status()["users"] == []


def test_hailo_auto_keeps_mandarin_or_english_as_whisper_heard_it(chip, no_decode):
    chip.said = ["Alert me if anyone enters aisle seven.", "B区超过3个人就提醒我"]
    s = hailo(chip)
    assert s.transcribe(b"x", language="auto")["language"] == "en"
    out = s.transcribe(b"x", language="auto")
    assert (out["language"], out["text"]) == ("zh", "B區超過3個人就提醒我")
    assert [c[2] for c in chip.calls if c[0] == "generate"] == [None, None]
    s.close()


def test_hailo_auto_transcribes_again_as_mandarin_when_whisper_picked_another_language(chip, no_decode):
    chip.said = ["ビーくに さんにん いじょう", "B區超過3個人就提醒我"]
    s = hailo(chip)
    out = s.transcribe(b"x", language="auto")
    assert (out["language"], out["text"]) == ("zh", "B區超過3個人就提醒我")
    assert [c[2] for c in chip.calls if c[0] == "generate"] == [None, "zh"]
    s.close()


def test_hailo_a_missing_hef_is_no_model_and_names_only_the_file(chip, no_decode, tmp_path):
    s = asr.HailoSpeechToText(str(tmp_path / "Jane Doe" / "Whisper-Small.hef"))
    with pytest.raises(asr.ModelNotFound):
        s.transcribe(b"x")
    st = s.status()
    assert (st["code"], st["ok"]) == ("no_model", False)
    assert st["error"] == "speech model HEF not found: Whisper-Small.hef"
    assert not [c for c in chip.calls if c == "open"]                # the chip is not opened for a missing file


def test_hailo_without_the_genai_package_is_no_runtime(chip, no_decode, monkeypatch):
    monkeypatch.setattr(asr, "hailo_genai_installed", lambda: False)
    s = hailo(chip)
    with pytest.raises(ResourceError, match="failed to load"):
        s.transcribe(b"x")
    st = s.status()
    assert st["code"] == "no_runtime" and "hailo_platform.genai" in st["error"]


class HailoRTException(Exception):
    """Named as pyhailort's, which is how genai.is_chip_failure tells the chip's errors from the rest."""


def test_hailo_an_error_that_is_not_hailort_s_does_not_reset_the_chip(chip, no_decode):
    """A Python error in a speech call is the request's: the request fails (503), but the chip (the detector shares
    it) is not dropped and reopened."""
    chip.said = [ValueError("bad audio"), "好"]
    s = hailo(chip)
    with pytest.raises(ResourceError, match="speech on the UGen300 failed"):
        s.transcribe(b"x", language="zh")
    assert "model_release" not in chip.calls and "vdevice_release" not in chip.calls
    assert s.transcribe(b"x", language="zh")["text"] == "好"
    assert chip.calls.count("open") == 1
    s.close()


def test_hailo_a_chip_failure_is_a_503_and_reopens_the_chip(chip, no_decode):
    """The failure goes to the session (Handle.run), the request gets a ResourceError (503), and the next request
    opens the chip again and works."""
    chip.said = [HailoRTException("libhailort failed with error: 74 (HAILO_OUT_OF_PHYSICAL_DEVICES)"), "好"]
    s = hailo(chip)
    with pytest.raises(ResourceError, match="speech on the UGen300 failed"):
        s.transcribe(b"x", language="zh")
    assert s.status()["code"] == "unplugged" and not s.status()["ok"]
    assert "model_release" in chip.calls and "vdevice_release" in chip.calls
    assert s.transcribe(b"x", language="zh")["text"] == "好"
    assert chip.calls.count("open") == 2 and s.status()["code"] == "ok"
    s.close()


def test_hailo_a_chip_that_cannot_be_had_raises_chip_unavailable(chip, no_decode, monkeypatch):
    """Another process holds the chip: the session's own answer (busy, with retry_in_s) passes through as it is,
    for /api/asr to turn into a 503 with Retry-After."""
    from sayguard import chip_session

    class Taken:
        def acquire(self):
            return False

        def release(self):
            pass

    monkeypatch.setattr(chip_session, "ChipLock", Taken)
    monkeypatch.setattr(chip_session, "_get_holder", lambda: {"since": 1_700_000_000.0})
    s = hailo(chip)
    with pytest.raises(ChipUnavailable) as e:
        s.transcribe(b"x", language="zh")
    assert e.value.code == "busy"
    st = s.status()
    assert (st["code"], st["ok"], st["state"]) == ("busy", False, "error") and st["holder"] == {"since": 1_700_000_000.0}
    s.close()


def test_hailo_a_closed_object_refuses_and_lets_the_chip_go(chip, no_decode):
    chip.said = ["好"]
    s = hailo(chip)
    s.transcribe(b"x", language="zh")
    s.close()
    with pytest.raises(ResourceError, match="closed"):
        s.transcribe(b"x", language="zh")
    assert get_session().status()["users"] == [] and "vdevice_release" in chip.calls


def test_hailo_takes_no_prompt_so_the_words_never_reach_the_chip(chip, no_decode):
    """HailoRT 5.3's Speech2Text has no prompt parameter: the words are accepted and not used (documented)."""
    chip.said = ["好"]
    s = hailo(chip)
    s.transcribe(b"x", language="zh", vocabulary=VOCAB)
    gen = [c for c in chip.calls if c[0] == "generate"][0]
    assert all("A區" not in str(x) for x in gen)
    s.close()


# ==================================================================== cpu: faster-whisper
@pytest.fixture
def fw(monkeypatch, tmp_path):
    """A fake faster_whisper and a complete CTranslate2 model folder."""
    seen: dict = {"made": [], "transcribe": [], "detect": 0}

    class Seg:
        def __init__(self, text):
            self.text = text

    class WhisperModel:
        def __init__(self, model_dir, device="auto", compute_type="default", cpu_threads=0, local_files_only=False):
            seen["made"].append((Path(model_dir).name, device, compute_type, cpu_threads, local_files_only))

        def detect_language(self, audio):
            seen["detect"] += 1
            return "ja", 0.5, fw.scores

        def transcribe(self, audio, language=None, task="transcribe", initial_prompt=None, **kw):
            seen["transcribe"].append({"language": language, "task": task, "initial_prompt": initial_prompt, **kw})
            return iter([Seg(t) for t in fw.said]), types.SimpleNamespace(language=language)

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=WhisperModel))
    folder = tmp_path / "faster-whisper-small"
    folder.mkdir()
    for name in ("model.bin", "config.json", "tokenizer.json", "vocabulary.json"):
        (folder / name).write_bytes(b"x")
    fw = types.SimpleNamespace(seen=seen, folder=folder, said=[" A区没戴", "安全帽"],
                               scores=[("ja", 0.5), ("en", 0.2), ("zh", 0.3)])
    return fw


def test_cpu_transcribes_with_the_words_as_prompt(fw, no_decode):
    s = asr.CpuSpeechToText(str(fw.folder), threads=4)
    out = s.transcribe(b"x", "rec.webm", "zh", vocabulary=VOCAB)
    assert out == {"text": "A區沒戴安全帽", "language": "zh", "ms": out["ms"], "device": "cpu"}
    assert fw.seen["made"] == [("faster-whisper-small", "cpu", "int8", 4, True)]
    t = fw.seen["transcribe"][0]
    assert (t["language"], t["task"], t["initial_prompt"]) == ("zh", "transcribe", VOCAB["zh"])
    assert s.status()["device"] == "cpu" and s.status()["code"] == "ok"


def test_cpu_auto_chooses_between_mandarin_and_english_only(fw, no_decode):
    """faster-whisper's own pick here is Japanese; auto compares the zh and en scores only."""
    s = asr.CpuSpeechToText(str(fw.folder))
    out = s.transcribe(b"x", language="auto", vocabulary=VOCAB)
    assert out["language"] == "zh" and fw.seen["transcribe"][0]["initial_prompt"] == VOCAB["zh"]
    fw.scores = [("en", 0.6), ("zh", 0.1)]
    fw.said = ["Zone A, hard hat."]
    out = s.transcribe(b"x", language="auto", vocabulary=VOCAB)
    assert out["language"] == "en" and fw.seen["transcribe"][1]["language"] == "en"


def test_cpu_the_words_of_this_request_replace_the_ones_it_was_made_with(fw, no_decode):
    s = asr.CpuSpeechToText(str(fw.folder), vocabulary={"zh": "舊的。"})
    s.transcribe(b"x", language="zh")
    s.transcribe(b"x", language="zh", vocabulary={"zh": "新的。"})
    assert [t["initial_prompt"] for t in fw.seen["transcribe"]] == ["舊的。", "新的。"]


def test_cpu_an_empty_model_folder_is_no_model(fw, no_decode, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    s = asr.CpuSpeechToText(str(empty))
    with pytest.raises(asr.ModelNotFound):
        s.transcribe(b"x")
    st = s.status()
    assert st["code"] == "no_model" and "model.bin" in st["error"] and "vocabulary.json or vocabulary.txt" in st["error"]
    assert not fw.seen["made"]


def test_cpu_without_faster_whisper_is_no_runtime(fw, no_decode, monkeypatch):
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    s = asr.CpuSpeechToText(str(fw.folder))
    with pytest.raises(ResourceError, match="failed to load"):
        s.transcribe(b"x")
    assert s.status()["code"] == "no_runtime"


# ==================================================================== no PyTorch on the hailo and cpu paths
NO_TORCH = textwrap.dedent(r"""
    import sys, types, importlib.abc
    from pathlib import Path

    class Refuse(importlib.abc.MetaPathFinder):
        def find_spec(self, name, path=None, target=None):
            if name.split(".")[0] in ("torch", "transformers"):
                raise ImportError(f"{name} must not be imported on this path")
            return None

    sys.meta_path.insert(0, Refuse())
    import numpy as np
    tmp = Path(sys.argv[1])

    class VDevice:
        def __init__(self, params): pass
        def release(self): pass
        @staticmethod
        def create_params(): return types.SimpleNamespace(scheduling_algorithm=None)

    class S2T:
        def __init__(self, vdevice, hef): pass
        def generate_all_text(self, audio_data, task=None, language=None, timeout_ms=0): return "A区"
        def release(self): pass

    genai = types.SimpleNamespace(Speech2Text=S2T, Speech2TextTask=types.SimpleNamespace(TRANSCRIBE=0))
    hp = types.ModuleType("hailo_platform")
    hp.VDevice, hp.HailoSchedulingAlgorithm, hp.genai = VDevice, types.SimpleNamespace(ROUND_ROBIN=1), genai
    sys.modules["hailo_platform"], sys.modules["hailo_platform.genai"] = hp, genai

    class Seg:
        text = "A区"
    class WhisperModel:
        def __init__(self, *a, **k): pass
        def detect_language(self, audio): return "zh", 1.0, [("zh", 1.0)]
        def transcribe(self, audio, **k): return iter([Seg()]), None
    sys.modules["faster_whisper"] = types.SimpleNamespace(WhisperModel=WhisperModel)

    from sayguard import asr
    asr.decode_audio = lambda data, filename="", timeout_s=0: np.zeros(16000, dtype=np.float32)
    asr.hailo_genai_installed = lambda: True
    (tmp / "w.hef").write_bytes(b"x")
    (tmp / "fw").mkdir()
    for n in ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt"):
        (tmp / "fw" / n).write_bytes(b"x")
    texts = []
    for cfg in ({"backend": "hailo", "hef": str(tmp / "w.hef")}, {"backend": "cpu", "cpu_model": str(tmp / "fw")}):
        s = asr.make_asr({"asr": cfg})
        texts.append(s.transcribe(b"x", "a.webm", "auto", vocabulary={"zh": "A區。"})["text"])
    asr._close_at_exit()
    print(texts, sorted(m for m in sys.modules if m.split(".")[0] in ("torch", "transformers")))
""")


def test_the_hailo_and_cpu_paths_import_neither_torch_nor_transformers(tmp_path):
    """In a fresh interpreter in which importing torch or transformers fails: both backends transcribe, and
    neither module was loaded."""
    env = {**__import__("os").environ, "SAYGUARD_CHIP_LOCK": str(tmp_path / "chip.lock"), "PYTHONPATH": str(ROOT),
           "PYTHONIOENCODING": "utf-8"}
    env.pop("SAYGUARD_CHIP_HELD", None)
    proc = subprocess.run([sys.executable, "-c", NO_TORCH, str(tmp_path)], capture_output=True, text=True,
                          encoding="utf-8", timeout=120, cwd=str(ROOT), env=env)
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert proc.stdout.strip().splitlines()[-1] == "['A區', 'A區'] []"
