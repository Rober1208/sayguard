"""asr.backend: hailo_sensevoice (sayguard/sensevoice.py) without a chip: hailo_platform is a fake InferModel, the model
is a 15-token toy whose CTC head is the identity, and decode_audio is replaced by silence of a chosen length. What
the real HEF does on the chip is checked by hand on the laptop, not here."""
from __future__ import annotations

import sys
import types
from pathlib import Path

import numpy as np
import pytest

from sayguard import asr, codes, sensevoice as sv
from sayguard.chip_session import _reset_session, get_session

TOKENS = ["<unk>", "<s>", "</s>", "▁hello", "▁world", "仓", "库", "ア", "<|zh|>", "<|en|>", "<|yue|>",
          "<|NEUTRAL|>", "<|Speech|>", "<|withitn|>", "3"]
V = len(TOKENS)
ZH, EN, YUE, NEUTRAL, SPEECH, ITN = 8, 9, 10, 11, 12, 13


@pytest.fixture(autouse=True)
def _forget_made():
    asr._reset_for_tests()
    yield
    asr._reset_for_tests()


@pytest.fixture
def model_dir(tmp_path):
    d = tmp_path / "sensevoice"
    d.mkdir()
    embed = np.repeat(np.arange(16, dtype=np.float32)[:, None], sv.FEAT, axis=1)    # row k holds k: shows the prompt
    np.savez(d / sv.HOST_NAME, embed=embed, ctc_w=np.eye(V, dtype=np.float32), ctc_b=np.zeros(V, np.float32),
             neg_mean=np.zeros(sv.FEAT, np.float32), inv_std=np.ones(sv.FEAT, np.float32))
    (d / sv.TOKENS_NAME).write_text("".join(f"{t} {i}\n" for i, t in enumerate(TOKENS)), encoding="utf-8")
    (d / sv.HEF_NAME).write_bytes(b"hef")
    return d


def rows(*ids: int, length: int = sv.ROWS) -> np.ndarray:
    """Encoder output whose argmax per row is the given token (blank after them)."""
    enc = np.full((length, V), -5.0, np.float32)
    enc[:, 0] = 0.0
    for r, i in enumerate(ids):
        enc[r, 0] = -5.0
        enc[r, i] = 1.0
    return enc


@pytest.fixture
def chip(monkeypatch, tmp_path):
    """A fake hailo_platform InferModel. chip.answer(lang_id) gives the encoder output for a window whose prompt asks
    for that language id (0 auto, 3 zh, 4 en); every run is recorded in chip.runs."""
    calls: list = []
    runs: list = []

    class FakeVDevice:
        def __init__(self, params):
            calls.append("open")

        def release(self):
            calls.append("vdevice_release")

        @staticmethod
        def create_params():
            return types.SimpleNamespace(scheduling_algorithm=None)

        def create_infer_model(self, hef):
            calls.append(("build", Path(hef).name))
            return FakeModel()

    class Port:
        def __init__(self, shape):
            self.shape = shape
            self.fmt = None

        def set_format_type(self, fmt):
            self.fmt = fmt

    class FakeModel:
        def __init__(self):
            self._in, self._out = Port((1, sv.ROWS, sv.FEAT)), Port((1, sv.ROWS, V))

        def set_batch_size(self, n):
            calls.append(("batch", n))

        def input(self):
            return self._in

        def output(self):
            return self._out

        def configure(self):
            calls.append(("configure", self._in.fmt, self._out.fmt))
            return FakeConfigured()

    class Buffer:
        def __init__(self):
            self.buf = None

        def set_buffer(self, b):
            self.buf = b

    class Bindings:
        def __init__(self):
            self._i, self._o = Buffer(), Buffer()

        def input(self):
            return self._i

        def output(self):
            return self._o

    class FakeConfigured:
        def create_bindings(self):
            return Bindings()

        def run_async(self, bindings, cb):
            x = bindings[0].input().buf
            lang_id = int(round(float(x[0, 0, 0])))
            runs.append(lang_id)
            bindings[0].output().buf[...] = chip.answer(lang_id)[None]
            cb(completion_info=types.SimpleNamespace(exception=None))     # by keyword, as HailoRT does
            return types.SimpleNamespace(wait=lambda timeout_ms: calls.append(("wait", timeout_ms)))

        def __exit__(self, *a):
            calls.append("model_release")

    mod = types.ModuleType("hailo_platform")
    mod.VDevice = FakeVDevice
    mod.HailoSchedulingAlgorithm = types.SimpleNamespace(ROUND_ROBIN=1)
    mod.FormatType = types.SimpleNamespace(FLOAT32="float32", UINT8="uint8")
    monkeypatch.setitem(sys.modules, "hailo_platform", mod)
    monkeypatch.setenv("SAYGUARD_CHIP_LOCK", str(tmp_path / "chip.lock"))
    monkeypatch.delenv("SAYGUARD_CHIP_HELD", raising=False)
    from sayguard import chip_session
    monkeypatch.setattr(chip_session, "REOPEN_EVERY_S", 0.0)
    chip = types.SimpleNamespace(calls=calls, runs=runs, answer=lambda lang_id: rows(ZH, NEUTRAL, SPEECH, ITN))
    _reset_session()
    yield chip
    asr._reset_for_tests()
    _reset_session()


