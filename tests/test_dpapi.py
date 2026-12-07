"""Stored secrets (sayguard/dpapi.py).  The DPAPI tests run only on Windows, where they call the real
CryptProtectData with CRYPTPROTECT_LOCAL_MACHINE; the rest also run on Linux CI."""
from __future__ import annotations

import base64
import struct
import sys

import pytest

from sayguard import dpapi

windows = pytest.mark.skipif(sys.platform != "win32", reason="DPAPI exists only on Windows")


@windows
def test_dpapi_round_trip_and_the_token_hides_the_secret(monkeypatch):
    monkeypatch.delenv("SAYGUARD_TEST_SECRETS", raising=False)
    secret = "Zq7@se/cret:pw 密碼"
    token = dpapi.protect(secret)
    assert token.startswith("dpapi:")
    blob = base64.b64decode(token[len("dpapi:"):])
    assert secret.encode("utf-8") not in blob and b"Zq7" not in blob
    assert dpapi.unprotect(token) == secret
    assert dpapi.protect(secret) != token          # salted: the same secret gives another token
    # machine scope (CRYPTPROTECT_LOCAL_MACHINE), so the service (LocalSystem) and an administrator's manual
    # run can both read it: the blob's dwFlags (after version, provider GUID, master key version and GUID)
    flags = struct.unpack("<I", blob[40:44])[0]
    assert flags & dpapi.CRYPTPROTECT_LOCAL_MACHINE


@windows
def test_a_damaged_dpapi_token_is_a_value_error(monkeypatch):
    monkeypatch.delenv("SAYGUARD_TEST_SECRETS", raising=False)
    token = dpapi.protect("pw")
    raw = bytearray(base64.b64decode(token[6:]))
    raw[-5] ^= 0xFF
    with pytest.raises(ValueError):
        dpapi.unprotect("dpapi:" + base64.b64encode(bytes(raw)).decode())
    with pytest.raises(ValueError):
        dpapi.unprotect("dpapi:not base64!")


def test_test_tokens_only_with_the_variable(monkeypatch):
    monkeypatch.setenv("SAYGUARD_TEST_SECRETS", "1")
    token = dpapi.protect("pw")
    assert token.startswith("test:") and dpapi.unprotect(token) == "pw"
    monkeypatch.delenv("SAYGUARD_TEST_SECRETS")
    with pytest.raises(ValueError):
        dpapi.unprotect(token)              # a test token is never a secret outside tests


@pytest.mark.parametrize("token", ["", "pw", "plain:pw", None, 5])
def test_anything_else_is_a_value_error(token):
    with pytest.raises(ValueError):
        dpapi.unprotect(token)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has DPAPI")
def test_without_dpapi_protect_refuses(monkeypatch):
    monkeypatch.delenv("SAYGUARD_TEST_SECRETS", raising=False)
    with pytest.raises(RuntimeError):
        dpapi.protect("pw")
    with pytest.raises(ValueError):
        dpapi.unprotect("dpapi:AAAA")
