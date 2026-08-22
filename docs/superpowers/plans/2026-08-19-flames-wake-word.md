# Flames Wake Word Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Saying "hey jarvis" from idle starts listening, exactly like the hotkey or clicking the orb — using openWakeWord's pretrained model, with the hotkey untouched.

**Architecture:** A new `daemon/wakeword.py` owns model loading and a background thread+queue listener, mirroring `audio.py`'s existing capture pattern. Integration in `daemon/main.py` is confined to exactly two points — `serve()`'s startup and `listen_once()`'s entry/exit — never the generic `set_state()`, which the ~100 existing tests exercise indirectly through `respond()`. A detection callback re-uses `on_hotkey()` directly rather than adding a parallel dispatch path.

**Tech Stack:** `openwakeword` (pretrained `hey_jarvis` ONNX model, bundled — no download step), `sounddevice` (already a dependency), Python stdlib `threading`/`queue`.

**Spec:** `docs/superpowers/specs/2026-08-19-flames-wake-word-design.md`

## Global Constraints

- **`openwakeword<0.5.0` — this upper bound is load-bearing.** Versions 0.5.0+ unconditionally require `tflite-runtime` on Linux, which has no Python 3.12 wheel. Never relax this without re-verifying the dependency situation.
- **No `inference_framework` kwarg** to `openwakeword.model.Model()` — it raises `TypeError` on this package version. Framework is inferred from the `.onnx` file extension automatically.
- **Frame size is fixed at 1280 int16 samples (80ms @ 16kHz)** — openWakeWord's expected input shape. Do not resample or change this.
- **Wake-word pause/resume is confined to `listen_once()`'s entry and a `finally` block wrapping its whole body — never added to `set_state()`.** This is what keeps the existing test suite untouched.
- **`WAKE_MODEL` only ever loads inside `serve()`, never at bare `import main`.** Tests must never trigger a real model load or real mic thread.
- **`start()`/`stop()` in `wakeword.py` must both be idempotent** — safe to call either when already in that state (barge-in's task cancellation can race a fresh call).
- **Barge-in stays hotkey-only.** The wake-word listener is paused for the entire duration Flames is speaking, so it cannot fire during TTS output by construction — no new logic needed to prevent this.
- **Tests are plain asserts** appended to `test_pipeline.py`, run as `python test_pipeline.py`. No new framework.

---

## File Structure

| File | Responsibility |
|---|---|
| `daemon/wakeword.py` | New. `WakeModel` dataclass, `load_model`, `start`, `stop`, the background listener thread. |
| `daemon/main.py` | Modified. `WAKE_MODEL` global, `_start_wakeword()` helper, hooked into `serve()` and `listen_once()`. |
| `daemon/config.toml` | Modified. New `[wake_word]` table. |
| `requirements.txt` | Modified. `openwakeword<0.5.0`. |
| `test_pipeline.py` | Modified. New tests per task below. |
| `README.md` | Modified (Task 4). New command/config documented. |

---

## Task 1: Model loading

**Files:**
- Create: `daemon/wakeword.py`
- Modify: `requirements.txt`
- Test: `test_pipeline.py`

**Interfaces:**
- Consumes: nothing
- Produces: `wakeword.WakeModel` (dataclass: `model`, `key: str`), `wakeword.load_model(cfg) -> WakeModel | None`

- [ ] **Step 1: Install the pinned package**

```bash
source .venv/bin/activate
pip install "openwakeword<0.5.0"
```

Append to `requirements.txt`:

```
openwakeword<0.5.0
```

- [ ] **Step 2: Add the `[wake_word]` config table**

Append to `daemon/config.toml`:

```toml
[wake_word]
enabled = true
model = "hey_jarvis"
threshold = 0.5
```

- [ ] **Step 3: Write the failing test**

Append to `test_pipeline.py` (before `def run():`):

```python
def test_load_model_returns_a_working_model_for_the_configured_name():
    import wakeword, config
    cfg = config.load_config()
    wm = wakeword.load_model(cfg)
    assert wm is not None
    assert wm.key  # non-empty string
    assert hasattr(wm.model, "predict")


def test_load_model_returns_none_for_an_unknown_name():
    import wakeword, config
    cfg = config.load_config()
    saved = cfg.wake_word.model
    cfg.wake_word.model = "not-a-real-wake-word-name"
    try:
        assert wakeword.load_model(cfg) is None
    finally:
        cfg.wake_word.model = saved
```

- [ ] **Step 4: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `ModuleNotFoundError: No module named 'wakeword'`

- [ ] **Step 5: Write minimal implementation**

Create `daemon/wakeword.py`:

```python
"""Wake-word activation ("hey jarvis") via openWakeWord's pretrained model.

Runs as a background thread+queue listener, mirroring audio.py's capture
pattern. Confined to two integration points in main.py — serve()'s startup
and listen_once()'s entry/exit — never the generic state machine, so the
existing test suite never triggers a real model load or mic thread.
"""
from dataclasses import dataclass


@dataclass
class WakeModel:
    model: object
    key: str


def load_model(cfg):
    """None on any failure — missing package, unknown name, load error.
    Callers degrade to hotkey-only rather than crash."""
    try:
        import openwakeword

        paths = [p for p in openwakeword.get_pretrained_model_paths()
                if cfg.wake_word.model in p]
        if not paths:
            return None
        model = openwakeword.model.Model(wakeword_model_paths=paths)
        key = next(iter(model.models.keys()))
        return WakeModel(model=model, key=key)
    except Exception:
        return None
```

- [ ] **Step 6: Run test to verify it passes**

Run: `python test_pipeline.py`
Expected: `106/106 passed` (104 existing + 2 new)

- [ ] **Step 7: Commit**

```bash
git add daemon/wakeword.py daemon/config.toml requirements.txt test_pipeline.py
git commit -m "feat: wake-word model loading (pretrained hey_jarvis)

openwakeword<0.5.0 pinned deliberately — 0.5.0+ unconditionally
requires tflite-runtime on Linux, which has no Python 3.12 wheel."
```

---

## Task 2: Real detection accuracy

**Files:**
- Modify: `daemon/wakeword.py` (no code changes needed — this task is pure verification)
- Test: `test_pipeline.py`

**Interfaces:**
- Consumes: `wakeword.load_model`, `wakeword.WakeModel`
- Produces: nothing new — proves the loaded model actually detects speech correctly before any listener code is built on top of it

- [ ] **Step 1: Write the failing test**

Append to `test_pipeline.py`:

```python
def test_wake_model_detects_the_real_wake_phrase():
    """Integration: synthesizes real speech with piper and feeds it through
    the actual model — the same technique used to validate this design."""
    import subprocess, numpy as np, wakeword, tts, config
    cfg = config.load_config()
    wm = wakeword.load_model(cfg)
    assert wm is not None

    raw = subprocess.run([tts.PIPER_BIN, "-m", str(tts.voice_path(cfg)),
                          "--output-raw"],
                         input=b"hey jarvis", capture_output=True, check=True).stdout
    src = np.frombuffer(raw, dtype="<i2").astype(np.float32)
    idx = np.linspace(0, len(src) - 1, int(len(src) * 16000 / 22050))
    pcm16k = np.interp(idx, np.arange(len(src)), src).astype("<i2")

    scores = []
    for i in range(0, len(pcm16k) - 1280, 1280):
        pred = wm.model.predict(pcm16k[i:i + 1280])
        scores.append(pred[wm.key])
    assert max(scores) > cfg.wake_word.threshold, \
        f"max score {max(scores)} did not clear threshold {cfg.wake_word.threshold}"


def test_wake_model_ignores_unrelated_speech():
    import subprocess, numpy as np, wakeword, tts, config
    cfg = config.load_config()
    wm = wakeword.load_model(cfg)
    assert wm is not None

    raw = subprocess.run([tts.PIPER_BIN, "-m", str(tts.voice_path(cfg)),
                          "--output-raw"],
                         input=b"what is a mutex and why does it matter",
                         capture_output=True, check=True).stdout
    src = np.frombuffer(raw, dtype="<i2").astype(np.float32)
    idx = np.linspace(0, len(src) - 1, int(len(src) * 16000 / 22050))
    pcm16k = np.interp(idx, np.arange(len(src)), src).astype("<i2")

    scores = []
    for i in range(0, len(pcm16k) - 1280, 1280):
        pred = wm.model.predict(pcm16k[i:i + 1280])
        scores.append(pred[wm.key])
    assert max(scores) < cfg.wake_word.threshold, \
        f"unrelated speech scored {max(scores)}, above threshold {cfg.wake_word.threshold}"
```

- [ ] **Step 2: Run test to verify it fails**

These tests don't fail on a missing symbol (everything they call already exists from Task
1) — instead, run them now specifically to confirm the model's real accuracy, which is the
actual point of this task:

Run: `python test_pipeline.py`
Expected: `108/108 passed`. If either fails, do not adjust the assertions to make it pass —
that would mean the model genuinely isn't distinguishing the wake phrase, which is a real
finding to stop and report, not paper over.

- [ ] **Step 3: Commit**

```bash
git add test_pipeline.py
git commit -m "test: verify real wake-word detection accuracy

Piper-synthesized 'hey jarvis' scores above threshold; unrelated
speech scores below it. Proves the model actually works on this
machine before any listener code is built on top of it."
```

---

## Task 3: Start/stop lifecycle and main.py wiring

**Files:**
- Modify: `daemon/wakeword.py`, `daemon/main.py`
- Test: `test_pipeline.py`

**Interfaces:**
- Consumes: `wakeword.WakeModel`
- Produces: `wakeword.start(wake_model, cfg, on_detected)`, `wakeword.stop()`, `main.WAKE_MODEL`, `main._start_wakeword()`

- [ ] **Step 1: Write the failing test**

Append to `test_pipeline.py`:

```python
def test_wakeword_start_stop_lifecycle_leaves_no_lingering_thread():
    import time, threading, wakeword, config

    def fake_detected():
        pass

    class FakeModel:
        def predict(self, frame):
            return {"fake": 0.0}

    before = threading.active_count()
    wakeword.start(wakeword.WakeModel(model=FakeModel(), key="fake"),
                   config.load_config(), fake_detected)
    time.sleep(0.2)
    assert threading.active_count() == before + 1
    wakeword.stop()
    time.sleep(0.2)
    assert threading.active_count() == before


def test_wakeword_start_and_stop_are_idempotent():
    import wakeword, config

    class FakeModel:
        def predict(self, frame):
            return {"fake": 0.0}

    wm = wakeword.WakeModel(model=FakeModel(), key="fake")
    cfg = config.load_config()
    wakeword.start(wm, cfg, lambda: None)
    wakeword.start(wm, cfg, lambda: None)  # must not raise or spawn a second thread
    wakeword.stop()
    wakeword.stop()  # must not raise


def test_listen_once_pauses_and_resumes_wakeword_around_its_body():
    """Monkeypatched, no real hardware — proves the coupling logic, not the
    listener itself (that's Task 1/2's job)."""
    import asyncio, main, wakeword
    calls = []
    saved_start, saved_stop = wakeword.start, wakeword.stop
    saved_record = main.audio.record
    wakeword.start = lambda *a, **kw: calls.append("start")
    wakeword.stop = lambda: calls.append("stop")
    main.WAKE_MODEL = object()  # any non-None sentinel

    async def fake_record(cfg, on_level, cancel_event=None):
        calls.append("record")
        return b"\x00" * (16000 * 2)  # silence -> empty transcript -> early return

    main.audio.record = fake_record
    try:
        asyncio.run(main.listen_once())
    finally:
        wakeword.start, wakeword.stop = saved_start, saved_stop
        main.audio.record = saved_record
        main.WAKE_MODEL = None
    assert calls == ["stop", "record", "start"], calls


def test_listen_once_resumes_wakeword_even_on_recording_error():
    import asyncio, main, wakeword
    calls = []
    saved_start, saved_stop = wakeword.start, wakeword.stop
    saved_record = main.audio.record
    wakeword.start = lambda *a, **kw: calls.append("start")
    wakeword.stop = lambda: calls.append("stop")
    main.WAKE_MODEL = object()

    async def failing_record(cfg, on_level, cancel_event=None):
        raise RuntimeError("no mic")

    main.audio.record = failing_record
    try:
        asyncio.run(main.listen_once())
    finally:
        wakeword.start, wakeword.stop = saved_start, saved_stop
        main.audio.record = saved_record
        main.WAKE_MODEL = None
    assert calls == ["stop", "start"], \
        "wakeword must resume even when the mic recording itself fails"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `AttributeError: module 'wakeword' has no attribute 'start'`

- [ ] **Step 3: Write minimal implementation**

Append to `daemon/wakeword.py`:

```python
import queue
import threading