def audio(monkeypatch, seconds: float):
    a = np.zeros(int(seconds * sv.SR), np.float32)
    monkeypatch.setattr(asr, "decode_audio", lambda data, filename="", timeout_s=0: a)


# ==================================================================== front end
def test_fbank_counts_frames_like_kaldi_and_floors_silence():
    f = sv.fbank(np.zeros(sv.SR, np.float32))
    assert f.shape == (98, sv.NUM_MEL)                      # 1 + (16000 - 400) // 160
    assert np.allclose(f, np.log(np.finfo(np.float32).eps))


def test_fbank_matches_kaldi_native_fbank():
    knf = pytest.importorskip("kaldi_native_fbank")
    rng = np.random.default_rng(0)
    x = (rng.standard_normal(sv.SR * 2) * 0.1).astype(np.float32)
    o = knf.FbankOptions()
    o.frame_opts.dither = 0
    o.frame_opts.snip_edges = True
    o.frame_opts.window_type = "hamming"
    o.frame_opts.samp_freq = sv.SR
    o.mel_opts.num_bins = sv.NUM_MEL
    fb = knf.OnlineFbank(o)
    fb.accept_waveform(sv.SR, (x * 32768).tolist())
    fb.input_finished()
    ref = np.stack([fb.get_frame(i) for i in range(fb.num_frames_ready)])
    got = sv.fbank(x)
    assert got.shape == ref.shape
    assert np.abs(got - ref).max() < 1e-3


def test_lfr_stacks_seven_frames_every_six_with_funasr_padding():
    feats = np.arange(10, dtype=np.float32)[:, None]        # 10 frames of one value: frame k holds k
    out = sv.lfr(feats)
    assert out.shape == (2, 7)                              # ceil(10 / 6)
    assert out[0].tolist() == [0, 0, 0, 0, 1, 2, 3]         # three copies of the first frame in front
    assert out[1].tolist() == [3, 4, 5, 6, 7, 8, 9]


def test_a_window_is_167_rows_and_counts_the_rows_of_real_audio(model_dir):
    t = sv.SenseVoiceText(str(model_dir / sv.HOST_NAME), str(model_dir / sv.TOKENS_NAME))
    x, valid = t.window(np.zeros(3 * sv.SR, np.float32))
    assert x.shape == (sv.LFR_ROWS, sv.FEAT) and valid == 50     # 298 fbank frames -> ceil(298 / 6)
    x, valid = t.window(np.zeros(12 * sv.SR, np.float32))
    assert valid == sv.LFR_ROWS


# ==================================================================== decoding
def test_decode_collapses_repeats_drops_blanks_and_tags_and_never_picks_another_script(model_dir):
    t = sv.SenseVoiceText(str(model_dir / sv.HOST_NAME), str(model_dir / sv.TOKENS_NAME))
    enc = rows(ZH, NEUTRAL, SPEECH, ITN, 5, 5, 0, 5, 6, 12, 14)
    enc[9, 7] = 9.0                                          # katakana scores highest in row 9 ...
    enc[9, 6] = 2.0                                          # ... and 库 second
    text, lang = t.decode(enc, valid=7)
    assert lang == "<|zh|>"
    assert text == "仓仓库3"                                 # 5 5 | blank | 5 | 6 6 (kana masked) | 3
    text, _ = t.decode(enc, valid=2)
    assert text == "仓"                                      # rows after the real audio are not read


def test_english_pieces_become_words(model_dir):
    t = sv.SenseVoiceText(str(model_dir / sv.HOST_NAME), str(model_dir / sv.TOKENS_NAME))
    assert t.decode(rows(EN, NEUTRAL, SPEECH, ITN, 3, 0, 4), valid=3) == ("hello world", "<|en|>")


def test_a_number_right_after_an_english_word_gets_its_space(model_dir):
    t = sv.SenseVoiceText(str(model_dir / sv.HOST_NAME), str(model_dir / sv.TOKENS_NAME))
    assert t.decode(rows(EN, NEUTRAL, SPEECH, ITN, 3, 14, 0, 4), valid=4)[0] == "hello 3 world"
    assert sv._NUMBER_AFTER_WORD.sub(" ", "after9 PM, W09-3, 倉庫3") == "after 9 PM, W09-3, 倉庫3"


