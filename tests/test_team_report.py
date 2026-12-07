"""team.py submit refuses a report without the self-review sections (AGENTS.md section 2)."""
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location("team", Path(__file__).resolve().parents[1] / "tools" / "team.py")
team = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(team)

FULL = """## 做了什麼
加了攝影機存檔。

## 驗收
1. python -m pytest -q：全過。

## 對抗審查
找到存檔沒有處理磁碟滿，已修。

## 還沒做或不確定的
沒有。
"""


def test_a_full_report_passes():
    assert team.missing_report_parts(FULL) == []


def test_heading_styles_people_actually_write_are_accepted():
    for note in ("- **驗收**：跑了\n- **對抗審查**：沒找到問題", "**驗收**\n**對抗審查**", "### 驗收\n> 對抗審查：無"):
        assert team.missing_report_parts(note) == [], note


def test_numbered_bracketed_and_table_headings_are_accepted():
    for note in ("## 2. 驗收\n## 3. 對抗審查", "1. 驗收：跑了\n2. 對抗審查：無", "【驗收】跑了\n【對抗審查】無",
                 "| 驗收 | 跑了 |\n| 對抗審查 | 無 |"):
        assert team.missing_report_parts(note) == [], note


def test_a_missing_section_is_named():
    assert team.missing_report_parts(FULL.replace("## 對抗審查", "## 其他")) == ["對抗審查"]
    assert team.missing_report_parts("做了什麼；怎麼驗證") == ["驗收", "對抗審查"]


def test_the_report_can_come_from_a_file(tmp_path):
    from types import SimpleNamespace
    report = tmp_path / "報告.md"
    report.write_text(FULL, encoding="utf-8-sig")       # Notepad on Windows adds a BOM
    note = team.submit_note(SimpleNamespace(file=str(report), note=None))
    assert note.startswith("## 做了什麼") and team.missing_report_parts(note) == []


def test_a_missing_report_file_is_reported_by_name(tmp_path):
    from types import SimpleNamespace
    import pytest
    with pytest.raises(team.TeamError, match="找不到報告檔"):
        team.submit_note(SimpleNamespace(file=str(tmp_path / "沒有.md"), note=None))


def test_without_a_file_the_note_is_used():
    from types import SimpleNamespace
    assert team.submit_note(SimpleNamespace(file=None, note="## 驗收\n跑了")) == "## 驗收\n跑了"


def test_a_passing_mention_is_not_a_section():
    note = "## 做了什麼\n功能做好了，之後再做驗收和對抗審查。"
    assert team.missing_report_parts(note) == ["驗收", "對抗審查"]
