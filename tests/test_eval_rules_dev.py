"""Unit tests for scripts/eval_rules.py --dev isolation (Task A8 / Issue #23).

Acceptance criteria #6:
- eval_rules.py --dev 不讀保留測試句
- eval_rules.py --dev 不寫 docs/results
各有一個測試。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import eval_rules


def test_eval_rules_dev_does_not_read_heldout_sentences(monkeypatch):
    """Verify that --dev strictly omits all heldout sets in both camera and site modes."""
    # 1. Camera mode with --dev
    test_args_camera = ["eval_rules.py", "--dev"]
    monkeypatch.setattr(sys, "argv", test_args_camera)

    mock_llm = MagicMock()
    mock_llm.available.return_value = True
    monkeypatch.setattr("eval_rules.make_llm", lambda cfg, **kw: mock_llm)

    written_data = {}
    def mock_write(self, data, *args, **kwargs):
        written_data[self.name] = json.loads(data)

    monkeypatch.setattr(Path, "write_text", mock_write)

    with patch.object(mock_llm, "chat", return_value='{"name": "x", "type": "no_helmet"}'):
        eval_rules.main()

    # Verify that in camera mode with --dev:
    # 1. Output file is rule_parsing_dev.json
    assert "rule_parsing_dev.json" in written_data
    content_camera = written_data["rule_parsing_dev.json"]
    # 2. sets must ONLY contain dev set, NEVER the held-out set
    assert "held-out (never used for tuning)" not in content_camera["sets"]
    assert "dev (used to build the extractor)" in content_camera["sets"]
    # 3. None of the sentences in content_camera rows come from HELDOUT
    heldout_texts = {t for t, _ in eval_rules.HELDOUT}
    camera_eval_texts = {row["text"] for row in content_camera["sets"]["dev (used to build the extractor)"]["rows"]}
    assert not (camera_eval_texts & heldout_texts), "dev eval must not contain heldout sentences!"

    # 2. Site mode with --dev
    written_data.clear()
    test_args_site = ["eval_rules.py", "--site", "--dev"]
    monkeypatch.setattr(sys, "argv", test_args_site)

    with patch.object(mock_llm, "chat", return_value='{"name": "x", "type": "no_helmet"}'):
        eval_rules.main()

    assert "rule_parsing_site_dev.json" in written_data
    content_site = written_data["rule_parsing_site_dev.json"]
    # Verify that heldout v1 and v2 are omitted in site mode
    assert "site dev (may be used to fix the parser)" in content_site["sets"]
    for s_name in content_site["sets"].keys():
        assert "held-out" not in s_name.lower()
        assert "heldout" not in s_name.lower()


def test_eval_rules_dev_does_not_write_docs_results(monkeypatch, tmp_path):
    """Verify that --dev writes only to SAYGUARD_WORK/results and never writes to docs/results."""
    test_args = ["eval_rules.py", "--dev"]
    monkeypatch.setattr(sys, "argv", test_args)

    mock_llm = MagicMock()
    mock_llm.available.return_value = True
    monkeypatch.setattr("eval_rules.make_llm", lambda cfg, **kw: mock_llm)

    # Redirect work_dir() to a temporary directory in eval_rules module
    custom_work = tmp_path / "work"
    monkeypatch.setattr("eval_rules.work_dir", lambda: custom_work)

    written_paths = []
    def recording_write_text(self, data, *args, **kwargs):
        written_paths.append(self.resolve())

    monkeypatch.setattr(Path, "write_text", recording_write_text)

    with patch.object(mock_llm, "chat", return_value='{"name": "x", "type": "no_helmet"}'):
        eval_rules.main()

    docs_results_dir = (ROOT / "docs" / "results").resolve()
    for path in written_paths:
        # Must be under custom_work
        assert str(custom_work.resolve()) in str(path)
        # Must NOT be under docs/results
        assert str(docs_results_dir) not in str(path)