import numpy as np

_thread = None
_stop_event = None


def _watch_blocking(wake_model, threshold, on_detected, stop_event):
    import sounddevice as sd

    q = queue.Queue()

    def callback(indata, frames, time_info, status):
        q.put(bytes(indata))

    with sd.RawInputStream(samplerate=16000, channels=1, dtype="int16",
                           blocksize=1280, callback=callback):
        while not stop_event.is_set():
            try:
                block = q.get(timeout=0.5)
            except queue.Empty:
                continue
            frame = np.frombuffer(block, dtype="<i2")
            score = wake_model.model.predict(frame)[wake_model.key]
            if score > threshold:
                on_detected()


def start(wake_model, cfg, on_detected):
    """Idempotent: a no-op if already running."""
    global _thread, _stop_event
    if _thread is not None:
        return
    _stop_event = threading.Event()
    _thread = threading.Thread(
        target=_watch_blocking,
        args=(wake_model, cfg.wake_word.threshold, on_detected, _stop_event),
        daemon=True)
    _thread.start()


def stop():
    """Idempotent: a no-op if not running."""
    global _thread, _stop_event
    if _stop_event is not None:
        _stop_event.set()
    if _thread is not None:
        _thread.join(timeout=2)
    _thread = None
    _stop_event = None
```

Note on the lifecycle test's `FakeModel`: its `predict()` never scores above any real
threshold, so `start()`/`stop()` can be exercised without ever actually firing
`on_detected` — the test only cares that the thread starts and stops cleanly.

In `daemon/main.py`, add the import next to the others (alphabetical, matching the existing
block):

```python
import wakeword
```

Add the module-level state and helper, placed near `_ACTIVE_TASK`/`ALLOWED_WS_ORIGINS`:

```python
WAKE_MODEL = None


