# Flames v1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A hotkey-triggered voice assistant on Ubuntu GNOME/X11 that answers out loud within ~3s, represented by a small draggable animated avatar permanently visible on screen.

**Architecture:** Two processes joined by one WebSocket. A Python asyncio daemon owns the whole pipeline (hotkey → mic → silence detection → STT → LLM routing → sentence chunking → TTS → playback) and holds the single state variable. An Electron overlay is a pure view: it renders a procedural SVG face from WebSocket events and never touches an LLM. Either process can restart without the other.

**Tech Stack:** Python 3.11+ (asyncio, tomllib, httpx, websockets, sounddevice, faster-whisper, pynput, numpy), piper-tts + espeak-ng fallback, ollama (local fallback model), Electron (overlay), PipeWire/`paplay` (audio out).

**Spec:** `docs/superpowers/specs/2026-08-17-flames-voice-overlay-design.md`

## Global Constraints

Every task's requirements implicitly include this section.

- **Python 3.11 or newer** — `tomllib` is used from the standard library. No `tomli` dependency.
- **X11 only.** `XDG_SESSION_TYPE` must be `x11`. Overlay transparency and click-through depend on it.
- **No GPU.** All local inference is CPU-bound. `qwen3:8b` is explicitly excluded from every interactive path (measured 4.6 tok/s, ~7s to first sentence). The local model is `qwen2.5:1.5b` (measured 20.5 tok/s).
- **No secrets in the repo.** The cloud credential is read from an environment variable whose *name* is stored in config. `config.toml` never contains a key. Add `state.json` and `.env` to `.gitignore`.
- **Cloud endpoint:** `https://maxai.knowmax.in/llm`, OpenAI-compatible, path `/chat/completions`. Measured reachable: 226ms connect, 475ms TTFB, `401 {"error":"Unauthorized"}` unauthenticated.
- **Audio formats are fixed and must not be resampled:** capture is 16 kHz mono `int16` (faster-whisper native); piper output is 22050 Hz mono `s16le`.
- **The daemon never exits on a component failure.** Every failure path in the spec's error table degrades to a fallback and emits an `error` or `route` event.
- **Tests are plain asserts** in a single `test_pipeline.py`, run as `python test_pipeline.py`. No pytest, no fixtures directory, no mocking framework.
- **Every deliberate shortcut with a known ceiling carries a `# ponytail:` comment** naming the ceiling and the upgrade path.

**Deliberate refinement over the spec's file list:** the spec listed `config.toml` without saying where its loader lives. This plan adds `daemon/config.py` (loader + runtime state persistence) rather than growing `main.py`. Twelve files, not eleven.

**Repository:** `/home/13843K/Desktop/mygitprojects/new` (already `git init`-ed, design doc committed at `aa79b24`). The directory name is incidental; nothing references the path.

---

## File Structure

| File | Responsibility |
|---|---|
| `daemon/config.py` | Load `config.toml` into dotted namespaces; read/write runtime state (avatar position, private mode) to `~/.config/flames/state.json` |
| `daemon/config.toml` | Every calibration knob. No secrets. |
| `daemon/llm.py` | SSE parsing, cloud client, local client, first-token guard, router + circuit breaker, private-mode commands |
| `daemon/tts.py` | Sentence chunker, piper synthesis, espeak fallback, pre-rendered filler wavs |
| `daemon/audio.py` | RMS metering, raw playback `Player` (killable, for barge-in), mic capture with silence detection |
| `daemon/stt.py` | faster-whisper wrapper |
| `daemon/main.py` | asyncio loop, state machine, WebSocket server, event emission, global hotkey, `--text` mode |
| `overlay/main.js` | Electron window: transparent, frameless, always-on-top, click-through, position persistence |
| `overlay/preload.js` | Context-isolated IPC bridge |
| `overlay/index.html` | SVG face markup + CSS state animations |
| `overlay/avatar.js` | WebSocket client, state class switching, level-driven CSS custom properties |
| `test_pipeline.py` | All asserts for the pure functions and the STT round-trip |

Split by responsibility, not layer. `audio.py` owns both directions of PCM because capture and playback share the RMS metering and the same fixed formats. `llm.py` owns routing because the router's only job is picking between the two clients defined beside it.

---

## Task 1: Skeleton, config, test harness

**Files:**
- Create: `daemon/config.py`, `daemon/config.toml`, `daemon/main.py`, `test_pipeline.py`, `.gitignore`, `requirements.txt`

**Interfaces:**
- Consumes: nothing
- Produces: `config.load_config(path=None) -> SimpleNamespace`, `config.load_state() -> dict`, `config.save_state(d: dict) -> None`, `main.emit(type_: str, **kw) -> Awaitable[None]`, and `test_pipeline.run()` which discovers every module-level `test_*` function

- [ ] **Step 1: Write the failing test**

Create `test_pipeline.py`:

```python
"""Flames test suite. Plain asserts, no framework. Run: python test_pipeline.py"""
import sys, traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "daemon"))


def test_config_loads_with_dotted_access():
    import config
    cfg = config.load_config()
    assert cfg.cloud.base_url == "https://maxai.knowmax.in/llm"
    assert cfg.local.model == "qwen2.5:1.5b"
    assert cfg.audio.silence_ms == 700
    assert isinstance(cfg.tts.min_chunk_chars, int)


def test_config_holds_no_secret():
    import config
    cfg = config.load_config()
    assert cfg.cloud.api_key_env == "FLAMES_CLOUD_KEY"
    assert not hasattr(cfg.cloud, "api_key"), "config.toml must never hold a key"


def test_state_roundtrip():
    import config
    config.save_state({"x": 42, "y": 7, "private_mode": True})
    assert config.load_state()["x"] == 42
    assert config.load_state()["private_mode"] is True


def run():
    tests = [(n, f) for n, f in sorted(globals().items())
             if n.startswith("test_") and callable(f)]
    failed = []
    for name, fn in tests:
        try:
            fn()
            print(f"  ok   {name}")
        except Exception:
            failed.append(name)
            print(f"  FAIL {name}")
            traceback.print_exc()
    print(f"\n{len(tests) - len(failed)}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(run())
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `ModuleNotFoundError: No module named 'config'`

- [ ] **Step 3: Write minimal implementation**

Create `daemon/config.toml`:

```toml
[cloud]
base_url = "https://maxai.knowmax.in/llm"
api_key_env = "FLAMES_CLOUD_KEY"   # name of the env var, never the key itself
model = ""                          # fill from GET /llm/models in Task 3
first_token_timeout_s = 2.5
circuit_open_s = 60

[local]
ollama_url = "http://localhost:11434"
model = "qwen2.5:1.5b"

[stt]
model = "base.en"
compute_type = "int8"

[tts]
voice = "en_US-amy-medium"
speed = 1.0
min_chunk_chars = 25
level_gain = 4.0

[audio]
silence_ms = 700
rms_threshold = 0.015
max_record_s = 30

[ui]
ws_port = 8765
hotkey = "<cmd>+<space>"
private_mode = false

[system]
prompt = "You are Flames, a terse desktop assistant. Answer in at most three short sentences. You are spoken aloud, so never use markdown, lists, or code blocks."
```

Create `daemon/config.py`:

```python
"""Config loading and runtime state persistence."""
import json
import tomllib
from pathlib import Path
from types import SimpleNamespace

STATE_PATH = Path.home() / ".config" / "flames" / "state.json"


def _ns(d):
    return SimpleNamespace(**{
        k: (_ns(v) if isinstance(v, dict) else v) for k, v in d.items()
    })


def load_config(path=None):
    p = Path(path) if path else Path(__file__).parent / "config.toml"
    return _ns(tomllib.loads(p.read_text()))


