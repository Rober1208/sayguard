"""Make the repo importable without installing it, whatever directory pytest runs from.

Tests here exercise pure-Python code only; none may import torch/ultralytics/transformers
or load a model, so they are safe to run while the GPU is busy with training.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


import threading

import pytest

TEARDOWN_WAIT_S = 30.0


@pytest.fixture(autouse=True)
def _fresh_chip_session():
    """One ChipSession lives per process; a test that opens one must not leave its state for the next test."""
    from sayguard import chip_session

    chip_session._reset_session()
    yield
    with chip_session._session_lock:                # as _reset_session, but the release below has a limit
        session, chip_session._session = chip_session._session, None
    leaked = sorted(h.user for h in session._handles) if session is not None else []
    if session is not None:
        # a deadlock in the session fails this test instead of hanging the whole run (no lock of the module is
        # held while it waits, so the next test still starts on a new session)
        t = threading.Thread(target=session._drop, daemon=True)
        t.start()
        t.join(TEARDOWN_WAIT_S)
        if t.is_alive():
            pytest.fail(f"releasing the chip session took over {TEARDOWN_WAIT_S:.0f} s (a deadlock?)")
    assert not leaked, f"the test left chip handles open: {leaked} (close every handle it attaches)"


@pytest.fixture(autouse=True)
def _fresh_llm_clients():
    """make_llm keeps one client per process (docs/INTERFACES.md section 9, #23), with its status() answer cached
    for a few seconds: a test never gets the client an earlier test made. Set up after _fresh_chip_session, so it is
    torn down first and a language model on the (fake) chip is closed before that fixture looks for open handles."""
    yield
    from sayguard import llm
    llm.close_all()
