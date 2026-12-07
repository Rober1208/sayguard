"""The language model clients: an Ollama-compatible chat API (LLMClient), or HailoRT-GenAI in this process
(genai.GenAILLMClient). make_llm picks one from llm.backend (docs/INTERFACES.md, section 9)."""
from __future__ import annotations

import atexit
import logging
import os
import threading
import time
from typing import Any

import httpx

from . import codes

log = logging.getLogger("sayguard.llm")

# /api/state asks status() on every poll (about once a second, per viewer). One check of the server answers all the
# polls of STATUS_TTL_S, and a check gives up sooner than it used to (lead, review of #66 on task #23).
STATUS_TTL_S = 5.0
CHECK_TIMEOUT = httpx.Timeout(2.0, connect=1.0)


class LLMClient:
    def __init__(self, base_url: str, model: str, timeout_s: float = 60, backend: str = "ollama"):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout_s
        self.backend = backend
        self._status_lock = threading.Lock()
        self._status: dict | None = None
        self._status_at = 0.0

    def available(self) -> bool:
        """One check of the server (/api/tags). Gives up after 1 s without a connection, or after 2 s without data
        once connected (CHECK_TIMEOUT, per read; it used to be 3 s for each)."""
        try:
            r = httpx.get(f"{self.base_url}/api/tags", timeout=CHECK_TIMEOUT)
            return r.status_code == 200
        except (httpx.HTTPError, OSError):
            return False

    def status(self) -> dict:
        """{"ok", "code", "error", "retry_in_s", "online", "model", "backend"} (docs/INTERFACES.md, sections 6, 7).

        It asks the server and nothing else: a server that answers is "ok" even if it has not loaded the model yet,
        and one that does not answer is "unreachable" (rules can still be drafted by the code-only parser). The
        answer is kept for STATUS_TTL_S; a poll that comes in while the check runs waits for it (a few seconds at
        most, see available()) and shares its answer, so call it from a worker thread. The base_url is left out: /api/state can be read over
        the LAN. "backend" is "ollama": Ollama on a PC and hailo-ollama answer the same calls,
        so nothing here can tell them apart."""
        with self._status_lock:
            if self._status is None or time.monotonic() - self._status_at >= STATUS_TTL_S:
                self._status = self._check()
                self._status_at = time.monotonic()
            return dict(self._status)

    def _check(self) -> dict:
        try:
            online = self.available()
        except Exception:          # a base_url httpx cannot parse (httpx.InvalidURL): /api/state still has to answer
            online = False
        return {"ok": online, "code": codes.OK if online else codes.UNREACHABLE,
                "error": None if online else "The language model server does not answer",
                "retry_in_s": None, "online": online, "model": self.model, "backend": self.backend}

    def close(self) -> None:
        """Nothing to free: every request makes its own connection. Here so every make_llm client has close()."""

    def chat(self, messages: list[dict], fmt: dict | str | None = None,
             temperature: float = 0.2, max_tokens: int = 512) -> str:
        body = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": temperature, "num_predict": max_tokens},
        }
        if fmt is not None:
            body["format"] = fmt
        r = httpx.post(f"{self.base_url}/api/chat", json=body, timeout=self.timeout)
        r.raise_for_status()
        return r.json()["message"]["content"]


_clients: dict[tuple, Any] = {}
_clients_lock = threading.Lock()
_atexit_registered = False


def _hef_key(hef) -> str:
    """The HEF as make_llm tells settings apart: '@work/models/x.hef' and the same file written out are one model on
    the chip, not two."""
    if not hef:
        return str(hef)
    try:
        from .config import resolve
        return os.path.normcase(os.path.abspath(str(resolve(hef))))
    except Exception:                       # a value resolve() cannot take: GenAILLMClient.status() reports it
        return str(hef)


def make_llm(cfg: dict | None = None, *, min_timeout_s: float = 0.0) -> Any:
    """The LLM client for this configuration (docs/INTERFACES.md, section 9).

    llm.backend:
    - "ollama" (default): any Ollama-compatible server at llm.base_url (Ollama on a PC);
    - "hailo": HailoRT-GenAI in this process, through ChipSession, with llm.hef (D4, option a).

    One object per process for the same settings: a rebuild gets the same object back, so a camera change never
    reloads the model on the chip. Every object made here is closed once, at process exit (atexit); Pipeline.stop()
    never closes it.
    """
    cfg = cfg or {}
    lcfg = cfg.get("llm") or {}
    backend = str(lcfg.get("backend", "ollama")).strip().lower()
    timeout_s = lcfg.get("timeout_s")
    timeout_s = max(60.0 if timeout_s is None else float(timeout_s), min_timeout_s)   # eval scripts ask for 120 s

    if backend == "ollama":
        base_url = lcfg.get("base_url") or "http://127.0.0.1:11434"
        model = lcfg.get("model") or "qwen2.5:1.5b"
        key = ("http", backend, str(base_url), str(model), timeout_s)

        def build():
            return LLMClient(base_url, model, timeout_s, backend=backend)
    elif backend == "hailo":
        from .genai import GenAILLMClient
        group_id = (cfg.get("chip") or {}).get("group_id")
        key = ("hailo", str(lcfg.get("model")), _hef_key(lcfg.get("hef")), timeout_s, str(group_id))

        def build():
            return GenAILLMClient({**lcfg, "timeout_s": timeout_s}, group_id=group_id)
    else:
        raise ValueError(f"unknown llm backend: {backend} (ollama or hailo)")

    global _atexit_registered
    with _clients_lock:
        client = _clients.get(key)
        if client is None:
            client = _clients[key] = build()
            if not _atexit_registered:
                atexit.register(close_all)
                _atexit_registered = True
        return client


def close_all() -> None:
    """Close every client make_llm made, and forget them (process exit; tests)."""
    with _clients_lock:
        clients = list(_clients.values())
        _clients.clear()
    for client in clients:
        try:
            client.close()
        except Exception as e:
            log.warning("could not close the language model client: %s", type(e).__name__)