# ponytail: runtime state is a separate JSON file because tomllib is read-only.
# Rewriting config.toml would need a TOML writer dependency for two integers.
def load_state():
    try:
        return json.loads(STATE_PATH.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(d):
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    merged = load_state() | d
    STATE_PATH.write_text(json.dumps(merged, indent=2))
```

Create `daemon/main.py`:

```python
"""Flames daemon: state machine, event emission, pipeline orchestration."""
import asyncio
import json

STATE = "idle"
_CLIENTS = set()


async def emit(type_, **kw):
    """Broadcast one event. Task 13 replaces the print with a WS fan-out."""
    payload = json.dumps({"type": type_, **kw})
    if not _CLIENTS:
        print(f"[event] {payload}", flush=True)
    for ws in list(_CLIENTS):
        try:
            await ws.send(payload)
        except Exception:
            _CLIENTS.discard(ws)


async def set_state(value):
    global STATE
    if value != STATE:
        STATE = value
        await emit("state", value=value)


if __name__ == "__main__":
    asyncio.run(emit("state", value="idle"))
```

Create `requirements.txt`:

```
httpx>=0.27
websockets>=12
sounddevice>=0.4.6
faster-whisper>=1.0
piper-tts>=1.2
pynput>=1.7
```

Create `.gitignore`:

```
__pycache__/
*.pyc
.venv/
venv/
node_modules/
state.json
.env
voices/
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python test_pipeline.py`
Expected: `3/3 passed`

- [ ] **Step 5: Commit**

```bash
git add .gitignore requirements.txt daemon/ test_pipeline.py
git commit -m "feat: config loader, runtime state, event emitter, test harness"
```

---

## Task 2: SSE delta parser

**Files:**
- Create: `daemon/llm.py`
- Modify: `test_pipeline.py` (append tests)

**Interfaces:**
- Consumes: nothing
- Produces: `llm.DONE` (a unique sentinel object), `llm.sse_delta(line: str) -> str | None | DONE`

This is a pure function and the most fiddly part of cloud streaming, so it gets its own task and its own asserts before any network code exists.

- [ ] **Step 1: Write the failing test**

Append to `test_pipeline.py` (above `def run():`):

```python
def test_sse_delta_extracts_content():
    import llm
    line = 'data: {"choices":[{"delta":{"content":"Hello"}}]}'
    assert llm.sse_delta(line) == "Hello"


def test_sse_delta_recognises_done():
    import llm
    assert llm.sse_delta("data: [DONE]") is llm.DONE
    assert llm.sse_delta("data:[DONE]") is llm.DONE


def test_sse_delta_ignores_noise():
    import llm
    assert llm.sse_delta("") is None                      # keepalive blank
    assert llm.sse_delta("   ") is None
    assert llm.sse_delta(": ping") is None                # comment
    assert llm.sse_delta("event: message") is None        # non-data field
    assert llm.sse_delta("data: not json") is None        # malformed
    assert llm.sse_delta('data: {"choices":[]}') is None  # empty choices
    assert llm.sse_delta('data: {}') is None


def test_sse_delta_ignores_role_only_and_empty_deltas():
    import llm
    assert llm.sse_delta('data: {"choices":[{"delta":{"role":"assistant"}}]}') is None
    assert llm.sse_delta('data: {"choices":[{"delta":{"content":""}}]}') is None


def test_sse_delta_preserves_whitespace_content():
    import llm
    # A delta that is a single space is real content, not noise.
    assert llm.sse_delta('data: {"choices":[{"delta":{"content":" "}}]}') == " "
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `ModuleNotFoundError: No module named 'llm'`

- [ ] **Step 3: Write minimal implementation**

Create `daemon/llm.py`:

```python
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
```

Note on the last line: `content if content else None` collapses `""` to `None` (correct — an empty delta is noise) while `" "` is truthy and survives. Both are asserted.

- [ ] **Step 4: Run test to verify it passes**

Run: `python test_pipeline.py`
Expected: `8/8 passed`

- [ ] **Step 5: Commit**

```bash
git add daemon/llm.py test_pipeline.py
git commit -m "feat: SSE delta parser with DONE sentinel"
```

---

## Task 3: Cloud client + credential and model discovery

**Files:**
- Modify: `daemon/llm.py`, `daemon/config.toml`

**Interfaces:**
- Consumes: `llm.sse_delta`, `llm.DONE`, `config.load_config`
- Produces: `llm.CloudClient(cfg)` with `async def stream(messages) -> AsyncIterator[str]`; `llm.guard_first_token(agen, timeout) -> AsyncIterator[str]`; `llm.CloudAuthError`

- [ ] **Step 1: Resolve the credential and model name**

This is the one prerequisite from the spec. Export the key, then probe both auth schemes:

```bash
export FLAMES_CLOUD_KEY='<your key>'

# Try Bearer first — the 401 body is the oracle.
curl -s -o /dev/null -w 'bearer: %{http_code}\n' https://maxai.knowmax.in/llm/models \
  -H "Authorization: Bearer $FLAMES_CLOUD_KEY"
curl -s -o /dev/null -w 'x-api-key: %{http_code}\n' https://maxai.knowmax.in/llm/models \
  -H "x-api-key: $FLAMES_CLOUD_KEY"
```

Whichever returns `200`, list the models and write the id into `config.toml` under `[cloud] model`:

```bash
curl -s https://maxai.knowmax.in/llm/models \
  -H "Authorization: Bearer $FLAMES_CLOUD_KEY" | python3 -m json.tool
```

If `x-api-key` is the winning scheme, change `AUTH_HEADER` in the code below from
`"Authorization"` / `f"Bearer {key}"` to `"x-api-key"` / `key`.

- [ ] **Step 2: Measure cloud throughput and check the reversal condition**

The spec defines a reversal condition: if cloud first-token latency exceeds ~1.5s, cloud must
not be the default path. Measure it before building on the assumption:

```bash
python3 - <<'PY'
import json, os, time, urllib.request
key = os.environ["FLAMES_CLOUD_KEY"]
body = json.dumps({
    "model": "<model id from step 1>",
    "messages": [{"role": "user", "content": "Reply in one short sentence: what is a mutex?"}],
    "stream": True,
}).encode()
req = urllib.request.Request(
    "https://maxai.knowmax.in/llm/chat/completions", data=body,
    headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
t0 = time.monotonic(); first = None; n = 0
with urllib.request.urlopen(req, timeout=30) as r:
    for raw in r:
        line = raw.decode(errors="replace").strip()
        if not line.startswith("data:") or line.endswith("[DONE]"):
            continue
        if first is None:
            first = time.monotonic() - t0
        n += 1
print(f"first token {first:.2f}s | {n} chunks in {time.monotonic()-t0:.2f}s")
PY
```

Record the number in the commit message. **If first token > 1.5s**, apply the spec's reversal:
set `[cloud] first_token_timeout_s` accordingly and in Task 5 invert `Router.choose` so local
is the default and cloud is used only for router-flagged hard questions. The interfaces do not
change either way — only the predicate.

- [ ] **Step 3: Write the failing test**

Append to `test_pipeline.py`:

```python
def test_guard_first_token_passes_through():
    import asyncio, llm

    async def gen():
        for c in ["a", "b", "c"]:
            yield c

    async def go():
        return [x async for x in llm.guard_first_token(gen(), 1.0)]

    assert asyncio.run(go()) == ["a", "b", "c"]


def test_guard_first_token_times_out_before_first_chunk():
    import asyncio, llm

    async def slow():
        await asyncio.sleep(5)
        yield "too late"

    async def go():
        return [x async for x in llm.guard_first_token(slow(), 0.05)]

    try:
        asyncio.run(go())
    except asyncio.TimeoutError:
        return
    assert False, "expected TimeoutError"


def test_guard_first_token_does_not_time_out_slow_tail():
    """Only the FIRST token is deadlined; a slow second token must not abort."""
    import asyncio, llm

    async def slow_tail():
        yield "fast"
        await asyncio.sleep(0.2)
        yield "slow"

    async def go():
        return [x async for x in llm.guard_first_token(slow_tail(), 0.05)]

    assert asyncio.run(go()) == ["fast", "slow"]


def test_cloud_client_requires_credential():
    import os, llm, config
    cfg = config.load_config()
    saved = os.environ.pop(cfg.cloud.api_key_env, None)
    try:
        try:
            llm.CloudClient(cfg)
        except llm.CloudAuthError:
            return
        assert False, "expected CloudAuthError when env var is absent"
    finally:
        if saved is not None:
            os.environ[cfg.cloud.api_key_env] = saved
```

- [ ] **Step 4: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `AttributeError: module 'llm' has no attribute 'guard_first_token'`

- [ ] **Step 5: Write minimal implementation**

Append to `daemon/llm.py`:

```python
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
        self._url = cfg.cloud.base_url.rstrip("/") + "/chat/completions"
        self._model = cfg.cloud.model
        # If step 1 showed x-api-key wins, this becomes {"x-api-key": key}.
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
```

- [ ] **Step 6: Run test to verify it passes**

Run: `python test_pipeline.py`
Expected: `12/12 passed`

- [ ] **Step 7: Verify against the real endpoint**

```bash
python3 -c "
import asyncio, sys; sys.path.insert(0,'daemon')
import config, llm
cfg = config.load_config()
async def go():
    async for d in llm.CloudClient(cfg).stream(
            [{'role':'user','content':'Say hello in five words.'}]):
        print(d, end='', flush=True)
    print()
asyncio.run(go())
"
```

Expected: a streamed sentence. If `401`, revisit the auth header from step 1.

- [ ] **Step 8: Commit**

```bash
git add daemon/llm.py daemon/config.toml test_pipeline.py
git commit -m "feat: cloud LLM client with first-token deadline

Measured cloud first token: <N>s (reversal threshold 1.5s)."
```

---

## Task 4: Local fallback client

**Files:**
- Modify: `daemon/llm.py`, `test_pipeline.py`

**Interfaces:**
- Consumes: `config.load_config`
- Produces: `llm.LocalClient(cfg)` with `async def stream(messages) -> AsyncIterator[str]` and `.name == "local"` — the same interface as `CloudClient`, which is what makes the router trivial

ollama streams NDJSON, not SSE, so it needs its own line handling.

- [ ] **Step 1: Write the failing test**

Append to `test_pipeline.py`:

```python
def test_local_client_matches_cloud_interface():
    import inspect, llm, config
    cfg = config.load_config()
    local = llm.LocalClient(cfg)
    assert local.name == "local"
    assert inspect.isasyncgenfunction(local.stream)


def test_local_client_streams_from_ollama():
    """Integration: requires `ollama serve` and qwen2.5:1.5b pulled."""
    import asyncio, llm, config

    async def go():
        out = []
        async for d in llm.LocalClient(config.load_config()).stream(
                [{"role": "user", "content": "Say the single word: ready"}]):
            out.append(d)
        return "".join(out)

    text = asyncio.run(go())
    assert text.strip(), "local model produced no text"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `AttributeError: module 'llm' has no attribute 'LocalClient'`

- [ ] **Step 3: Write minimal implementation**

Append to `daemon/llm.py`:

```python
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
```

- [ ] **Step 4: Run test to verify it passes**

Run: `ollama serve &` (if not already running), then `python test_pipeline.py`
Expected: `14/14 passed`

- [ ] **Step 5: Commit**

```bash
git add daemon/llm.py test_pipeline.py
git commit -m "feat: local ollama fallback client behind shared stream interface"
```

---

## Task 5: Router, circuit breaker, private mode

**Files:**
- Modify: `daemon/llm.py`, `test_pipeline.py`

**Interfaces:**
- Consumes: `llm.CloudClient`, `llm.LocalClient`, `config.load_state`, `config.save_state`
- Produces: `llm.Router(cfg)` with `.choose(now: float) -> str`, `.trip(now: float) -> None`, `.private: bool`, `.set_private(v: bool) -> None`; `llm.private_command(text: str) -> bool | None`

`choose` takes `now` as a parameter rather than calling the clock itself. That is what makes the circuit breaker testable without patching time or sleeping.

- [ ] **Step 1: Write the failing test**

Append to `test_pipeline.py`:

```python
def test_router_defaults_to_cloud():
    import llm, config
    r = llm.Router(config.load_config())
    r.set_private(False)
    assert r.choose(now=1000.0) == "cloud"


def test_router_private_mode_forces_local():
    import llm, config
    r = llm.Router(config.load_config())
    r.set_private(True)
    assert r.choose(now=1000.0) == "local"
    r.set_private(False)
    assert r.choose(now=1000.0) == "cloud"


def test_router_open_circuit_forces_local_then_recovers():
    import llm, config
    cfg = config.load_config()
    r = llm.Router(cfg)
    r.set_private(False)
    r.trip(now=1000.0)
    assert r.choose(now=1000.0) == "local"
    assert r.choose(now=1000.0 + cfg.cloud.circuit_open_s - 1) == "local"
    assert r.choose(now=1000.0 + cfg.cloud.circuit_open_s + 1) == "cloud"


def test_router_local_only_when_cloud_unavailable():
    """No credential means the router must never choose cloud."""
    import os, llm, config
    cfg = config.load_config()
    saved = os.environ.pop(cfg.cloud.api_key_env, None)
    try:
        r = llm.Router(cfg)
        r.set_private(False)
        assert r.choose(now=1000.0) == "local"
        assert r.client("local").name == "local"
    finally:
        if saved is not None:
            os.environ[cfg.cloud.api_key_env] = saved


def test_private_command_detection():
    import llm
    assert llm.private_command("go private") is True
    assert llm.private_command("Flames, private mode please") is True
    assert llm.private_command("go public") is False
    assert llm.private_command("public mode") is False
    assert llm.private_command("what is a private method in python") is None
    assert llm.private_command("explain public key crypto") is None
```

Note the last two asserts: `private` and `public` appear constantly in ordinary programming
questions, so the patterns must be anchored phrases, not bare words.

- [ ] **Step 2: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `AttributeError: module 'llm' has no attribute 'Router'`

- [ ] **Step 3: Write minimal implementation**

Append to `daemon/llm.py`:

```python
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
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python test_pipeline.py`
Expected: `19/19 passed`

- [ ] **Step 5: Commit**

```bash
git add daemon/llm.py test_pipeline.py
git commit -m "feat: router with circuit breaker and private mode

choose() takes `now` as a parameter so the breaker is testable
without patching the clock or sleeping."
```

---

## Task 6: M1 — `--text` round trip

**Files:**
- Modify: `daemon/main.py`

**Interfaces:**
- Consumes: `llm.Router`, `llm.guard_first_token`, `llm.private_command`, `main.emit`, `main.set_state`
- Produces: `main.respond(text: str) -> Awaitable[str]` — runs the full routing + fallback + streaming path and returns the complete reply

**This is the most valuable task in the plan.** Every later milestone is debugged through
`--text`, because speaking each of several hundred test inputs aloud is not viable.

- [ ] **Step 1: Write the failing test**

Append to `test_pipeline.py`:

```python
def test_respond_returns_text_and_emits_route():
    """Integration: exercises routing, streaming, and the reply accumulator."""
    import asyncio, main
    events = []
    main.emit = lambda type_, **kw: events.append((type_, kw)) or _noop()
    reply = asyncio.run(main.respond("Say the single word: ready"))
    assert reply.strip(), "respond() produced no text"
    assert any(t == "route" for t, _ in events), "no route event emitted"


def _noop():
    async def _n():
        return None
    return _n()


def test_respond_handles_private_command_without_llm():
    import asyncio, main
    main.emit = lambda type_, **kw: _noop()
    reply = asyncio.run(main.respond("go private"))
    assert "private" in reply.lower()
    assert main.ROUTER.private is True
    asyncio.run(main.respond("go public"))
    assert main.ROUTER.private is False
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `AttributeError: module 'main' has no attribute 'respond'`

- [ ] **Step 3: Write minimal implementation**

Replace the contents of `daemon/main.py`:

```python
"""Flames daemon: state machine, event emission, pipeline orchestration."""
import argparse
import asyncio
import json
import sys
import time

import config
import llm

CFG = config.load_config()
ROUTER = llm.Router(CFG)
STATE = "idle"
_CLIENTS = set()


async def emit(type_, **kw):
    """Broadcast one event. Task 13 attaches real WebSocket clients."""
    payload = json.dumps({"type": type_, **kw})
    if not _CLIENTS:
        print(f"[event] {payload}", flush=True)
    for ws in list(_CLIENTS):
        try:
            await ws.send(payload)
        except Exception:
            _CLIENTS.discard(ws)


async def set_state(value):
    global STATE
    if value != STATE:
        STATE = value
        await emit("state", value=value)


async def _stream_with_fallback(messages):
    """Yield reply deltas, falling back from cloud to local on any failure.

    Emits exactly one `route` event naming the path that actually produced text.
    """
    choice = ROUTER.choose(time.monotonic())
    if choice == "cloud":
        try:
            agen = ROUTER.client("cloud").stream(messages)
            guarded = llm.guard_first_token(
                agen, CFG.cloud.first_token_timeout_s)
            first = await guarded.__anext__()
            await emit("route", via="cloud")
            yield first
            async for delta in guarded:
                yield delta
            return
        except (asyncio.TimeoutError, StopAsyncIteration, Exception) as exc:
            ROUTER.trip(time.monotonic())
            await emit("error", message=f"cloud unavailable: {type(exc).__name__}")
    await emit("route", via="local")
    try:
        async for delta in ROUTER.client("local").stream(messages):
            yield delta
    except Exception as exc:
        await emit("error", message="backend's not running")
        raise


async def respond(text):
    """Full text->text path. Returns the complete reply."""
    cmd = llm.private_command(text)
    if cmd is not None:
        ROUTER.set_private(cmd)
        reply = ("Private mode on. Staying local."
                 if cmd else "Private mode off. Using the cloud again.")
        await emit("reply", delta=reply)
        return reply

    await set_state("thinking")
    messages = [{"role": "system", "content": CFG.system.prompt},
                {"role": "user", "content": text}]
    parts = []
    try:
        async for delta in _stream_with_fallback(messages):
            parts.append(delta)
            await emit("reply", delta=delta)
    except Exception:
        await set_state("error")
        return ""
    await set_state("idle")
    return "".join(parts)


async def text_loop():
    print("flames --text ready. Type a message, Ctrl-D to quit.", flush=True)
    loop = asyncio.get_running_loop()
    while True:
        line = await loop.run_in_executor(None, sys.stdin.readline)
        if not line:
            return
        line = line.strip()
        if not line:
            continue
        reply = await respond(line)
        print(f"\nflames> {reply}\n", flush=True)


def main():
    ap = argparse.ArgumentParser(prog="flames")
    ap.add_argument("--text", action="store_true",
                    help="read stdin instead of the microphone")
    args = ap.parse_args()
    if args.text:
        asyncio.run(text_loop())
    else:
        print("voice mode arrives in Task 12; use --text for now")


if __name__ == "__main__":
    main()
```

Note the `except (...)` tuple ending in `Exception`: it is redundant but deliberate as
documentation of the three failure shapes that matter — timeout, an immediately-empty stream,
and any HTTP/transport error. All three trip the breaker identically.

- [ ] **Step 4: Run test to verify it passes**

Run: `python test_pipeline.py`
Expected: `21/21 passed`

- [ ] **Step 5: Verify the fallback manually**

```bash
export FLAMES_CLOUD_KEY='<key>'
python daemon/main.py --text
# type: what is a mutex?          -> expect route via=cloud
# type: go private                -> expect "Private mode on"
# type: what is a mutex?          -> expect route via=local
# type: go public
```

Then break the network and confirm degradation, not failure:

```bash
# In another shell, point base_url at a dead port to simulate an outage:
sed -i 's|https://maxai.knowmax.in/llm|http://127.0.0.1:9|' daemon/config.toml
python daemon/main.py --text   # expect an error event then route via=local, still answers
git checkout daemon/config.toml
```

- [ ] **Step 6: Commit**

```bash
git add daemon/main.py test_pipeline.py
git commit -m "feat(M1): text round-trip with cloud->local fallback

Verified: cloud path, private-mode pinning, and dead-endpoint
degradation all answer without the daemon exiting."
```

---

## Task 7: Sentence chunker

**Files:**
- Modify: `daemon/tts.py` (create), `test_pipeline.py`

**Interfaces:**
- Consumes: nothing
- Produces: `tts.Chunker(min_chars: int = 25)` with `.feed(text: str) -> Iterator[str]` and `.flush() -> str`

This is the one genuinely bug-prone pure function in the project, and it is what lets speech
start before generation finishes. It gets exhaustive asserts.

- [ ] **Step 1: Write the failing test**

Append to `test_pipeline.py`:

```python
def test_chunker_splits_on_sentence_end():
    import tts
    c = tts.Chunker(min_chars=0)
    out = list(c.feed("One. Two! Three? "))
    assert out == ["One.", "Two!", "Three?"], out


def test_chunker_does_not_split_abbreviations():
    import tts
    c = tts.Chunker(min_chars=0)
    out = list(c.feed("Dr. Smith went home. Next."))
    assert out == ["Dr. Smith went home."], out
    assert c.flush() == "Next."


def test_chunker_does_not_split_decimals():
    import tts
    c = tts.Chunker(min_chars=0)
    assert list(c.feed("3.14 is pi.")) == []
    assert c.flush() == "3.14 is pi."


def test_chunker_does_not_split_ellipsis():
    import tts
    c = tts.Chunker(min_chars=0)
    out = list(c.feed("Wait... let me think. Done."))
    assert out == ["Wait... let me think."], out


def test_chunker_respects_min_chars():
    import tts
    c = tts.Chunker(min_chars=25)
    # "Hi." is far too short to speak on its own; it must accumulate.
    assert list(c.feed("Hi. ")) == []
    out = list(c.feed("That is a long enough sentence now. "))
    assert out == ["Hi. That is a long enough sentence now."], out


def test_chunker_handles_token_by_token_feeding():
    """Deltas arrive one token at a time, sometimes splitting mid-sentence."""
    import tts
    c = tts.Chunker(min_chars=0)
    got = []
    for tok in ["The", " cat", " sat", ".", " The", " end", "."]:
        got.extend(c.feed(tok))
    got.append(c.flush())
    assert got == ["The cat sat.", "The end."], got


def test_chunker_flush_is_idempotent_and_empties():
    import tts
    c = tts.Chunker(min_chars=0)
    list(c.feed("Leftover"))
    assert c.flush() == "Leftover"
    assert c.flush() == ""
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `ModuleNotFoundError: No module named 'tts'`

- [ ] **Step 3: Write minimal implementation**

Create `daemon/tts.py`:

```python
"""Sentence chunking and speech synthesis."""

ABBREVIATIONS = {
    "dr", "mr", "mrs", "ms", "prof", "sr", "jr", "st",
    "vs", "etc", "eg", "ie", "e.g", "i.e", "approx", "fig", "no",
}
TERMINATORS = ".!?"


class Chunker:
    """Accumulates streamed text and yields speakable sentences.

    A sentence ends at a terminator followed by whitespace, unless the
    terminator belongs to an abbreviation, a decimal, or an ellipsis.
    Chunks shorter than `min_chars` keep accumulating so speech is not choppy.
    """

    def __init__(self, min_chars=25):
        self.min_chars = min_chars
        self._buf = ""

    def feed(self, text):
        self._buf += text
        while True:
            cut = self._boundary()
            if cut is None:
                return
            chunk = self._buf[:cut].strip()
            self._buf = self._buf[cut:].lstrip()
            if chunk:
                yield chunk

    def flush(self):
        chunk, self._buf = self._buf.strip(), ""
        return chunk

    def _boundary(self):
        """Index to cut at, or None if no complete sentence is buffered yet."""
        for i, ch in enumerate(self._buf):
            if ch not in TERMINATORS:
                continue
            # Without a following character we cannot tell "pi." from "3.14".
            if i + 1 >= len(self._buf):
                return None
            if not self._buf[i + 1].isspace():
                continue          # decimals and mid-word dots land here
            if i + 1 < self.min_chars:
                continue          # too short to speak alone
            if self._is_false_stop(i):
                continue
            return i + 1
        return None

    def _is_false_stop(self, i):
        if self._buf[i] != ".":
            return False
        if self._buf[i - 1:i + 1] == ".." or self._buf[i + 1:i + 2] == ".":
            return True           # ellipsis
        j = i - 1
        while j >= 0 and (self._buf[j].isalnum() or self._buf[j] == "."):
            j -= 1
        word = self._buf[j + 1:i].lower().rstrip(".")
        return word in ABBREVIATIONS
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python test_pipeline.py`
Expected: `28/28 passed`

- [ ] **Step 5: Commit**

```bash
git add daemon/tts.py test_pipeline.py
git commit -m "feat: streaming sentence chunker

Handles abbreviations, decimals, ellipses, token-by-token feeding,
and a minimum chunk length so speech is not choppy."
```

---

## Task 8: Playback with RMS metering and barge-in

**Files:**
- Create: `daemon/audio.py`
- Modify: `test_pipeline.py`

**Interfaces:**
- Consumes: `config.load_config`
- Produces: `audio.rms_s16le(b: bytes, gain: float = 4.0) -> float`; `audio.Player(rate: int = 22050)` with `async def feed(b: bytes)`, `async def close()`, `def kill()`

Piping piper's PCM through Python rather than shelling out is what buys real lip-sync: each
chunk is RMS-measured on its way to the speaker. `kill()` is what makes barge-in possible.

- [ ] **Step 1: Write the failing test**

Append to `test_pipeline.py`:

```python
def test_rms_of_silence_is_zero():
    import audio
    assert audio.rms_s16le(b"\x00" * 1024) == 0.0


def test_rms_of_full_scale_is_clamped_to_one():
    import audio, struct
    loud = struct.pack("<512h", *([32767, -32767] * 256))
    assert audio.rms_s16le(loud) == 1.0


def test_rms_is_monotonic_in_amplitude():
    import audio, struct
    quiet = struct.pack("<512h", *([1000, -1000] * 256))
    louder = struct.pack("<512h", *([4000, -4000] * 256))
    assert 0.0 < audio.rms_s16le(quiet) < audio.rms_s16le(louder) <= 1.0


def test_rms_handles_odd_length_and_empty_buffers():
    import audio
    assert audio.rms_s16le(b"") == 0.0
    assert audio.rms_s16le(b"\x01") == 0.0          # half a sample
    assert audio.rms_s16le(b"\x00\x00\x01") == 0.0  # trailing odd byte ignored
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `ModuleNotFoundError: No module named 'audio'`

- [ ] **Step 3: Write minimal implementation**

Create `daemon/audio.py`:

```python
"""PCM capture, playback, and level metering.

Formats are fixed by the pipeline and must not be resampled:
capture is 16 kHz mono int16, piper output is 22050 Hz mono s16le.
"""
import asyncio
import contextlib

import numpy as np

CAPTURE_RATE = 16000
PLAYBACK_RATE = 22050


def rms_s16le(b, gain=4.0):
    """Normalised 0.0-1.0 loudness of a little-endian int16 buffer.

    `gain` is a calibration knob: raw speech RMS sits well below full scale,
    so the animation needs it scaled up to be visible.
    """
    usable = len(b) // 2 * 2
    if usable == 0:
        return 0.0
    samples = np.frombuffer(b[:usable], dtype="<i2").astype(np.float32)
    level = float(np.sqrt(np.mean(samples * samples)) / 32768.0 * gain)
    return min(1.0, max(0.0, level))


class Player:
    """Streams raw PCM to paplay. Killable mid-sentence for barge-in."""

    def __init__(self, rate=PLAYBACK_RATE):
        self._rate = rate
        self._proc = None

    async def _ensure(self):
        if self._proc is None:
            self._proc = await asyncio.create_subprocess_exec(
                "paplay", "--raw", f"--rate={self._rate}",
                "--channels=1", "--format=s16le",
                stdin=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        return self._proc

    async def feed(self, b):
        proc = await self._ensure()
        if proc.returncode is not None:
            return
        try:
            proc.stdin.write(b)
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass  # killed mid-sentence by barge-in; not an error

    async def close(self):
        if self._proc is None:
            return
        with contextlib.suppress(Exception):
            self._proc.stdin.close()
            await self._proc.wait()
        self._proc = None

    def kill(self):
        """Immediate stop. Safe to call when nothing is playing."""
        if self._proc is not None and self._proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self._proc.kill()
        self._proc = None
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python test_pipeline.py`
Expected: `32/32 passed`

- [ ] **Step 5: Verify audible playback**

```bash
python3 -c "
import asyncio, math, struct, sys; sys.path.insert(0,'daemon')
import audio
async def go():
    p = audio.Player()
    for i in range(0, 22050):  # 1s of 440Hz
        pass
    tone = b''.join(struct.pack('<h', int(12000*math.sin(2*math.pi*440*t/22050)))
                    for t in range(22050))
    for i in range(0, len(tone), 4096):
        chunk = tone[i:i+4096]
        print(f'{audio.rms_s16le(chunk):.3f}', end=' ')
    await p.feed(tone); await p.close()
    print()
asyncio.run(go())
"
```

Expected: a 1-second 440 Hz beep, and printed RMS values around `0.9`–`1.0`.

- [ ] **Step 6: Commit**

```bash
git add daemon/audio.py test_pipeline.py
git commit -m "feat: killable PCM player with RMS metering for lip-sync"
```

---

## Task 9: M2 — piper synthesis, espeak fallback, barge-in

**Files:**
- Modify: `daemon/tts.py`, `daemon/main.py`, `test_pipeline.py`, `README.md` (create)

**Interfaces:**
- Consumes: `audio.Player`, `audio.rms_s16le`, `tts.Chunker`, `config.load_config`
- Produces: `tts.voice_path(cfg) -> Path`; `async tts.speak(text, cfg, on_level) -> None`; `tts.stop_speaking() -> None`; `async tts.ensure_filler(cfg) -> Path`; `async tts.play_filler(cfg) -> None`; `main.speak_reply(...)`

- [ ] **Step 1: Install piper and a voice**

```bash
pip install -r requirements.txt
mkdir -p voices
python -m piper.download_voices en_US-amy-medium --data-dir voices
ls voices/   # expect en_US-amy-medium.onnx and .onnx.json
```

If `download_voices` is unavailable in the installed piper version, fetch directly:

```bash
BASE=https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/amy/medium
curl -fL -o voices/en_US-amy-medium.onnx      "$BASE/en_US-amy-medium.onnx"
curl -fL -o voices/en_US-amy-medium.onnx.json "$BASE/en_US-amy-medium.onnx.json"
```

Confirm it speaks:

```bash
echo "Flames online." | piper -m voices/en_US-amy-medium.onnx --output-raw \
  | paplay --raw --rate=22050 --channels=1 --format=s16le
```

- [ ] **Step 2: Write the failing test**

Append to `test_pipeline.py`:

```python
def test_voice_path_resolves_to_an_existing_model():
    import tts, config
    p = tts.voice_path(config.load_config())
    assert p.exists(), f"missing voice model at {p} (see Task 9 step 1)"


def test_speak_reports_nonzero_levels():
    """Integration: piper must produce audible PCM and metered levels."""
    import asyncio, tts, config
    levels = []

    async def on_level(v):
        levels.append(v)

    asyncio.run(tts.speak("Flames online.", config.load_config(), on_level))
    assert levels, "no level callbacks fired"
    assert max(levels) > 0.01, f"synthesis produced silence: max={max(levels)}"


def test_stop_speaking_is_safe_when_idle():
    import tts
    tts.stop_speaking()
    tts.stop_speaking()  # idempotent; must not raise


def test_espeak_fallback_produces_levels():
    """If piper is missing at runtime, espeak-ng must still speak."""
    import asyncio, tts, config
    levels = []

    async def on_level(v):
        levels.append(v)

    cfg = config.load_config()
    saved = tts.PIPER_BIN
    tts.PIPER_BIN = "definitely-not-a-real-binary"
    try:
        asyncio.run(tts.speak("Fallback check.", cfg, on_level))
    finally:
        tts.PIPER_BIN = saved
    assert levels and max(levels) > 0.0, "espeak fallback produced nothing"
```

- [ ] **Step 3: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `AttributeError: module 'tts' has no attribute 'voice_path'`

- [ ] **Step 4: Write minimal implementation**

Append to `daemon/tts.py`:

```python
import asyncio
import contextlib
from pathlib import Path

import audio

PIPER_BIN = "piper"
VOICES_DIR = Path(__file__).resolve().parent.parent / "voices"
FILLER_TEXT = "Let me think on that."

_PLAYER = None


def voice_path(cfg):
    return VOICES_DIR / f"{cfg.tts.voice}.onnx"


def stop_speaking():
    """Barge-in: kill playback immediately. Safe when nothing is playing."""
    global _PLAYER
    if _PLAYER is not None:
        _PLAYER.kill()
        _PLAYER = None


async def _synth_proc(text, cfg):
    """Start a synthesis subprocess, preferring piper, falling back to espeak.

    Returns (process, sample_rate).
    """
    try:
        proc = await asyncio.create_subprocess_exec(
            PIPER_BIN, "-m", str(voice_path(cfg)),
            "--length-scale", str(round(1.0 / max(cfg.tts.speed, 0.1), 3)),
            "--output-raw",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        return proc, audio.PLAYBACK_RATE
    except (FileNotFoundError, OSError):
        # ponytail: espeak-ng ships with the OS, so the fallback costs nothing.
        # It sounds robotic; that is the point of it being a fallback.
        proc = await asyncio.create_subprocess_exec(
            "espeak-ng", "--stdout", "-s", "170",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        return proc, 22050


async def speak(text, cfg, on_level):
    """Synthesize `text` and play it, calling `on_level(rms)` per chunk."""
    global _PLAYER
    if not text.strip():
        return
    proc, rate = await _synth_proc(text, cfg)
    _PLAYER = audio.Player(rate)
    player = _PLAYER
    try:
        proc.stdin.write(text.encode())
        await proc.stdin.drain()
        proc.stdin.close()
        skipped_header = False
        while True:
            chunk = await proc.stdout.read(4096)
            if not chunk:
                break
            if not skipped_header and chunk[:4] == b"RIFF":
                chunk = chunk[44:]   # espeak --stdout emits a WAV header
            skipped_header = True
            await player.feed(chunk)
            await on_level(audio.rms_s16le(chunk, cfg.tts.level_gain))
        await player.close()
        await on_level(0.0)
    finally:
        with contextlib.suppress(ProcessLookupError):
            if proc.returncode is None:
                proc.kill()
        if _PLAYER is player:
            _PLAYER = None


async def ensure_filler(cfg):
    """Pre-render the 'thinking' line once so a slow route starts at 0ms."""
    out = VOICES_DIR / "filler.raw"
    if out.exists() and out.stat().st_size > 0:
        return out
    proc, _ = await _synth_proc(FILLER_TEXT, cfg)
    proc.stdin.write(FILLER_TEXT.encode())
    await proc.stdin.drain()
    proc.stdin.close()
    data = await proc.stdout.read()
    await proc.wait()
    if data[:4] == b"RIFF":
        data = data[44:]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    return out


async def play_filler(cfg):
    global _PLAYER
    path = await ensure_filler(cfg)
    _PLAYER = audio.Player(audio.PLAYBACK_RATE)
    await _PLAYER.feed(path.read_bytes())
    await _PLAYER.close()
    _PLAYER = None
```

Now wire chunked speech into `respond`. In `daemon/main.py`, add the import and replace
`respond`:

```python
import tts
```

```python
async def speak_reply(deltas):
    """Consume reply deltas, speaking each sentence as soon as it completes."""
    chunker = tts.Chunker(CFG.tts.min_chunk_chars)
    parts = []

    async def on_level(v):
        await emit("level", rms=v)

    async for delta in deltas:
        parts.append(delta)
        await emit("reply", delta=delta)
        for sentence in chunker.feed(delta):
            await set_state("speaking")
            await tts.speak(sentence, CFG, on_level)
    tail = chunker.flush()
    if tail:
        await set_state("speaking")
        await tts.speak(tail, CFG, on_level)
    return "".join(parts)


async def respond(text, speak_aloud=True):
    """Full text->text (and optionally ->speech) path. Returns the reply."""
    tts.stop_speaking()

    cmd = llm.private_command(text)
    if cmd is not None:
        ROUTER.set_private(cmd)
        reply = ("Private mode on. Staying local."
                 if cmd else "Private mode off. Using the cloud again.")
        await emit("reply", delta=reply)
        if speak_aloud:
            await set_state("speaking")
            await tts.speak(reply, CFG, lambda v: emit("level", rms=v))
        await set_state("idle")
        return reply

    await set_state("thinking")
    messages = [{"role": "system", "content": CFG.system.prompt},
                {"role": "user", "content": text}]
    try:
        deltas = _stream_with_fallback(messages)
        if speak_aloud:
            reply = await speak_reply(deltas)
        else:
            reply = "".join([d async for d in deltas])
    except Exception:
        await set_state("error")
        return ""
    await set_state("idle")
    return reply
```

Update `text_loop` to pass `speak_aloud=True` (the default) and add a `--silent` flag to
`main()` for fast iteration:

```python
    ap.add_argument("--silent", action="store_true",
                    help="skip TTS (fast iteration on the LLM path)")
```

```python
    if args.text:
        asyncio.run(text_loop(speak_aloud=not args.silent))
```

```python
async def text_loop(speak_aloud=True):
    print("flames --text ready. Type a message, Ctrl-D to quit.", flush=True)
    loop = asyncio.get_running_loop()
    while True:
        line = await loop.run_in_executor(None, sys.stdin.readline)
        if not line:
            return
        line = line.strip()
        if not line:
            continue
        reply = await respond(line, speak_aloud=speak_aloud)
        print(f"\nflames> {reply}\n", flush=True)
```

Existing tests call `respond(text)` — they must now pass `speak_aloud=False`. Update
`test_respond_returns_text_and_emits_route` and
`test_respond_handles_private_command_without_llm` accordingly:

```python
    reply = asyncio.run(main.respond("Say the single word: ready", speak_aloud=False))
```

- [ ] **Step 5: Run test to verify it passes**

Run: `python test_pipeline.py`
Expected: `36/36 passed` (you will hear "Flames online." and "Fallback check." aloud)

- [ ] **Step 6: Verify streaming speech and barge-in end to end**

```bash
python daemon/main.py --text
# type: explain what a mutex is and why it matters
#   -> speech must START before generation finishes (first sentence audible early)
# while it is speaking, press Ctrl-C once
#   -> audio must stop immediately, not finish the sentence
```

- [ ] **Step 7: Write the README**

Create `README.md`:

```markdown
# Flames

A local-first voice assistant for Ubuntu GNOME/X11 with an animated desktop avatar.

## Requirements

- Ubuntu with GNOME on **X11** (`echo $XDG_SESSION_TYPE` must print `x11`)
- Python 3.11+
- `ollama` running with `qwen2.5:1.5b` pulled (offline fallback)
- PipeWire with `paplay` available
- Node 18+ (overlay only)

## Setup

    python -m venv .venv && source .venv/bin/activate
    pip install -r requirements.txt
    python -m piper.download_voices en_US-amy-medium --data-dir voices
    ollama pull qwen2.5:1.5b
    export FLAMES_CLOUD_KEY='<your key>'

## Run

    python daemon/main.py --text            # type instead of speaking
    python daemon/main.py --text --silent   # no TTS, fastest iteration
    python daemon/main.py                   # voice mode
    cd overlay && npm install && npm start  # avatar

## Tests

    python test_pipeline.py

## Notes

- **Electron transparency on X11** may need `--enable-transparent-visuals`; it is already
  passed in `overlay/main.js`. Window creation is also delayed ~200ms after `ready`, which is
  a known Electron/Linux requirement for transparent windows.
- **Private mode** pins all inference to the local model. Toggle in `config.toml`, or say
  "go private" / "go public".
- **Calibration:** `silence_ms`, `rms_threshold`, and `tts.level_gain` in `daemon/config.toml`
  depend on your microphone and room. Expect to tune them once.
```

- [ ] **Step 8: Commit**

```bash
git add daemon/tts.py daemon/main.py test_pipeline.py README.md
git commit -m "feat(M2): streamed piper speech, espeak fallback, barge-in

Speech starts on the first completed sentence rather than waiting for
generation to finish. stop_speaking() kills playback mid-sentence."
```

---

## Task 10: Microphone capture with silence detection

**Files:**
- Modify: `daemon/audio.py`, `test_pipeline.py`

**Interfaces:**
- Consumes: `audio.rms_s16le`, `config.load_config`
- Produces: `audio.record(cfg, on_level) -> Awaitable[bytes]` returning 16 kHz mono int16 PCM; `audio.BLOCK_MS = 100`

Capture runs in a worker thread (sounddevice's callback is not asyncio-aware) and marshals
level updates back onto the event loop with `call_soon_threadsafe`.

- [ ] **Step 1: Write the failing test**

Append to `test_pipeline.py`:

```python
def test_silence_detector_stops_after_trailing_silence():
    """Pure logic check on the detector, no microphone involved."""
    import audio
    d = audio.SilenceDetector(rms_threshold=0.02, silence_ms=300,
                              max_record_s=30, block_ms=100)
    assert d.update(0.001) is False   # leading silence: not started, keep waiting
    assert d.update(0.001) is False
    assert d.update(0.5) is False     # speech begins
    assert d.update(0.5) is False
    assert d.update(0.001) is False   # 100ms of silence
    assert d.update(0.001) is False   # 200ms
    assert d.update(0.001) is True    # 300ms -> done


def test_silence_detector_resets_on_resumed_speech():
    import audio
    d = audio.SilenceDetector(rms_threshold=0.02, silence_ms=200,
                              max_record_s=30, block_ms=100)
    d.update(0.5)
    d.update(0.001)
    d.update(0.5)                     # pause was a breath, not the end
    assert d.update(0.001) is False
    assert d.update(0.001) is True


def test_silence_detector_honours_max_duration():
    import audio
    d = audio.SilenceDetector(rms_threshold=0.02, silence_ms=10_000,
                              max_record_s=1, block_ms=100)
    results = [d.update(0.5) for _ in range(10)]
    assert results[-1] is True, "must stop at max_record_s even while speaking"


def test_record_captures_from_the_microphone():
    """Integration: speak or make noise for ~2s when this runs."""
    import asyncio, audio, config
    print("\n  >> make some noise for 2 seconds...")
    pcm = asyncio.run(audio.record(config.load_config(), lambda v: _noop()))
    assert len(pcm) > audio.CAPTURE_RATE, "captured under half a second of audio"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `AttributeError: module 'audio' has no attribute 'SilenceDetector'`

- [ ] **Step 3: Write minimal implementation**

Append to `daemon/audio.py`:

```python
import queue

BLOCK_MS = 100


class SilenceDetector:
    """Decides when the user has stopped speaking.

    Ignores leading silence entirely (the user may take a moment to start),
    then ends the recording after `silence_ms` of continuous quiet.
    Hard-stops at `max_record_s` so a stuck gate cannot record forever.
    """

    def __init__(self, rms_threshold, silence_ms, max_record_s, block_ms=BLOCK_MS):
        self._threshold = rms_threshold
        self._silence_ms = silence_ms
        self._max_ms = max_record_s * 1000
        self._block_ms = block_ms
        self._started = False
        self._silent_ms = 0
        self._elapsed_ms = 0

    def update(self, level):
        """Feed one block's level. Returns True when recording should stop."""
        self._elapsed_ms += self._block_ms
        if level > self._threshold:
            self._started = True
            self._silent_ms = 0
        elif self._started:
            self._silent_ms += self._block_ms
        if self._elapsed_ms >= self._max_ms:
            return True
        return self._started and self._silent_ms >= self._silence_ms


def _record_blocking(cfg, on_level_threadsafe):
    import sounddevice as sd

    blocksize = int(CAPTURE_RATE * BLOCK_MS / 1000)
    q = queue.Queue()
    detector = SilenceDetector(cfg.audio.rms_threshold, cfg.audio.silence_ms,
                              cfg.audio.max_record_s)
    frames = []

    def callback(indata, frames_count, time_info, status):
        q.put(bytes(indata))

    with sd.RawInputStream(samplerate=CAPTURE_RATE, channels=1, dtype="int16",
                           blocksize=blocksize, callback=callback):
        while True:
            try:
                block = q.get(timeout=1.0)
            except queue.Empty:
                continue
            frames.append(block)
            level = rms_s16le(block, cfg.tts.level_gain)
            on_level_threadsafe(level)
            if detector.update(level):
                break
    return b"".join(frames)


async def record(cfg, on_level):
    """Capture until the user stops speaking. Returns 16kHz mono int16 PCM."""
    loop = asyncio.get_running_loop()

    def on_level_threadsafe(level):
        asyncio.run_coroutine_threadsafe(on_level(level), loop)

    return await asyncio.to_thread(_record_blocking, cfg, on_level_threadsafe)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python test_pipeline.py`
Expected: `40/40 passed` (make noise when prompted)

- [ ] **Step 5: Calibrate `rms_threshold` against your actual room**

The default `0.015` is a guess. Measure your real noise floor and speech level:

```bash
python3 -c "
import sys, time; sys.path.insert(0,'daemon')
import sounddevice as sd, audio
print('stay silent for 3s...')
def probe(sec):
    vals=[]
    def cb(indata, n, t, s): vals.append(audio.rms_s16le(bytes(indata), 4.0))
    with sd.RawInputStream(samplerate=16000, channels=1, dtype='int16',
                           blocksize=1600, callback=cb):
        time.sleep(sec)
    return max(vals), sum(vals)/len(vals)
print('floor  max=%.4f avg=%.4f' % probe(3))
print('now talk for 3s...')
print('speech max=%.4f avg=%.4f' % probe(3))
"
```

Set `rms_threshold` roughly midway between the silent average and the speech average, then
write it into `daemon/config.toml`.

- [ ] **Step 6: Commit**

```bash
git add daemon/audio.py daemon/config.toml test_pipeline.py
git commit -m "feat: mic capture with testable silence detection

SilenceDetector is a pure state machine fed one level per 100ms block,
so its behaviour is asserted without any audio hardware.
rms_threshold calibrated against the real noise floor."
```

---

## Task 11: Speech to text

**Files:**
- Create: `daemon/stt.py`
- Modify: `test_pipeline.py`

**Interfaces:**
- Consumes: `config.load_config`, `tts.speak` internals (for the round-trip test only)
- Produces: `stt.transcribe(pcm16: bytes, cfg) -> str`, `stt.warmup(cfg) -> None`

The round-trip test uses piper to *generate* its own input, so no audio fixture is committed:
the TTS half of the pipeline produces the test data for the STT half.

- [ ] **Step 1: Write the failing test**

Append to `test_pipeline.py`:

```python
def test_transcribe_rejects_silence_without_hallucinating():
    import stt, config
    silence = b"\x00" * (16000 * 2)  # 1s of digital silence
    text = stt.transcribe(silence, config.load_config())
    assert text == "", f"silence transcribed as {text!r}"


def test_stt_round_trip_through_piper():
    """Synthesize speech, resample to 16k, transcribe it back."""
    import asyncio, subprocess, numpy as np, stt, tts, config
    cfg = config.load_config()
    raw = subprocess.run(
        [tts.PIPER_BIN, "-m", str(tts.voice_path(cfg)), "--output-raw"],
        input=b"hello world", capture_output=True, check=True).stdout
    # piper emits 22050Hz; faster-whisper needs 16000Hz.
    src = np.frombuffer(raw, dtype="<i2").astype(np.float32)
    idx = np.linspace(0, len(src) - 1, int(len(src) * 16000 / 22050))
    dst = np.interp(idx, np.arange(len(src)), src).astype("<i2").tobytes()
    text = stt.transcribe(dst, cfg).lower()
    assert "hello" in text, f"round trip failed: {text!r}"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `ModuleNotFoundError: No module named 'stt'`

- [ ] **Step 3: Write minimal implementation**

Create `daemon/stt.py`:

```python
"""Speech to text via faster-whisper, CPU int8."""
import numpy as np

_MODEL = None


def _model(cfg):
    global _MODEL
    if _MODEL is None:
        from faster_whisper import WhisperModel
        _MODEL = WhisperModel(cfg.stt.model, device="cpu",
                              compute_type=cfg.stt.compute_type)
    return _MODEL


def warmup(cfg):
    """Load the model up front so the first real utterance is not slow."""
    _model(cfg)


def transcribe(pcm16, cfg):
    """16kHz mono int16 PCM -> text. Returns "" for silence or noise."""
    if len(pcm16) < 2:
        return ""
    samples = np.frombuffer(pcm16[:len(pcm16) // 2 * 2],
                            dtype="<i2").astype(np.float32) / 32768.0
    segments, _info = _model(cfg).transcribe(
        samples, language="en", vad_filter=True,
        condition_on_previous_text=False,
    )
    return " ".join(s.text.strip() for s in segments).strip()
```

`vad_filter=True` and `condition_on_previous_text=False` are both load-bearing: without them
whisper reliably hallucinates phrases like "Thank you for watching" onto silence, which would
send garbage to the LLM.

- [ ] **Step 4: Run test to verify it passes**

Run: `python test_pipeline.py`
Expected: `42/42 passed`. The first run downloads the `base.en` model (~150MB).

- [ ] **Step 5: Measure STT latency against the budget**

The spec budgets ~800ms for a 5s clip. Verify:

```bash
python3 -c "
import sys, time, subprocess, numpy as np; sys.path.insert(0,'daemon')
import stt, tts, config
cfg = config.load_config(); stt.warmup(cfg)
raw = subprocess.run([tts.PIPER_BIN,'-m',str(tts.voice_path(cfg)),'--output-raw'],
    input=b'this is a five second long test utterance for measuring transcription latency on cpu',
    capture_output=True, check=True).stdout
src = np.frombuffer(raw, dtype='<i2').astype(np.float32)
idx = np.linspace(0, len(src)-1, int(len(src)*16000/22050))
pcm = np.interp(idx, np.arange(len(src)), src).astype('<i2').tobytes()
print(f'{len(pcm)/32000:.1f}s of audio')
t=time.monotonic(); text=stt.transcribe(pcm,cfg); print(f'{time.monotonic()-t:.2f}s -> {text!r}')
"
```

If it is materially over ~1.2s, drop `[stt] model` to `tiny.en` and re-measure. Record the
number in the commit message.

- [ ] **Step 6: Commit**

```bash
git add daemon/stt.py test_pipeline.py
git commit -m "feat: faster-whisper STT with hallucination guards

vad_filter and condition_on_previous_text=False prevent whisper
inventing text for silence. Measured: <N>s for a <M>s clip."
```

---

## Task 12: M3 — voice loop end to end

**Files:**
- Modify: `daemon/main.py`

**Interfaces:**
- Consumes: `audio.record`, `stt.transcribe`, `stt.warmup`, `main.respond`, `tts.play_filler`
- Produces: `async main.listen_once() -> None` — one full activation: record, transcribe, respond, speak

- [ ] **Step 1: Write the failing test**

Append to `test_pipeline.py`:

```python
def test_listen_once_ignores_empty_transcript():
    """Silence must never reach the LLM."""
    import asyncio, main, audio, stt
    called = []

    async def fake_record(cfg, on_level):
        return b"\x00" * (16000 * 2)

    async def fake_respond(text, speak_aloud=True):
        called.append(text)
        return "should not happen"

    saved = (audio.record, main.respond)
    audio.record, main.respond = fake_record, fake_respond
    try:
        asyncio.run(main.listen_once())
    finally:
        audio.record, main.respond = saved
    assert called == [], f"LLM was called with {called!r}"
    assert main.STATE == "idle"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `AttributeError: module 'main' has no attribute 'listen_once'`

- [ ] **Step 3: Write minimal implementation**

Add to `daemon/main.py`:

```python
import audio
import stt
```

```python
async def listen_once():
    """One activation: record -> transcribe -> respond -> speak."""
    tts.stop_speaking()
    await set_state("listening")

    async def on_level(v):
        await emit("level", rms=v)

    try:
        pcm = await audio.record(CFG, on_level)
    except Exception as exc:
        await emit("error", message=f"no microphone: {exc}")
        await set_state("error")
        return

    await set_state("thinking")
    text = await asyncio.to_thread(stt.transcribe, pcm, CFG)
    await emit("transcript", text=text, final=True)
    if not text:
        await set_state("idle")   # shrug: never call the LLM on silence
        return

    await respond(text)


async def voice_loop():
    stt.warmup(CFG)
    await tts.ensure_filler(CFG)
    await set_state("idle")
    print("flames voice mode. Press Enter to talk, Ctrl-C to quit.", flush=True)
    loop = asyncio.get_running_loop()
    while True:
        line = await loop.run_in_executor(None, sys.stdin.readline)
        if not line:
            return
        await listen_once()
```

Replace the `else` branch in `main()`:

```python
    else:
        asyncio.run(voice_loop())
```

Enter-to-talk is a deliberate stand-in for the global hotkey, which arrives in Task 16 —
this milestone is about proving the audio pipeline, not the trigger.

- [ ] **Step 4: Run test to verify it passes**

Run: `python test_pipeline.py`
Expected: `43/43 passed`

- [ ] **Step 5: Verify the latency budget end to end**

```bash
python daemon/main.py
# Press Enter, ask "what is a mutex?", stop talking, and time it with a stopwatch.
```

The spec budgets **≈2.5–3.1s from end of speech to first audio**. Watch the `[event]` lines to
see where the time actually goes. If you are over budget:

| Symptom | Knob |
|---|---|
| Long pause before anything happens | `[audio] silence_ms` — lower it toward 500 |
| Gap after transcript appears | cloud first token — check `route`; if `local`, the breaker is open |
| Choppy or delayed first sentence | `[tts] min_chunk_chars` — lower it toward 15 |
| STT step dominates | `[stt] model` — drop to `tiny.en` |

- [ ] **Step 6: Commit**

```bash
git add daemon/main.py test_pipeline.py
git commit -m "feat(M3): end-to-end voice loop

Measured end-of-speech to first audio: <N>s (budget 2.5-3.1s).
Empty transcripts return to idle without touching the LLM."
```

---

## Task 13: WebSocket server

**Files:**
- Modify: `daemon/main.py`, `test_pipeline.py`

**Interfaces:**
- Consumes: `main.emit`, `main.listen_once`, `config.save_state`
- Produces: `async main.ws_handler(ws)`, `async main.serve()`; the wire protocol the overlay consumes

The `emit` written in Task 1 already fans out to `_CLIENTS`. This task fills that set and
handles inbound messages.

- [ ] **Step 1: Write the failing test**

Append to `test_pipeline.py`:

```python
def test_ws_client_messages_are_dispatched():
    import asyncio, main
    activated = []
    saved = main.listen_once

    async def fake_listen():
        activated.append(True)

    main.listen_once = fake_listen
    try:
        asyncio.run(main.handle_client_message({"type": "activate"}))
        asyncio.run(main.handle_client_message({"type": "move", "x": 11, "y": 22}))
        asyncio.run(main.handle_client_message({"type": "bogus"}))  # must not raise
    finally:
        main.listen_once = saved
    assert activated == [True]
    import config
    assert config.load_state()["x"] == 11


def test_cancel_stops_speech_and_returns_to_idle():
    import asyncio, main
    asyncio.run(main.set_state("speaking"))
    asyncio.run(main.handle_client_message({"type": "cancel"}))
    assert main.STATE == "idle"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `AttributeError: module 'main' has no attribute 'handle_client_message'`

- [ ] **Step 3: Write minimal implementation**

Add to `daemon/main.py`:

```python
import websockets
```

```python
_ACTIVE_TASK = None


async def handle_client_message(msg):
    """Dispatch one overlay -> daemon message. Unknown types are ignored."""
    global _ACTIVE_TASK
    kind = msg.get("type")
    if kind == "activate":
        if _ACTIVE_TASK is None or _ACTIVE_TASK.done():
            _ACTIVE_TASK = asyncio.ensure_future(listen_once())
        return
    if kind == "cancel":
        tts.stop_speaking()
        if _ACTIVE_TASK is not None and not _ACTIVE_TASK.done():
            _ACTIVE_TASK.cancel()
        await set_state("idle")
        return
    if kind == "move":
        config.save_state({"x": msg.get("x"), "y": msg.get("y")})
        return


async def ws_handler(ws):
    _CLIENTS.add(ws)
    await ws.send(json.dumps({"type": "state", "value": STATE}))
    try:
        async for raw in ws:
            try:
                await handle_client_message(json.loads(raw))
            except json.JSONDecodeError:
                continue
    except websockets.ConnectionClosed:
        pass
    finally:
        _CLIENTS.discard(ws)


async def serve():
    """Run the WS server alongside the voice loop until interrupted."""
    stt.warmup(CFG)
    await tts.ensure_filler(CFG)
    async with websockets.serve(ws_handler, "127.0.0.1", CFG.ui.ws_port):
        print(f"flames listening on ws://127.0.0.1:{CFG.ui.ws_port}", flush=True)
        await set_state("idle")
        await asyncio.Future()   # run forever
```

The immediate `state` send on connect matters: an overlay that starts after the daemon must
learn the current state rather than assuming `idle`.

Replace the `else` branch of `main()` again:

```python
    else:
        try:
            asyncio.run(serve())
        except KeyboardInterrupt:
            pass
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python test_pipeline.py`
Expected: `45/45 passed`

- [ ] **Step 5: Verify the wire protocol with a throwaway client**

```bash
python daemon/main.py &
python3 -c "
import asyncio, json, websockets
async def go():
    async with websockets.connect('ws://127.0.0.1:8765') as ws:
        print('<-', await ws.recv())                 # initial state
        await ws.send(json.dumps({'type':'activate'}))
        for _ in range(20):
            print('<-', await ws.recv())
asyncio.run(go())
"
```

Expected: the initial `state`, then `listening`, `level` events, `transcript`, `route`,
`reply` deltas, `speaking`, `idle`.

- [ ] **Step 6: Commit**

```bash
git add daemon/main.py test_pipeline.py
git commit -m "feat: WebSocket server and inbound message dispatch

New clients receive the current state on connect so a late-starting
overlay is never out of sync."
```

---

## Task 14: Electron overlay window

**Files:**
- Create: `overlay/package.json`, `overlay/main.js`, `overlay/preload.js`, `overlay/index.html`

**Interfaces:**
- Consumes: `config.save_state` (via the `move` WS message), the daemon's WS port
- Produces: a transparent always-on-top click-through window; `window.flames.setHover(on: boolean)` in the renderer

- [ ] **Step 1: Create the Electron project**

```bash
cd overlay
npm init -y
npm install --save-dev electron
cd ..
```

Then set `overlay/package.json` to:

```json
{
  "name": "flames-overlay",
  "version": "1.0.0",
  "main": "main.js",
  "scripts": {
    "start": "electron ."
  },
  "devDependencies": {
    "electron": "^33.0.0"
  }
}
```

- [ ] **Step 2: Write the window**

Create `overlay/main.js`:

```js
const { app, BrowserWindow, ipcMain, screen } = require('electron')
const fs = require('fs')
const os = require('os')
const path = require('path')

// X11 transparency requires this switch, and window creation must be
// delayed after 'ready' or the window paints opaque black on Linux.
app.commandLine.appendSwitch('enable-transparent-visuals')

const STATE_PATH = path.join(os.homedir(), '.config', 'flames', 'state.json')
const SIZE = { width: 220, height: 260 }

function loadState () {
  try {
    return JSON.parse(fs.readFileSync(STATE_PATH, 'utf8'))
  } catch {
    return {}
  }
}

let win = null

function createWindow () {
  const { width, height } = screen.getPrimaryDisplay().workAreaSize
  const st = loadState()
  const x = Number.isInteger(st.x) && st.x >= 0 ? st.x : width - SIZE.width - 20
  const y = Number.isInteger(st.y) && st.y >= 0 ? st.y : height - SIZE.height - 20

  win = new BrowserWindow({
    ...SIZE,
    x,
    y,
    transparent: true,
    frame: false,
    alwaysOnTop: true,
    skipTaskbar: true,
    resizable: false,
    hasShadow: false,
    focusable: false,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true
    }
  })

  win.setAlwaysOnTop(true, 'screen-saver')
  // Click-through by default; the renderer re-enables hits over the avatar.
  win.setIgnoreMouseEvents(true, { forward: true })
  win.loadFile('index.html')

  win.on('moved', () => {
    const b = win.getBounds()
    win.webContents.send('moved', { x: b.x, y: b.y })
  })
}

ipcMain.on('hover', (_e, on) => {
  if (win) win.setIgnoreMouseEvents(!on, { forward: true })
})

app.whenReady().then(() => setTimeout(createWindow, 200))
app.on('window-all-closed', () => app.quit())
```

Create `overlay/preload.js`:

```js
const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('flames', {
  setHover: (on) => ipcRenderer.send('hover', on),
  onMoved: (cb) => ipcRenderer.on('moved', (_e, pos) => cb(pos))
})
```

- [ ] **Step 3: Write a minimal page to prove transparency**

Create `overlay/index.html` (the real face lands in Task 15):

```html
<meta charset="utf-8">
<title>Flames</title>
<style>
  html, body {
    margin: 0; height: 100%;
    background: transparent;         /* must stay transparent */
    overflow: hidden;
    user-select: none;
  }
  #probe {
    position: absolute; inset: 60px;
    border-radius: 50%;
    background: rgba(80, 160, 255, .55);
    -webkit-app-region: drag;
  }
</style>
<div id="probe"></div>
<script>
  const probe = document.getElementById('probe')
  probe.addEventListener('mouseenter', () => window.flames.setHover(true))
  probe.addEventListener('mouseleave', () => window.flames.setHover(false))
</script>
```

- [ ] **Step 4: Verify transparency, click-through, and drag**

```bash
cd overlay && npm start
```

Check all four, in order:

1. A translucent blue circle floats bottom-right with **no black box** around it.
2. It stays above other windows when you focus a terminal or browser.
3. Clicking the *transparent area* next to the circle hits the window **behind** it.
4. Dragging the circle itself moves the overlay.

If the background is black, confirm `echo $XDG_SESSION_TYPE` prints `x11` and that GNOME's
compositor is running. If drag does not work, remove `focusable: false` — some window managers
suppress mouse events for unfocusable windows.
`# ponytail: focusable:false is there so the avatar never steals keyboard focus; if your WM
breaks drag, drop it and simply never call win.focus().`

- [ ] **Step 5: Commit**

```bash
git add overlay/package.json overlay/package-lock.json overlay/main.js \
        overlay/preload.js overlay/index.html
git commit -m "feat: transparent click-through always-on-top Electron overlay

Verified on X11: no opaque background, clicks pass through empty
regions, drag moves the window, stays above other windows."
```

---

## Task 15: M4 — procedural SVG avatar

**Files:**
- Modify: `overlay/index.html`
- Create: `overlay/avatar.js`

**Interfaces:**
- Consumes: the daemon's WS protocol (`state`, `level`, `transcript`, `reply`, `route`, `error`), `window.flames.setHover`, `window.flames.onMoved`
- Produces: nothing consumed downstream — this is the leaf of the system

No image files, no animation runtime. Five SVG elements, CSS transitions on a state class, and
two CSS custom properties written from WS events.

- [ ] **Step 1: Replace the page with the real face**

Rewrite `overlay/index.html`:

```html
<meta charset="utf-8">
<title>Flames</title>
<style>
  html, body {
    margin: 0; height: 100%;
    background: transparent;
    overflow: hidden;
    user-select: none;
    font: 12px/1.4 system-ui, sans-serif;
  }

  #stage {
    --level: 0;              /* 0..1, written from `level` events */
    --hue: 205;              /* shifts to red on error */
    position: absolute; inset: 0;
    display: grid;
    place-items: center;
    align-content: center;
  }

  #face {
    width: 140px; height: 140px;
    -webkit-app-region: drag;
    cursor: grab;
    transition: transform .35s cubic-bezier(.34, 1.56, .64, 1);
    animation: breathe 4s ease-in-out infinite;
  }

  @keyframes breathe {
    0%, 100% { transform: scale(1); }
    50%      { transform: scale(1.02); }
  }

  .ring {
    fill: none;
    stroke: hsl(var(--hue) 90% 62%);
    stroke-width: calc(2px + var(--level) * 7px);
    filter: drop-shadow(0 0 calc(6px + var(--level) * 14px)
                        hsl(var(--hue) 95% 60% / .8));
    transition: stroke-width .08s linear, stroke .4s ease;
  }

  .eye {
    fill: hsl(var(--hue) 95% 78%);
    transform-box: fill-box;
    transform-origin: center;
    transition: transform .25s ease, ry .25s ease;
  }

  .mouth {
    fill: none;
    stroke: hsl(var(--hue) 95% 78%);
    stroke-width: 3;
    stroke-linecap: round;
    transition: d .12s linear;
  }

  /* ---- states ---------------------------------------------------- */

  #stage.listening #face { transform: rotate(-3deg) scale(1.04); animation: none; }
  #stage.listening .eye  { transform: scaleY(1.25); }

  #stage.thinking #face  { animation: none; }
  #stage.thinking .eye   { transform: translate(-4px, -5px) scaleY(.75); }
  #stage.thinking .ring  {
    stroke-dasharray: 30 14;
    animation: spin 1.6s linear infinite;
  }
  @keyframes spin { to { stroke-dashoffset: -88; } }

  #stage.speaking #face  { animation: none; }

  #stage.error { --hue: 2; }
  #stage.error .eye  { transform: scaleY(.12); }
  #stage.error #face { animation: none; }

  #stage.idle .eye { animation: blink 5.5s steps(1, end) infinite; }
  @keyframes blink {
    0%, 96%   { transform: scaleY(1); }
    97%, 99%  { transform: scaleY(.08); }
    100%      { transform: scaleY(1); }
  }

  /* ---- caption --------------------------------------------------- */

  #caption {
    max-width: 200px;
    margin-top: 6px;
    padding: 5px 9px;
    border-radius: 9px;
    text-align: center;
    color: #eaf2ff;
    background: rgba(10, 16, 28, .74);
    backdrop-filter: blur(6px);
    opacity: 0;
    transition: opacity .3s ease;
    pointer-events: none;
  }
  #caption.show { opacity: 1; }

  #route {
    position: absolute; top: 6px; right: 10px;
    font-size: 9px; letter-spacing: .08em; text-transform: uppercase;
    color: hsl(var(--hue) 60% 70% / .75);
    opacity: 0; transition: opacity .3s ease;
  }
  #route.show { opacity: 1; }
</style>

<div id="stage" class="idle">
  <div id="route"></div>
  <svg id="face" viewBox="0 0 100 100">
    <circle class="ring" cx="50" cy="50" r="42"></circle>
    <ellipse class="eye" cx="38" cy="44" rx="4.5" ry="6.5"></ellipse>
    <ellipse class="eye" cx="62" cy="44" rx="4.5" ry="6.5"></ellipse>
    <path class="mouth" d="M 38 64 Q 50 64 62 64"></path>
  </svg>
  <div id="caption"></div>
</div>

<script src="avatar.js"></script>
```

- [ ] **Step 2: Write the WebSocket client and animation driver**

Create `overlay/avatar.js`:

```js
const stage = document.getElementById('stage')
const face = document.getElementById('face')
const mouth = document.querySelector('.mouth')
const caption = document.getElementById('caption')
const routeTag = document.getElementById('route')

const STATES = ['idle', 'listening', 'thinking', 'speaking', 'error']
const WS_URL = 'ws://127.0.0.1:8765'

let reply = ''
let captionTimer = null

function setState (value) {
  stage.classList.remove(...STATES)
  stage.classList.add(STATES.includes(value) ? value : 'idle')
}

function setLevel (rms) {
  const v = Math.min(1, Math.max(0, rms))
  stage.style.setProperty('--level', v.toFixed(3))
  // Mouth opens with output level: a quadratic Bezier whose control point
  // drops as the level rises. Closed at 0, wide at 1.
  const open = 64 + v * 26
  mouth.setAttribute('d', `M 38 64 Q 50 ${open.toFixed(1)} 62 64`)
}

function showCaption (text) {
  caption.textContent = text
  caption.classList.add('show')
  clearTimeout(captionTimer)
  captionTimer = setTimeout(() => caption.classList.remove('show'), 6000)
}

let socket = null

function send (msg) {
  if (socket && socket.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify(msg))
  }
}

function connect () {
  const ws = new WebSocket(WS_URL)
  socket = ws

  ws.onopen = () => routeTag.classList.remove('show')

  ws.onmessage = (ev) => {
    let msg
    try { msg = JSON.parse(ev.data) } catch { return }

    switch (msg.type) {
      case 'state':
        setState(msg.value)
        if (msg.value === 'listening') { reply = ''; showCaption('listening…') }
        if (msg.value === 'idle') setLevel(0)
        break
      case 'level':
        setLevel(msg.rms)
        break
      case 'transcript':
        if (msg.text) showCaption(`“${msg.text}”`)
        break
      case 'reply':
        reply += msg.delta
        showCaption(reply)
        break
      case 'route':
        routeTag.textContent = msg.via
        routeTag.classList.add('show')
        break
      case 'error':
        setState('error')
        showCaption(msg.message)
        break
    }
  }

  // ponytail: fixed 2s reconnect, no backoff. The daemon is on localhost;
  // if this ever runs over a real network, add exponential backoff.
  ws.onclose = () => {
    setState('error')
    showCaption('daemon offline')
    setTimeout(connect, 2000)
  }
}

// Hits only land on the face; the rest of the window stays click-through.
face.addEventListener('mouseenter', () => window.flames.setHover(true))
face.addEventListener('mouseleave', () => window.flames.setHover(false))
face.addEventListener('click', () => send({ type: 'activate' }))

window.flames.onMoved((pos) => send({ type: 'move', x: pos.x, y: pos.y }))

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') send({ type: 'cancel' })
})

connect()
```

- [ ] **Step 3: Verify every state visually**

```bash
python daemon/main.py &          # terminal 1
cd overlay && npm start          # terminal 2
```

Drive each state and confirm the animation:

```bash
python3 -c "
import asyncio, json, time, websockets
async def go():
    async with websockets.connect('ws://127.0.0.1:8765') as ws: pass
asyncio.run(go())
"
```

Then exercise it for real by clicking the face and speaking. Confirm:

| State | Expected |
|---|---|
| idle | slow breathe, occasional blink |
| listening | tilts left, eyes widen, ring thickens with your voice |
| thinking | eyes drift up-left, ring dashes rotate |
| speaking | mouth opens and closes in time with the audio |
| error | goes red, eyes flatten to lines |

Kill the daemon while the overlay runs: it must show "daemon offline" in red and reconnect on
its own when the daemon returns.

- [ ] **Step 4: Commit**

```bash
git add overlay/index.html overlay/avatar.js
git commit -m "feat(M4): procedural SVG avatar driven by daemon events

Five SVG elements, CSS transitions, two custom properties. No image
assets and no animation runtime. Auto-reconnects when the daemon dies."
```

---

## Task 16: M5 — global hotkey, state-dependent tap, position persistence

**Files:**
- Modify: `daemon/main.py`, `test_pipeline.py`, `README.md`

**Interfaces:**
- Consumes: `main.handle_client_message`, `main.STATE`, `tts.stop_speaking`
- Produces: `async main.on_hotkey() -> None`, `main.start_hotkey(loop) -> None`

One key, four meanings, resolved entirely from the current state — which is why the state
variable lives in `main.py` and nowhere else.

- [ ] **Step 1: Write the failing test**

Append to `test_pipeline.py`:

```python
def test_hotkey_from_idle_starts_listening():
    import asyncio, main
    calls = []
    saved = main.listen_once

    async def fake_listen():
        calls.append("listen")

    main.listen_once = fake_listen
    try:
        asyncio.run(main.set_state("idle"))
        asyncio.run(main.on_hotkey())
        asyncio.run(asyncio.sleep(0))       # let the task start
    finally:
        main.listen_once = saved
    assert calls == ["listen"], calls


def test_hotkey_while_listening_cancels():
    import asyncio, main
    asyncio.run(main.set_state("listening"))
    asyncio.run(main.on_hotkey())
    assert main.STATE == "idle"


def test_hotkey_while_speaking_barges_in():
    """Barge-in: stop the audio and immediately reopen the microphone."""
    import asyncio, main
    calls = []
    saved = main.listen_once

    async def fake_listen():
        calls.append("listen")

    main.listen_once = fake_listen
    try:
        asyncio.run(main.set_state("speaking"))
        asyncio.run(main.on_hotkey())
        asyncio.run(asyncio.sleep(0))
    finally:
        main.listen_once = saved
    assert calls == ["listen"], "barge-in must reopen the mic, not just stop audio"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `AttributeError: module 'main' has no attribute 'on_hotkey'`

- [ ] **Step 3: Write minimal implementation**

Add to `daemon/main.py`:

```python
async def on_hotkey():
    """One key, four meanings, decided by the current state.

    idle           -> start listening
    listening      -> cancel
    thinking/speaking -> barge in: stop and reopen the mic
    error          -> retry by listening again
    """
    global _ACTIVE_TASK
    if STATE == "listening":
        await handle_client_message({"type": "cancel"})
        return
    if STATE in ("thinking", "speaking"):
        tts.stop_speaking()
        if _ACTIVE_TASK is not None and not _ACTIVE_TASK.done():
            _ACTIVE_TASK.cancel()
        _ACTIVE_TASK = asyncio.ensure_future(listen_once())
        return
    _ACTIVE_TASK = asyncio.ensure_future(listen_once())


# ponytail: pynput grabs the key on X11 with no desktop configuration. If it
# collides with another app's binding, bind a GNOME custom shortcut to a tiny
# CLI that sends {"type":"activate"} over the WebSocket instead.
def start_hotkey(loop):
    try:
        from pynput import keyboard
    except Exception as exc:
        print(f"hotkey unavailable ({exc}); use the overlay or --text", flush=True)
        return

    def fire():
        asyncio.run_coroutine_threadsafe(on_hotkey(), loop)

    listener = keyboard.GlobalHotKeys({CFG.ui.hotkey: fire})
    listener.daemon = True
    listener.start()
    print(f"hotkey {CFG.ui.hotkey} armed", flush=True)
```

Wire it into `serve()`, just before the WS server starts:

```python
async def serve():
    stt.warmup(CFG)
    await tts.ensure_filler(CFG)
    start_hotkey(asyncio.get_running_loop())
    async with websockets.serve(ws_handler, "127.0.0.1", CFG.ui.ws_port):
        print(f"flames listening on ws://127.0.0.1:{CFG.ui.ws_port}", flush=True)
        await set_state("idle")
        await asyncio.Future()
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python test_pipeline.py`
Expected: `48/48 passed`

- [ ] **Step 5: Verify the hotkey and position persistence**

```bash
python daemon/main.py &
cd overlay && npm start &
```

1. Press `Super+Space` with a browser focused → the avatar goes to `listening` and the browser
   keeps keyboard focus.
2. Press it again mid-recording → returns to `idle`.
3. Ask a long question, then press it while Flames is talking → audio stops instantly and it
   starts listening again.
4. Drag the avatar to the top-left, quit both processes, restart → it reappears where you left
   it. Confirm with `cat ~/.config/flames/state.json`.

If `Super+Space` is already bound by GNOME (it often toggles input sources), pick another
combination in `[ui] hotkey`, e.g. `<ctrl>+<alt>+<space>`.

- [ ] **Step 6: Document the finished system**

Append to `README.md`:

```markdown
## Controls

| Input | Effect |
|---|---|
| `Super+Space` (configurable) | idle → listen; listening → cancel; speaking → barge in and listen |
| Click the avatar | same as the hotkey from idle |
| `Esc` (overlay focused) | cancel |
| Drag the avatar | move it; position persists to `~/.config/flames/state.json` |
| Say "go private" | pin all inference to the local model |
| Say "go public" | allow the cloud again |

## Avatar states

| State | Look |
|---|---|
| idle | slow breathe, occasional blink |
| listening | tilts, eyes widen, ring pulses with your voice |
| thinking | eyes drift up-left, ring dashes rotate |
| speaking | mouth moves with the output audio |
| error | red, eyes flat |

## Not in v1

Wake word, conversation memory, tool calling, daily briefings, Wayland. See the design doc at
`docs/superpowers/specs/2026-08-17-flames-voice-overlay-design.md`.
```

- [ ] **Step 7: Commit**

```bash
git add daemon/main.py test_pipeline.py README.md
git commit -m "feat(M5): global hotkey with state-dependent behaviour

One key: start, cancel, or barge in depending on current state.
Avatar position persists across restarts."
```

---

## Self-Review

**Spec coverage:**

| Spec section | Task |
|---|---|
| Prerequisites (credential, model id, throughput) | 3 (steps 1–2) |
| `config.py` / `config.toml` | 1 |
| Protocol table (daemon→overlay, overlay→daemon) | 1 (`emit`), 13 (server + dispatch), 15 (client) |
| `main.py` state machine | 1, 6, 12, 13 |
| Hotkey semantics (tap, four meanings) + pynput | 16 |
| `--text` mode | 6 |
| `audio.py` capture, silence, `Player`, RMS | 8, 10 |
| `stt.py` | 11 |
| `llm.py` SSE, cloud, local, guard, router, breaker, private mode | 2, 3, 4, 5 |
| `tts.py` chunker, piper, espeak fallback, filler | 7, 9 |
| Latency budget verification | 3 (step 2), 11 (step 5), 12 (step 5) |
| Reversal condition | 3 (step 2) |
| Barge-in | 9 (step 6), 16 |
| Error table (all 6 rows) | 6 (cloud/ollama), 9 (piper→espeak), 12 (no mic, empty transcript), 15 (overlay disconnect) |
| Electron window flags, click-through, drag | 14 |
| Avatar states (5) | 15 |
| Calibration knobs | 1 (defined), 10 (step 5), 12 (step 5) |
| Milestones M1–M5 | 6, 9, 12, 15, 16 |

No gaps.

**Placeholder scan:** `[cloud] model = ""` in Task 1 is filled by Task 3 step 1, which is an
executable command, not a TODO. Commit messages contain `<N>` for measured values the executor
records. No "add error handling", no "write tests for the above", no "similar to Task N".

**Type consistency:** `stream(messages) -> AsyncIterator[str]` and `.name` are identical on
`CloudClient` and `LocalClient` (asserted in Task 4). `Chunker.feed`/`.flush` used identically
in Tasks 7 and 9. `rms_s16le(b, gain)` called with `cfg.tts.level_gain` in Tasks 9 and 10,
matching its Task 8 signature. `emit(type_, **kw)` keyword names match the protocol table and
the overlay's `switch` in Task 15: `state.value`, `level.rms`, `transcript.text/final`,
`reply.delta`, `route.via`, `error.message`. `Player(rate)` / `.feed` / `.close` / `.kill`
consistent across Tasks 8, 9, 10. `set_state` is the only writer of `STATE`, read by
`on_hotkey` in Task 16. In Task 15 every outbound message goes through one `send()` helper
that checks `readyState`, so `activate`, `move`, and `cancel` cannot fire on a dead socket.
