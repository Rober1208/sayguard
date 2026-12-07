"""Status codes every model component reports, and how much each should worry the owner.

A component's status() puts one of these in "code" (docs/INTERFACES.md, "Status codes"); the plain
status page turns it into words and an action. Use the constants, not string literals. A new code is
added here and in the code tables of docs/INTERFACES.md and docs/INTERFACES.zh-TW.md together
(tests/test_interfaces_doc.py checks all three).
"""
from __future__ import annotations

import os
import re
from collections.abc import Iterable
from pathlib import Path

OK = "ok"                    # working
IDLE = "idle"                # loads on first use and has not been needed yet
DISABLED = "disabled"        # turned off in the configuration
LOADING = "loading"          # starting up, or the Hailo USB service is still loading the device
NO_RUNTIME = "no_runtime"    # the software this backend needs is not installed
NO_DRIVER = "no_driver"      # HailoRT is there, the USB driver or Hailo USB service is not
UNPLUGGED = "unplugged"      # no UGen300 found
BUSY = "busy"                # another process holds the chip
NO_MODEL = "no_model"        # a model file is missing
FAULT = "fault"              # the chip stopped answering during a run; reopening
UNREACHABLE = "unreachable"  # a model server (Ollama, hailo-ollama) does not answer
ERROR = "error"              # anything else; the message says what

CODES = (OK, IDLE, DISABLED, LOADING, NO_RUNTIME, NO_DRIVER, UNPLUGGED, BUSY, NO_MODEL, FAULT, UNREACHABLE, ERROR)

# The level names match the plain status page's "level": ok = nothing to do; warning = it should clear
# by itself (wait); error = someone has to act (install, plug in, start or replace something).
LEVELS = ("ok", "warning", "error")
LEVEL = {
    OK: "ok", IDLE: "ok", DISABLED: "ok",
    LOADING: "warning", BUSY: "warning", FAULT: "warning",
    NO_RUNTIME: "error", NO_DRIVER: "error", UNPLUGGED: "error", NO_MODEL: "error", UNREACHABLE: "error",
    ERROR: "error",
}
USABLE = frozenset({OK, IDLE})    # status()["ok"] is true for these codes only

# Detection and alerts keep working without these, so their problems show at most as "warning".
OPTIONAL = frozenset({"verifier", "open_vocab", "asr", "llm"})


def level(code: str | None, component: str | None = None) -> str:
    """An unknown or missing code counts as "error", so a typo never shows as healthy. With a component
    name, an optional component (OPTIONAL) is capped at "warning"."""
    lv = LEVEL.get(code, "error")
    if component in OPTIONAL and lv == "error":
        return "warning"
    return lv


def worst_level(levels: Iterable[str]) -> str:
    """The most serious of some levels; "ok" for none. Unknown level names count as "error"."""
    return max((lv if lv in LEVELS else "error" for lv in levels), key=LEVELS.index, default="ok")


def worst(codes: Iterable[str | None]) -> str:
    """The most serious level among codes, without component caps; "ok" for none."""
    return worst_level(level(c) for c in codes)


# Where a path cannot go on: a character Windows does not allow in a name (" < > | * ? and the line end), a
# colon that ends a clause (": "), and a quote mark that closes one (' before a space or punctuation; the
# one in O'Brien does not) or opens one (' after a space: transformers quotes a URL holding the path again,
# "C:\m\whisper does not appear to have ... Checkout 'https://huggingface.co/C:\m\whisper/tree/main'", and
# without this the first path ran on to the last "/" of the URL). Parentheses are not here: "Program Files
# (x86)" is a folder name.
_PATH_DELIMS = re.compile(r"""(["<>|*?\n]|:(?=\s|$)|'(?=[\s,:;.)\]]|$)|(?<=\s)')""")
# Where one starts: a drive letter (also right after a digit, but not inside a word such as "http:/"), a UNC
# "\\", file:// , ~/ , // or a "/" that begins a word. Text in other scripts (CJK, with no space before the
# path) does not count as a word: "找不到C:\x\y.hef" and "找不到/home/jane/y.hef" hold a path.
_PATH_START = re.compile(r"(?<![A-Za-z_.])[A-Za-z]:[\\/]|\\\\(?=[^\s\\])|(?<![A-Za-z0-9_.])file:/{2,3}"
                         r"|(?<![A-Za-z0-9_.:/\\])(?:~(?=[\\/])|//(?=[^\s/])|/(?=[^\s/]))")