def test_tokens_must_match_the_ctc_head(model_dir):
    (model_dir / sv.TOKENS_NAME).write_text("<unk> 0\n", encoding="utf-8")
    with pytest.raises(ValueError, match="CTC head"):
        sv.SenseVoiceText(str(model_dir / sv.HOST_NAME), str(model_dir / sv.TOKENS_NAME))


# ==================================================================== the backend on the (fake) chip
def test_transcribes_on_the_chip_with_the_language_prompt_and_writes_traditional(chip, model_dir, monkeypatch):
    audio(monkeypatch, 3)
    chip.answer = lambda lang_id: rows(ZH, NEUTRAL, SPEECH, ITN, 5, 0, 6, 14)
    s = asr.make_asr({"asr": {"backend": "hailo_sensevoice", "sensevoice_dir": str(model_dir), "timeout_s": 7}})
    assert type(s) is sv.HailoSenseVoice
    out = s.transcribe(b"x", "rec.webm", "zh-TW")
    assert out["text"] == "倉庫3" and out["language"] == "zh" and out["device"] == "hailo"
    assert chip.runs == [sv.LANG_IDS["zh"]]
    assert ("build", sv.HEF_NAME) in chip.calls and ("batch", 1) in chip.calls
    assert ("configure", "float32", "float32") in chip.calls and ("wait", 7000) in chip.calls
    st = s.status()
    assert (st["state"], st["code"], st["backend"], st["calls"]) == ("ready", "ok", "hailo_sensevoice", 1)
    assert get_session().status()["users"] == ["asr"]
    s.close()
    assert "model_release" in chip.calls and get_session().status()["users"] == []


def test_auto_keeps_english_as_heard(chip, model_dir, monkeypatch):
    audio(monkeypatch, 2)
    chip.answer = lambda lang_id: rows(EN, NEUTRAL, SPEECH, ITN, 3, 0, 4)
    s = sv.HailoSenseVoice(str(model_dir))
    out = s.transcribe(b"x", "rec.webm", "auto")
    assert (out["text"], out["language"]) == ("hello world", "en") and chip.runs == [0]


def test_auto_runs_again_as_mandarin_when_another_language_is_heard(chip, model_dir, monkeypatch):
    audio(monkeypatch, 2)
    chip.answer = lambda lang_id: rows(YUE if lang_id == 0 else ZH, NEUTRAL, SPEECH, ITN, 6 if lang_id == 0 else 5)
    s = sv.HailoSenseVoice(str(model_dir))
    out = s.transcribe(b"x", "rec.webm", "auto")
    assert (out["text"], out["language"]) == ("倉", "zh")
    assert chip.runs == [0, sv.LANG_IDS["zh"]]


def test_long_audio_runs_as_10_s_windows_and_joins_the_words(chip, model_dir, monkeypatch):
    audio(monkeypatch, 25)
    chip.answer = lambda lang_id: rows(EN, NEUTRAL, SPEECH, ITN, 3)
    s = sv.HailoSenseVoice(str(model_dir))
    out = s.transcribe(b"x", "rec.webm", "en")
    assert out["text"] == "hello hello hello" and chip.runs == [4, 4, 4]


def test_a_missing_file_is_no_model_before_and_after_the_first_request(chip, model_dir, monkeypatch):
    from sayguard import state
    (model_dir / sv.HOST_NAME).unlink()
    cfg = {"asr": {"backend": "hailo_sensevoice", "sensevoice_dir": str(model_dir)}}
    idle = state._idle_asr(cfg)
    assert (idle["code"], idle["ok"]) == (codes.NO_MODEL, False)
    audio(monkeypatch, 2)
    s = asr.make_asr(cfg)
    with pytest.raises(asr.ModelNotFound, match="host.npz"):
        s.transcribe(b"x", "rec.webm", "zh")
    assert s.status()["code"] == codes.NO_MODEL and chip.runs == []


def test_sensevoice_dir_goes_through_resolve(monkeypatch, tmp_path):
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path))
    s = asr.make_asr({"asr": {"backend": "hailo_sensevoice"}})
    assert Path(s.model_dir) == tmp_path / "models" / "sensevoice"
    assert Path(s.hef) == tmp_path / "models" / "sensevoice" / sv.HEF_NAME


# ==================================================================== the site's words put back by sound
PINYIN = {"倉": "cang", "庫": "ku", "褲": "ku", "工": "gong", "作": "zuo", "坊": "fang", "房": "fang|pang",
          "方": "fang", "安": "an", "全": "quan", "帽": "mao", "冒": "mao", "超": "chao", "過": "guo", "有": "you",
          "人": "ren", "進": "jin", "入": "ru", "大": "da", "門": "men"}