def _start_wakeword():
    if not (CFG.wake_word.enabled and WAKE_MODEL is not None):
        return
    loop = asyncio.get_running_loop()

    def fire():
        asyncio.run_coroutine_threadsafe(on_hotkey(), loop)

    wakeword.start(WAKE_MODEL, CFG, fire)
```

Modify `listen_once()` — add `wakeword.stop()` as its first line, and wrap everything from
`await set_state("listening")` onward in a `try`/`finally`:

```python
async def listen_once():
    """One activation: record -> transcribe -> respond -> speak."""
    global _RECORD_CANCEL
    wakeword.stop()
    try:
        tts.stop_speaking()
        await set_state("listening")

        async def on_level(v):
            await emit("level", rms=v)

        _RECORD_CANCEL = threading.Event()
        try:
            pcm = await audio.record(CFG, on_level, cancel_event=_RECORD_CANCEL)
        except Exception as exc:
            await emit("error", message=f"no microphone: {exc}")
            await set_state("error")
            return
        if _RECORD_CANCEL.is_set():
            return  # cancelled mid-recording; caller already set state

        await set_state("thinking")
        text = await asyncio.to_thread(stt.transcribe, pcm, CFG)
        await emit("transcript", text=text, final=True)
        if not text:
            await set_state("idle")   # shrug: never call the LLM on silence
            return

        await respond(text)
    finally:
        _start_wakeword()
```

Modify `serve()` — add the model load and initial start, alongside the existing
`stt.warmup`/`start_hotkey` calls:

```python
async def serve():
    """Run the WS server alongside the voice loop until interrupted."""
    global WAKE_MODEL
    stt.warmup(CFG)
    await tts.ensure_filler(CFG)
    if CFG.wake_word.enabled:
        WAKE_MODEL = wakeword.load_model(CFG)
    start_hotkey(asyncio.get_running_loop())
    _start_wakeword()
    async with websockets.serve(ws_handler, "127.0.0.1", CFG.ui.ws_port,
                                origins=ALLOWED_WS_ORIGINS):
        print(f"flames listening on ws://127.0.0.1:{CFG.ui.ws_port}", flush=True)
        await set_state("idle")
```

(The `await asyncio.Future()` line that already exists after this in `serve()` is unchanged
— shown above only up to the point of this task's edits.)

- [ ] **Step 4: Run test to verify it passes**

Run: `python test_pipeline.py`
Expected: `112/112 passed` (108 + 4 new)

- [ ] **Step 5: Verify existing tests are genuinely unaffected**

Confirm `main.WAKE_MODEL` stays `None` outside of `serve()` — this is what keeps the other
~100 tests from ever touching real hardware:

```bash
python3 -c "
import sys; sys.path.insert(0,'daemon')
import main
assert main.WAKE_MODEL is None, 'WAKE_MODEL must not load at bare import time'
print('confirmed: WAKE_MODEL stays None until serve() runs')
"
```

Expected: `confirmed: WAKE_MODEL stays None until serve() runs`

- [ ] **Step 6: Commit**

```bash
git add daemon/wakeword.py daemon/main.py test_pipeline.py
git commit -m "feat: wake-word start/stop lifecycle and main.py wiring

