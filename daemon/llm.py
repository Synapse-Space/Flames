"""LLM clients, streaming, and routing."""
import json

DONE = object()  # unique sentinel: the stream terminated cleanly


def sse_delta(line):
    """Parse one SSE line.

    Returns the content delta (str), DONE if the stream ended,
    or None if the line carries nothing to emit.
    """
    line = line.strip()
    if not line.startswith("data:"):
        return None
    payload = line[len("data:"):].strip()
    if payload == "[DONE]":
        return DONE
    try:
        obj = json.loads(payload)
    except json.JSONDecodeError:
        return None
    choices = obj.get("choices") or []
    if not choices:
        return None
    content = choices[0].get("delta", {}).get("content")
    # `content` may legitimately be a single space, so test for None,
    # not for falsiness.
    return content if content else None


import asyncio
import os

import httpx


class CloudAuthError(RuntimeError):
    pass


async def guard_first_token(agen, timeout):
    """Deadline only the first token, then stream freely.

    Raises asyncio.TimeoutError if nothing arrives within `timeout`.
    A slow tail is fine — the user is already hearing audio by then.
    """
    it = agen.__aiter__()
    first = await asyncio.wait_for(it.__anext__(), timeout)
    yield first
    async for chunk in it:
        yield chunk


class CloudClient:
    name = "cloud"

    def __init__(self, cfg):
        key = os.environ.get(cfg.cloud.api_key_env)
        if not key:
            raise CloudAuthError(
                f"env var {cfg.cloud.api_key_env} is not set"
            )
        base_url = os.environ.get(cfg.cloud.base_url_env)
        if not base_url:
            raise CloudAuthError(
                f"env var {cfg.cloud.base_url_env} is not set"
            )
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._model = cfg.cloud.model
        # If the endpoint turns out to use x-api-key instead of Bearer,
        # this becomes {"x-api-key": key}.
        self._headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        }

    async def stream(self, messages):
        body = {"model": self._model, "messages": messages, "stream": True}
        async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=5.0)) as c:
            async with c.stream("POST", self._url, json=body,
                                headers=self._headers) as r:
                r.raise_for_status()
                async for line in r.aiter_lines():
                    delta = sse_delta(line)
                    if delta is DONE:
                        return
                    if delta is not None:
                        yield delta


class LocalClient:
    name = "local"

    def __init__(self, cfg):
        self._url = cfg.local.ollama_url.rstrip("/") + "/api/chat"
        self._model = cfg.local.model

    async def stream(self, messages):
        body = {"model": self._model, "messages": messages, "stream": True,
                "think": False}
        async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=2.0)) as c:
            async with c.stream("POST", self._url, json=body) as r:
                r.raise_for_status()
                async for line in r.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    content = obj.get("message", {}).get("content")
                    if content:
                        yield content
                    if obj.get("done"):
                        return


import re

import config as _config

_PRIVATE_ON = re.compile(r"\b(go|going|switch to)\s+private\b|\bprivate mode\b", re.I)
_PRIVATE_OFF = re.compile(r"\b(go|going|switch to)\s+public\b|\bpublic mode\b", re.I)


def private_command(text):
    """True = enable private mode, False = disable, None = not a command."""
    if _PRIVATE_ON.search(text):
        return True
    if _PRIVATE_OFF.search(text):
        return False
    return None


_FORGET_RE = re.compile(r"\b(forget everything|start fresh|new conversation)\b", re.I)


def forget_command(text):
    """True = clear conversation history."""
    return bool(_FORGET_RE.search(text))


class Router:
    """Picks cloud or local. Cloud is the default; local is the safety net."""

    def __init__(self, cfg):
        self._cfg = cfg
        self._circuit_open_s = cfg.cloud.circuit_open_s
        self._opened_at = None
        self.private = _config.load_state().get(
            "private_mode", cfg.ui.private_mode)
        self._local = LocalClient(cfg)
        try:
            self._cloud = CloudClient(cfg)
        except CloudAuthError:
            self._cloud = None  # no credential: local is the only option

    def set_private(self, value):
        self.private = bool(value)
        _config.save_state({"private_mode": self.private})

    def trip(self, now):
        """Record a cloud failure; skip cloud entirely for circuit_open_s."""
        self._opened_at = now

    # ponytail: crude timestamp breaker, no half-open probing. Add exponential
    # backoff only if flapping is actually observed.
    def choose(self, now):
        if self._cloud is None or self.private:
            return "local"
        if self._opened_at is not None:
            if now - self._opened_at < self._circuit_open_s:
                return "local"
            self._opened_at = None
        return "cloud"

    def client(self, name):
        return self._cloud if name == "cloud" else self._local
