"""The chip lock: only one holder, and the operating system frees it however the holder ends."""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

from sayguard.chiplock import HELD_ENV, ChipLock, describe, holder

ROOT = Path(__file__).resolve().parents[1]
HOLD = """
import sys, time
sys.path.insert(0, {root!r})
from sayguard.chiplock import ChipLock
lock = ChipLock({path!r})
print("got" if lock.acquire("test job") else "busy", flush=True)
time.sleep(60)
"""


def _hold(path, env=None):
    p = subprocess.Popen([sys.executable, "-c", HOLD.format(root=str(ROOT), path=str(path))],
                         stdout=subprocess.PIPE, text=True, env=env)
    assert p.stdout.readline().strip() == "got"
    return p


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv(HELD_ENV, raising=False)
    monkeypatch.setenv("SAYGUARD_USER", "alice")


def test_free_lock_has_no_holder(tmp_path):
    assert holder(tmp_path / "chip.lock") is None


def test_acquire_shows_the_holder_and_release_frees_it(tmp_path):
    path = tmp_path / "chip.lock"
    lock = ChipLock(path)
    assert lock.acquire("python job.py")
    h = holder(path)
    assert h["who"] == "alice" and h["what"] == "python job.py"
    assert "alice: python job.py" in describe(h)
    lock.release()
    assert holder(path) is None


def test_second_holder_is_refused_until_the_first_is_killed(tmp_path):
    path = tmp_path / "chip.lock"
    p = _hold(path)
    try:
        assert not ChipLock(path).acquire()
        assert holder(path)["what"] == "test job"
    finally:
        p.kill()
        p.wait()
        p.stdout.close()
    for _ in range(50):         # the system lets go a moment after the process is gone
        if holder(path) is None:
            break
        time.sleep(0.1)
    assert holder(path) is None
    lock = ChipLock(path)
    assert lock.acquire()
    lock.release()


def test_a_command_run_under_a_held_lock_does_not_lock_against_itself(tmp_path, monkeypatch):
    path = tmp_path / "chip.lock"
    p = _hold(path)
    try:
        monkeypatch.setenv(HELD_ENV, "1")
        lock = ChipLock(path)
        assert lock.acquire()
        lock.release()
    finally:
        p.kill()
        p.wait()
        p.stdout.close()


def test_unusable_lock_file_does_not_stop_the_detector(tmp_path):
    (tmp_path / "file").write_text("x")
    lock = ChipLock(tmp_path / "file" / "chip.lock")     # a file where the folder should be
    assert lock.acquire()
    lock.release()
