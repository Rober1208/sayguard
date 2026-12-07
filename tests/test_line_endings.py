"""Windows batch files must reach the working tree with CRLF line endings.

cmd.exe misreads a .cmd/.bat file that has LF line endings: lines run together and
fragments of them run as commands.  .gitattributes makes git check these files out
with CRLF, but git does not rewrite a file that was already checked out before the
rule arrived (or before a merge brought the file in), so such a working tree keeps
LF and git status stays clean.  This test catches that on the machine where it
happens; a fresh checkout (CI) always passes.
"""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BATCH_SUFFIXES = {".cmd", ".bat"}


def _tracked_batch_files():
    if shutil.which("git") is None or not (ROOT / ".git").exists():
        return None
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    names = [n for n in out.decode("utf-8").split("\0") if n]
    return [ROOT / n for n in names if Path(n).suffix.lower() in BATCH_SUFFIXES]


def test_batch_files_in_the_working_tree_use_crlf():
    files = _tracked_batch_files()
    if files is None:
        pytest.skip("not a git checkout")
    lf_only = []
    for f in files:
        if not f.is_file():      # deleted locally or left out of a sparse checkout
            continue
        data = f.read_bytes()
        if data.count(b"\n") != data.count(b"\r\n"):
            lf_only.append(f.relative_to(ROOT).as_posix())
    assert not lf_only, (
        f"these batch files have LF line endings in the working tree: {lf_only}. "
        "cmd.exe misreads them. If you have no uncommitted edits in a file, delete it and "
        "run `git checkout -- <file>` to get the CRLF copy that .gitattributes asks for."
    )
