"""scripts/eval_spoken_rules.py --dev (A9, #24): the development sentences only, never a held-out one, and the
results only under SAYGUARD_WORK/results. Runs the real main() with the voice service, the speech model and the
language model replaced, so it needs no network, no ffmpeg and no chip."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def S():
    spec = importlib.util.spec_from_file_location("eval_spoken_rules_under_test", ROOT / "scripts" / "eval_spoken_rules.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class NoHeldOut(list):
    """Stands in for the held-out sentences: any look at them fails the test."""

    def _refuse(self, *a, **k):
        raise AssertionError("a held-out sentence was read")

    __iter__ = __getitem__ = __len__ = __bool__ = _refuse


@pytest.fixture
def dev_only(S, monkeypatch, tmp_path):
    """A sentence file with the dev set alone (a held-out set is simply not there), and E.HELDOUT that refuses."""
    data = json.loads((ROOT / "tests" / "site_rule_sentences.json").read_text(encoding="utf-8"))
    path = tmp_path / "sentences.json"
    path.write_text(json.dumps({"dev": data["dev"]}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(S, "SENTENCES", path)
    monkeypatch.setattr(S.E, "HELDOUT", NoHeldOut())
    return data


def test_dev_sets_are_the_development_sentences_only(S, dev_only):
    import test_parser as T
    sets = S.sentence_sets(True, {}, {})
    assert [name for name, *_ in sets] == ["hard-hat dev", "warehouse dev"]
    texts = [t for _, _, cases, _ in sets for t, _ in cases]
    assert texts == [t for t, e in T.CASES if e is not None] + [c["text"] for c in dev_only["dev"]]


def test_without_dev_the_held_out_sets_are_read(S, monkeypatch):
    """The other side of the test above: the guard really is in the way of a held-out run."""
    monkeypatch.setattr(S.E, "HELDOUT", NoHeldOut())
    with pytest.raises(AssertionError, match="held-out"):
        sets = S.sentence_sets(False, {}, {})
        [t for _, _, cases, _ in sets for t, _ in cases]


@pytest.mark.parametrize("dev, work_only, on_chip, docs", [(True, False, False, False), (False, True, False, False),
                                                           (True, True, False, False), (False, False, True, False),
                                                           (False, False, False, True)])
def test_only_a_full_held_out_run_off_the_chip_writes_docs_results(S, monkeypatch, tmp_path, dev, work_only, on_chip,
                                                                    docs):
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path / "work"))
    dirs = S.result_dirs(dev, work_only, on_chip)
    assert dirs[0] == tmp_path / "work" / "results" and (S.DOCS_RESULTS in dirs) == docs


def test_dev_run_end_to_end_writes_only_to_the_work_folder(S, dev_only, monkeypatch, tmp_path):
    monkeypatch.setenv("SAYGUARD_WORK", str(tmp_path / "work"))
    monkeypatch.setattr(S, "DOCS_RESULTS", tmp_path / "docs" / "results")
    spoken: list[str] = []
    heard: list[tuple] = []

    async def tts(text, voice, tries=4):
        spoken.append(text)
        return text.encode("utf-8")

    class Speech:
        def transcribe(self, data, filename, language, vocabulary=None):
            heard.append((language, vocabulary))
            return {"text": spoken[-1], "language": language, "ms": 1, "device": "cpu"}

    class Model:
        def __init__(self, *a, **k):
            pass

        def available(self):
            return True

        def chat(self, *a, **k):
            raise RuntimeError("no language model in this test: the parser falls back to its own rules")

    made = []
    monkeypatch.setattr(S, "tts", tts)
    monkeypatch.setattr(S, "decode_audio", lambda data, name="": np.full(S.SAMPLE_RATE, 0.1, dtype=np.float32))
    monkeypatch.setattr(S, "make_asr", lambda cfg: made.append(cfg["asr"]) or Speech())
    llm_cfgs = []
    monkeypatch.setattr(S, "make_llm", lambda cfg, min_timeout_s=0: llm_cfgs.append((cfg["llm"], min_timeout_s)) or Model())
    S.main(["--dev", "--limit", "2", "--asr-backend", "hailo", "--asr-hef", "@work/models/genai/W.hef",
            "--llm-backend", "hailo", "--llm-hef", "@work/models/genai/Q.hef"])

    out = tmp_path / "work" / "results" / "rule_parsing_spoken_dev.json"
    assert out.is_file() and not (tmp_path / "docs").exists()
    res = json.loads(out.read_text(encoding="utf-8"))
    assert res["sentences"] == "dev" and res["asr"] == {"backend": "hailo", "model": "W.hef"}
    assert list(res["sets"]) == ["hard-hat dev", "warehouse dev"] and len(spoken) == 2 * 2 * 2
    assert all(c["backend"] == "hailo" for c in made)
    assert [(c["backend"], c["hef"], m) for c, m in llm_cfgs] == [("hailo", "@work/models/genai/Q.hef", 120)]
    assert res["llm_backend"] == "hailo" and res["llm_hef"] == "Q.hef"
    assert all(v and v["zh"] and v["en"] for _, v in heard)          # the site's words go with every request