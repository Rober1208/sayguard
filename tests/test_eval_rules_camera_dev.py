"""scripts/eval_rules.py --dev in camera mode (A8's spec, #23; added in B12 #39 because its acceptance 4 needs it
before A8's PR #81 lands): only the dev sentences of tests/test_parser.py, never the held-out ones, and the result goes
to SAYGUARD_WORK/results only, never docs/results.

The language model is a stand-in, patched in whichever way the script makes it (LLMClient today, make_llm after #81),
so the test never reaches a server."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import eval_rules  # noqa: E402


class FakeLLM:
    def available(self):
        return True

    def chat(self, *args, **kwargs):
        return '{"name": "x", "type": "no_helmet", "message": "x"}'


def run(monkeypatch, tmp_path, argv):
    monkeypatch.setattr(sys, "argv", ["eval_rules.py", *argv])
    monkeypatch.setattr(eval_rules, "LLMClient", lambda *a, **k: FakeLLM(), raising=False)
    monkeypatch.setattr(eval_rules, "make_llm", lambda *a, **k: FakeLLM(), raising=False)
    monkeypatch.setattr(eval_rules, "work_dir", lambda: tmp_path)
    written: list[Path] = []
    real = Path.write_text

    def record(self, data, *args, **kwargs):
        written.append(Path(self).resolve())
        if tmp_path.resolve() in Path(self).resolve().parents:
            return real(self, data, *args, **kwargs)
        return len(data)                  # anything else (docs/results) is recorded, never written

    monkeypatch.setattr(Path, "write_text", record)
    eval_rules.main()
    return written


def test_camera_dev_reads_no_held_out_sentence_and_writes_only_the_work_folder(monkeypatch, tmp_path):
    written = run(monkeypatch, tmp_path, ["--dev"])
    assert written == [(tmp_path / "results" / "rule_parsing_dev.json").resolve()]
    out = json.loads((tmp_path / "results" / "rule_parsing_dev.json").read_text(encoding="utf-8"))
    assert list(out["sets"]) == ["dev (used to build the extractor)", "dev: spoken shifts (B12)"]
    texts = {row["text"] for s in out["sets"].values() for row in s["rows"]}
    # only a count: a failing assert on the sets themselves would print held-out sentences into the test log
    shared = len(texts & {t for t, _ in eval_rules.HELDOUT})
    assert len(texts) > 0
    assert shared == 0, f"{shared} held-out sentence(s) in the dev run"


def test_the_eval_parses_with_the_shifts_as_the_server_does(monkeypatch, tmp_path):
    """B12: a spoken 「夜班」 is measured the way /api/rules/parse treats it (the default shifts here)."""
    run(monkeypatch, tmp_path, ["--dev"])
    out = json.loads((tmp_path / "results" / "rule_parsing_dev.json").read_text(encoding="utf-8"))
    rows = out["sets"]["dev: spoken shifts (B12)"]["rows"]
    assert rows and all(r["rules"]["ok"] for r in rows), [r for r in rows if not r["rules"]["ok"]]