# The Windows prefixes of a long path: \\?\C:\x is C:\x, \\?\UNC\server\share is \\server\share. The "?" would
# otherwise end the path (_PATH_DELIMS) and leave "UNC\server\share\x" without a start.
_DEVICE_PREFIX = re.compile(r"(?<![A-Za-z0-9_.:/\\])[\\/]{2}[?.][\\/](UNC[\\/])?", re.I)
# A path that goes no deeper than a user's own folder: C:\Users\<name>, /Users/<name>, /home/<name>. Cut down to
# a file name it would be the name of the user, so it becomes "~".
_PROFILE_ROOT = re.compile(r"(?:file:/{2,3})?(?:[A-Za-z]:[\\/]|/)(?i:users|home)[\\/][^\\/]+")


def _fold(path: str) -> str:
    """A path for comparing: one kind of separator, none at the end, and no case on Windows."""
    p = re.sub(r"[\\/]+", "/", path.strip()).rstrip("/")
    return p.casefold() if os.name == "nt" else p


def _home() -> str | None:
    """This account's home folder, folded (_fold); None when it is unknown or too short to mean anything."""
    try:
        home = _fold(str(Path.home()))
    except (RuntimeError, KeyError, OSError):
        return None
    return home if len(home) > 3 else None


def _is_home(path: str, home: str) -> bool:
    """`path` is the home folder, or the home folder and then words with no further separator ("... jane is
    gone"): cut down to the last part, either would show the user's name."""
    p = _fold(path)
    return p == home or (p.startswith(home) and p[len(home)].isspace() and "/" not in p[len(home):])


def scrub_paths(text: str) -> str:
    """`text` with each file path cut down to the file name: "HEF not found: C:\\Users\\Jane Doe\\m\\x.hef"
    becomes "HEF not found: x.hef".

    The "error" of a status dict is read over the LAN and must not show the folders of this machine
    (docs/INTERFACES.md, section 6); the log keeps the whole text. A path may hold spaces and brackets, so it
    is taken to run up to the last separator before the next place where it cannot go on (_PATH_DELIMS).
    Lossy on purpose: when a message holds two paths, what stands between them goes too, and so does a
    "/" after a path in the same clause ("read/write"). Anything that looks like a path is cut, a URL path
    such as "/api/state" ("GET state 500") and a bare "C:\\" (nothing is left) included. A leak is worse than a
    message that is cut short.
    A path that stops at the user's own folder ("C:\\Users\\Jane Doe", this account's home) would show the
    user's name as its last part, so it becomes "~". A relative path or one with an environment variable in it
    ("models\\x.hef", "%USERPROFILE%\\x.hef") names no folder of this machine and stays.

    Scrub first and cut to a length after: a path cut in the middle of a folder name shows that half name."""
    text = _DEVICE_PREFIX.sub(lambda m: "\\\\" if m.group(1) else "", text)
    home = _home()
    parts = _PATH_DELIMS.split(text)        # the odd items are the delimiters
    for i in range(0, len(parts), 2):
        seg = parts[i]
        m = _PATH_START.search(seg)
        if not m:
            continue
        path = seg[m.start():]
        last = max(path.rfind("\\"), path.rfind("/"))
        if last < 0:
            continue
        at_home = _PROFILE_ROOT.fullmatch(path) or (home is not None and _is_home(path, home))
        parts[i] = seg[:m.start()] + ("~" if at_home else path[last + 1:])
    return "".join(parts)


def for_load_error(e: BaseException) -> str:
    """The code for a model that failed to load (verifier, speech, open vocabulary), so that each of
    them sorts the failures the same way:

    - ImportError: the software is not installed (torch, clip, transformers, ultralytics) -> no_runtime.
    - FileNotFoundError: a weights, probe or model file is not there -> no_model.
    - anything else -> error, with the message in "error". That includes out of memory (resources.
      ResourceError), a file that is there but cannot be read, and a CUDA or driver failure: none of
      them tells which of install, replace or wait is the fix.
    A model on the UGen300 has its own, finer sorting (chip_session.py: classify)."""
    if isinstance(e, ImportError):
        return NO_RUNTIME
    if isinstance(e, FileNotFoundError):
        return NO_MODEL
    return ERROR
