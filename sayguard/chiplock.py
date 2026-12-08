"""Who holds the UGen300. Only one process can open the chip and HailoRT's error does not say who
has it, so HailoDetector takes this lock first. The operating system drops the lock
when the process ends, however it ends, so a crash never leaves the chip marked as taken.

Share it between accounts or folders on one machine with SAYGUARD_CHIP_LOCK (a path everyone can
write). SAYGUARD_USER names the person, which matters when people share one account.
"""
from __future__ import annotations

import getpass
import json
import logging
import os
import sys
import time
from pathlib import Path

log = logging.getLogger("sayguard.chiplock")

LOCK_BYTE = 1 << 30                 # far past the details: Windows cannot read a locked byte range
HELD_ENV = "SAYGUARD_CHIP_HELD"     # set by a parent that already holds the lock, for the command it runs


def lock_path() -> Path:
    p = os.environ.get("SAYGUARD_CHIP_LOCK")
    if p:
        return Path(p)
    from .config import work_dir
    return work_dir() / "chip.lock"


def _open_file(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    return os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o666), "r+b")


if sys.platform == "win32":
    import msvcrt

    def _try_lock(f) -> bool:
        f.seek(LOCK_BYTE)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock(f) -> None:
        f.seek(LOCK_BYTE)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _try_lock(f) -> bool:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def _unlock(f) -> None:
        fcntl.flock(f, fcntl.LOCK_UN)


def who_am_i() -> str:
    return os.environ.get("SAYGUARD_USER") or getpass.getuser()


class ChipLock:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else lock_path()
        self._file = None

    def acquire(self, what: str | None = None) -> bool:
        """False when someone else holds the chip. A lock file that cannot be used only logs:
        the chip itself still refuses a second process."""
        if os.environ.get(HELD_ENV):
            return True
        try:
            f = _open_file(self.path)
        except OSError as e:
            log.warning("no chip lock at %s: %s", self.path, e)
            return True
        for attempt in range(5):        # holder() takes the lock for an instant to look at it
            if _try_lock(f):
                break
            time.sleep(0.02)
        else:
            f.close()
            return False
        details = {"who": who_am_i(), "what": what or " ".join(sys.argv), "pid": os.getpid(), "since": time.time()}
        f.seek(0)
        f.truncate()
        f.write(json.dumps(details).encode("utf-8"))
        f.flush()
        self._file = f
        return True

    def release(self) -> None:
        f, self._file = self._file, None
        if f is not None:
            try:
                _unlock(f)
            finally:
                f.close()


def holder(path: Path | None = None) -> dict | None:
    """The holder's details, or None when the chip is free."""
    path = Path(path) if path else lock_path()
    try:
        f = _open_file(path)
    except OSError as e:
        return {"unusable": True, "what": f"lock file not usable: {path} ({e})"}
    with f:
        for attempt in range(3):        # another look at the lock can be holding it for an instant
            if _try_lock(f):
                _unlock(f)
                return None
            time.sleep(0.02)
        f.seek(0)
        try:
            return json.loads(f.read(4096).decode("utf-8"))
        except ValueError:
            return {}


def describe(h: dict) -> str:
    since = h.get("since")
    when = f", since {time.strftime('%H:%M', time.localtime(since))} ({(time.time() - since) / 60:.0f} min)" if since else ""
    return f"{h.get('who', 'someone')}: {h.get('what', '?')}{when}, PID {h.get('pid', '?')}"