SITE = "倉庫、工作坊、安全帽、堆高機、秒、超過。"


def test_site_words_replace_a_word_that_sounds_the_same():
    s = sv.SiteWords(PINYIN)
    assert s.correct("工作房有人沒戴安全冒", SITE) == "工作坊有人沒戴安全帽"
    assert s.correct("倉褲超過3個人", SITE) == "倉庫超過3個人"


def test_site_words_leave_other_words_alone():
    s = sv.SiteWords(PINYIN)
    assert s.correct("大門有人進入", SITE) == "大門有人進入"         # nothing sounds like a site word
    assert s.correct("工房坊", SITE) == "工房坊"                      # two characters differ: not a mishearing
    assert s.correct("秒", SITE) == "秒"                               # one-character words are never used
    words = sv.SiteWords.words(SITE)
    assert set(words) == {"安全帽", "工作坊", "堆高機", "倉庫", "超過"}
    assert [len(w) for w in words] == [3, 3, 3, 2, 2] and words == sv.SiteWords.words(SITE)


def test_the_backend_corrects_with_the_words_of_the_request(chip, model_dir, monkeypatch):
    import json
    (model_dir / sv.PINYIN_NAME).write_text(json.dumps({"仓": "cang", "倉": "cang", "库": "ku", "庫": "ku", "裤": "ku",
                                                        "褲": "ku"}, ensure_ascii=False), encoding="utf-8")
    audio(monkeypatch, 2)
    toks = TOKENS[:]                                   # 库 -> 裤 in the toy vocabulary: the model "mishears" it
    toks[6] = "裤"
    (model_dir / sv.TOKENS_NAME).write_text("".join(f"{t} {i}\n" for i, t in enumerate(toks)), encoding="utf-8")
    chip.answer = lambda lang_id: rows(ZH, NEUTRAL, SPEECH, ITN, 5, 0, 6)
    s = sv.HailoSenseVoice(str(model_dir))
    assert s.transcribe(b"x", "rec.webm", "zh")["text"] == "倉褲"                       # no words: left as heard
    assert s.transcribe(b"x", "rec.webm", "zh", vocabulary={"zh": "倉庫。"})["text"] == "倉庫"


# ==================================================================== loading next to a running detector
def test_the_model_loads_only_while_no_other_job_is_on_the_chip(chip, model_dir, monkeypatch):
    """Loading the SenseVoice HEF while a detector batch ran hung the UGen300 (laptop 2, 12/5): the load waits for
    the job that is on the chip, and no new job starts until the load is done."""
    import threading
    import time
    audio(monkeypatch, 2)
    session = get_session()
    det = session.attach("detector", lambda vdevice: object(), lambda built: None)
    det._enter_run()                                   # a detector batch is on the chip
    s = sv.HailoSenseVoice(str(model_dir))
    out = {}
    th = threading.Thread(target=lambda: out.update(s.transcribe(b"x", "rec.webm", "zh")))
    th.start()
    time.sleep(0.4)
    assert ("build", sv.HEF_NAME) not in chip.calls   # still waiting for the detector's batch
    with session._lock:
        assert session._releasing == 1                 # and no new job may start meanwhile
    det._exit_run()                                    # the batch is done
    th.join(5)
    assert ("build", sv.HEF_NAME) in chip.calls and out.get("language") == "zh"
    with session._lock:
        assert session._releasing == 0
    det.close()


def test_the_load_waits_out_a_language_model_reply_longer_than_a_fault_would(chip, model_dir, monkeypatch):
    """A reply of the language model is one job of up to llm.timeout_s: the load waits for it (LOAD_WAIT_S), not only
    for the CLOSE_WAIT_S that a fault waits before it goes on anyway."""
    import threading
    import time
    from sayguard import chip_session
    monkeypatch.setattr(chip_session, "CLOSE_WAIT_S", 0.2)
    audio(monkeypatch, 2)
    session = get_session()
    llm = session.attach("llm", lambda vdevice: object(), lambda built: None)
    llm._enter_run()                                   # a reply is being written on the chip
    s = sv.HailoSenseVoice(str(model_dir))
    out = {}
    th = threading.Thread(target=lambda: out.update(s.transcribe(b"x", "rec.webm", "zh")))
    th.start()
    time.sleep(0.8)
    assert ("build", sv.HEF_NAME) not in chip.calls   # well past CLOSE_WAIT_S and still waiting
    llm._exit_run()                                    # the reply is done
    th.join(5)
    assert ("build", sv.HEF_NAME) in chip.calls and out.get("language") == "zh"
    llm.close()
