"""docs/INTERFACES.md and its Chinese copy list the same status codes as sayguard/codes.py."""
import re
from pathlib import Path

from sayguard import codes

DOCS = Path(__file__).resolve().parents[1] / "docs"


def table_codes(path: Path) -> list[str]:
    """First-column codes of the status code table: the section whose heading holds `codes-table`."""
    text = path.read_text(encoding="utf-8")
    m = re.search(r"<!-- codes-table -->(.*?)<!-- /codes-table -->", text, re.S)
    assert m, f"{path.name}: no status code table"
    return re.findall(r"^\|\s*`([a-z_]+)`\s*\|", m.group(1), re.M)


def test_english_table_matches_codes_py():
    assert table_codes(DOCS / "INTERFACES.md") == list(codes.CODES)


def test_chinese_table_matches_codes_py():
    assert table_codes(DOCS / "INTERFACES.zh-TW.md") == list(codes.CODES)


def test_levels_in_the_tables_match_codes_py():
    for name in ("INTERFACES.md", "INTERFACES.zh-TW.md"):
        text = (DOCS / name).read_text(encoding="utf-8")
        table = re.search(r"<!-- codes-table -->(.*?)<!-- /codes-table -->", text, re.S).group(1)
        for row in re.findall(r"^\|\s*`([a-z_]+)`\s*\|(.*)$", table, re.M):
            code, rest = row
            assert rest.rstrip().rstrip("|").rsplit("|", 1)[-1].strip() == f"`{codes.level(code)}`", (name, code)