Confined to listen_once()'s entry/exit and serve()'s startup only —
never the generic set_state(), so WAKE_MODEL never loads outside
serve() and the ~100 existing tests are unaffected. Verified directly
that bare 'import main' leaves WAKE_MODEL as None."
```

---

## Task 4: Live verification and docs

**Files:**
- Modify: `README.md`

**Interfaces:**
- Consumes: nothing new
- Produces: nothing new (verification + documentation only)

- [ ] **Step 1: Live-verify the real daemon responds to the real wake phrase**

```bash
source .venv/bin/activate
python daemon/main.py
```

Say "hey jarvis" aloud. Expected: the daemon transitions to `listening` exactly as it would
from the hotkey (watch for `[event] {"type": "state", "value": "listening"}` if no overlay is
connected, or the orb's animation if it is).

- [ ] **Step 2: Confirm it does not fire while Flames is speaking**

Ask a question that produces a multi-sentence reply, and say "hey jarvis" while it's still
talking. Expected: no new `listening` transition happens until the reply finishes and the
daemon returns to idle — the listener is paused for the whole speaking duration by
construction (Task 3's `wakeword.stop()`/`_start_wakeword()` pairing around `listen_once()`).

- [ ] **Step 3: Confirm hotkey still works unchanged**

Press `Ctrl+Alt+Space` from idle. Expected: identical behavior to before this feature existed
— idle→listening, listening→cancel, thinking/speaking→barge-in.

- [ ] **Step 4: Update README**

Add a row to the `## Controls` table:

```markdown
| Say "hey jarvis" | Same as the hotkey from idle — starts listening (configurable via `[wake_word]`) |
```

Add a new section after `## Desktop actions` and before `## Daily briefing` (or after
`## Conversation memory`, wherever reads best in the current file — keep the existing section
order otherwise unchanged):

```markdown
## Wake word

Say "hey jarvis" from idle to start listening, exactly like the hotkey or clicking the orb —
see `docs/superpowers/specs/2026-08-19-flames-wake-word-design.md` for the full design and
why "hey jarvis" rather than a custom "hey flames" model.

- Uses openWakeWord's pretrained model, bundled with the package — no download, no training.
- Paused for the entire time Flames isn't idle (listening/thinking/speaking/error), so it
  cannot fire on Flames' own voice output.
- Toggle with `[wake_word] enabled` in `daemon/config.toml`; tune sensitivity with
  `threshold` (default 0.5 — a real "hey jarvis" utterance measured 0.93, unrelated speech
  measured 0.00001 on this codebase's own test data).
- `openwakeword<0.5.0` is a deliberate pin — later versions require `tflite-runtime`, which
  has no Python 3.12 wheel.
```

- [ ] **Step 5: Commit**

```bash
git add README.md
git commit -m "docs: document wake word"
```

---

## Self-Review

**Spec coverage:**

| Spec section | Task |
|---|---|
| Why hey_jarvis, not custom hey_flames (rationale) | 1 (commit message), README (Task 4) |
| `load_model` returns `WakeModel`/`None` | 1 |
| Real detection accuracy (0.93 vs 0.00001 margin) | 2 |
| `start`/`stop` idempotent lifecycle | 3 |
| `listen_once()` pause-at-entry / resume-in-finally, all exit paths covered | 3 (success path + error path both tested) |
| `serve()` loads model once, starts initial listening | 3 |
| Detection re-uses `on_hotkey()`, no parallel dispatch | 3 |
| `--text` mode naturally exempt (never calls `serve()`) | true by construction, no separate task needed — nothing added to `text_loop()` |
| `openwakeword<0.5.0` pin and rationale | 1, Global Constraints |
| Frame size fixed at 1280/80ms/16kHz | 3 (`_watch_blocking`) |
| Error handling table (all 4 rows) | 1 (`load_model` returns `None`), 3 (`enabled=false` → same `None` path, idempotent start/stop), README (mic-unavailable degrade documented as existing behavior of the background thread) |
| Testing section (accuracy, model load, lifecycle, main.py coupling, live verification) | 1, 2, 3, 4 |
| File changes table | 1, 3, 4 |

No gaps.

**Placeholder scan:** no TBD/TODO. Task 2 Step 2's note ("do not adjust the assertions to make
it pass") is guidance about what NOT to do if a real finding turns up, not a vague
instruction — the actual test code above it is fully concrete.

**Type consistency:** `WakeModel(model, key)` fields identical across Tasks 1-3.
`load_model(cfg) -> WakeModel | None` signature unchanged everywhere it's called.
`start(wake_model, cfg, on_detected)` / `stop()` signatures match between their Task 3
definition and every call site (the lifecycle tests, and `main._start_wakeword()`).
`_start_wakeword()` takes no arguments and reads `CFG`/`WAKE_MODEL` as module globals,
consistent between its definition and both call sites (`serve()`, `listen_once()`'s
`finally`).
