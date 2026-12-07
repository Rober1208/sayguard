"""Stored secrets (camera passwords; later peer keys and webhook URLs), docs/INTERFACES.md section 3.

protect(secret) -> "dpapi:<base64>"   unprotect(token) -> secret, ValueError for anything it cannot read

On Windows this is DPAPI with CRYPTPROTECT_LOCAL_MACHINE: any account on this PC that can read the token
can decrypt it, which is what lets the service (LocalSystem) and an administrator's manual run share
local.yaml, and why the data folder is locked down (section 1).  A token only works on the Windows
installation that made it: a state folder copied to another PC loses its secrets, and the caller treats
them as missing (a camera then shows needs_password).

Elsewhere (Linux CI) protect() raises unless SAYGUARD_TEST_SECRETS=1, which writes "test:<base64>": not
encrypted at all, so tests only.  unprotect() refuses test tokens unless the same variable is set.
"""
from __future__ import annotations

import base64
import binascii
import os
import sys

PREFIX = "dpapi:"
TEST_PREFIX = "test:"

CRYPTPROTECT_UI_FORBIDDEN = 0x1
CRYPTPROTECT_LOCAL_MACHINE = 0x4


def _test_mode() -> bool:
    """SAYGUARD_TEST_SECRETS=1, outside the service: a leftover variable on the product machine must never make
    the service store passwords unencrypted (it would then fail to store them instead, 503)."""
    if os.environ.get("SAYGUARD_TEST_SECRETS") != "1":
        return False
    if os.environ.get("SAYGUARD_SERVICE") == "1":
        raise RuntimeError("SAYGUARD_TEST_SECRETS is for tests only and is refused in the SayGuard service")
    return True


def available() -> bool:
    """True where protect() works: Windows, or tests with SAYGUARD_TEST_SECRETS=1."""
    try:
        return sys.platform == "win32" or _test_mode()
    except RuntimeError:
        return False


def protect(secret: str) -> str:
    if not isinstance(secret, str):
        raise TypeError("secret must be a str")
    data = secret.encode("utf-8")
    if sys.platform == "win32" and not _test_mode():
        return PREFIX + base64.b64encode(_crypt(data, protect=True)).decode("ascii")
    if _test_mode():
        return TEST_PREFIX + base64.b64encode(data).decode("ascii")
    raise RuntimeError("stored secrets need Windows DPAPI (set SAYGUARD_TEST_SECRETS=1 in tests only)")


def unprotect(token: str) -> str:
    """The secret, or ValueError: not a token, damaged, made on another PC, or a test token outside tests."""
    if not isinstance(token, str):
        raise ValueError("not a stored secret")
    try:
        if token.startswith(PREFIX):
            if sys.platform != "win32":
                raise ValueError("a DPAPI secret can only be read on the Windows PC that stored it")
            blob = base64.b64decode(token[len(PREFIX):], validate=True)
            return _crypt(blob, protect=False).decode("utf-8")
        if token.startswith(TEST_PREFIX):
            try:
                allowed = _test_mode()
            except RuntimeError:
                allowed = False             # in the service: a test token is just unreadable
            if not allowed:
                raise ValueError("test secrets are only read with SAYGUARD_TEST_SECRETS=1, outside the service")
            return base64.b64decode(token[len(TEST_PREFIX):], validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, OSError) as e:
        raise ValueError(f"stored secret cannot be read: {type(e).__name__}") from None
    raise ValueError("not a stored secret")


def _crypt(data: bytes, protect: bool) -> bytes:
    """CryptProtectData / CryptUnprotectData through ctypes (no pywin32 in the product)."""
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    fn.argtypes = [ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.POINTER(DATA_BLOB), ctypes.c_void_p,
                   ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB)]
    fn.restype = wintypes.BOOL

    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = DATA_BLOB()
    flags = CRYPTPROTECT_UI_FORBIDDEN | (CRYPTPROTECT_LOCAL_MACHINE if protect else 0)
    # description, optional entropy, reserved and prompt struct are all NULL
    if not fn(ctypes.byref(blob_in), None, None, None, None, flags, ctypes.byref(blob_out)):
        err = ctypes.get_last_error()
        raise OSError(err, f"{'CryptProtectData' if protect else 'CryptUnprotectData'} failed ({err})")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))
