# Flames — Wake Word ("hey jarvis")

**Date:** 2026-08-19
**Scope:** Always-on wake-word activation alongside the existing hotkey, using openWakeWord's
pretrained `hey_jarvis` model. Explicitly deferred back in the v1 design doc; this closes
that gap.
**Out of scope:** a custom "hey flames" model (see rationale below), barge-in via wake word
(idle-only trigger, same as clicking the orb), any change to the hotkey's own behavior.

## Goal

Say "hey jarvis" from idle and Flames starts listening, exactly as if you'd pressed the
hotkey or clicked the orb. The hotkey remains fully functional and unchanged.

Success criteria:

1. Saying "hey jarvis" while idle transitions to `listening`, identical to the hotkey path.
2. The listener is inactive (not consuming mic or CPU) whenever the daemon isn't idle —
   listening, thinking, speaking, and error states all pause it.
3. `openwakeword` missing or failing to load degrades to hotkey-only, never crashes the
   daemon.
4. The ~100 existing tests are unaffected — the wake-word model never loads outside `serve()`.

## Why "hey jarvis," not a custom "hey flames" model

Investigated first and rejected: training a custom openWakeWord model for "hey flames" hits
real, currently-unresolved friction on this machine's Python 3.12 — the training pipeline's
pinned `torch==1.13.1` has no Python 3.12 wheels at all, the maintainers' own training
notebook has open GitHub issues (filed 2026) about this exact breakage, and the recommended
training data scale (20,000–100,000+ synthetic clips per the library's own config template)
is a real time investment with no documented CPU timing to plan against. One report exists of
a user spending "the better part of a week" on this exact combination without landing a
production-quality model.

The pretrained `hey_jarvis` model ships bundled in the package as `.onnx` — no download step,
no training, no `tflite-runtime` dependency (confirmed: the base `pip install openwakeword`
resolves cleanly on this machine's Python 3.12.3 with only `onnxruntime`/`scipy`/
`scikit-learn`/`requests`/`tqdm`). Verified with real synthesized audio before committing to
this design: a piper-synthesized "hey jarvis" utterance scores 0.93 against the model; an
unrelated sentence ("what is a mutex...") scores 0.00001. That margin is wide enough for a
0.5 threshold to work reliably.

## Architecture

Confined to exactly two integration points in `daemon/main.py` — deliberately **not** the
generic `set_state()` function, which dozens of existing tests call indirectly through
`respond()`. Hooking wake-word pause/resume into `set_state()` would spin up a real background
mic-listening thread across most of the existing test suite. Instead:

```
serve() startup:
    load the model once (WAKE_MODEL), start listening — alongside stt.warmup()/start_hotkey()

listen_once():
    wakeword.stop()   <- pause at entry, before anything else
    try:
        ... existing logic, entirely unchanged ...
    finally:
        resume listening   <- runs on every exit path (success, error, cancel, empty transcript)
```

A detection callback re-uses `on_hotkey()` directly rather than introducing a parallel
dispatch path. Since the listener only ever runs while the daemon is idle (by construction —
`listen_once()` always pauses it first), a firing detection always lands on `on_hotkey()`'s
`idle` branch, which starts listening — identical effect to the hotkey or clicking the orb.

`--text` mode never calls `serve()`, so it never loads the model or starts a listener — no mic
tap when there's no mic use case at all.

**Barge-in remains hotkey-only**, per the design decision: the wake-word listener is paused
the entire time Flames is speaking, so it structurally cannot fire during TTS output — there
is no echo/false-trigger risk to design around, because the listener isn't running then.

## Components

### `daemon/wakeword.py`

**`WakeModel`** — a small dataclass pairing an `openwakeword.model.Model` instance with the
exact dict key its `.predict()` call uses (observed as e.g. `"hey_jarvis_v0.1"` — read
dynamically from the loaded model rather than hardcoded, since the pretrained filenames carry
a version suffix that could change):

```python
@dataclass
class WakeModel:
    model: object
    key: str
```

**`load_model(cfg) -> WakeModel | None`** — filters
`openwakeword.get_pretrained_model_paths()` for `cfg.wake_word.model`, constructs
`openwakeword.model.Model(wakeword_model_paths=paths)` (no `inference_framework` kwarg — it's
inferred from the `.onnx` extension automatically, confirmed by direct testing; passing it
raises `TypeError` on this package version), reads the resulting key from
`model.models.keys()`. Returns `None` on any exception — missing package, no matching
pretrained model, or a load failure — so callers degrade rather than crash.

**`start(wake_model, cfg, on_detected)` / `stop()`** — module-level `threading.Thread` +
`threading.Event`, mirroring `audio.py`'s existing capture pattern:

```python
def _watch_blocking(wake_model, threshold, on_detected, stop_event):
    import queue
    import numpy as np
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
```

`start()`/`stop()` are both idempotent — calling `start()` while already running, or `stop()`
while already stopped, is a safe no-op. This matters because barge-in cancels an in-flight
`listen_once()` task via `asyncio.Task.cancel()`; the cancelled task's `finally` block still
runs during unwinding (confirmed Python behavior — `finally` executes even under
`CancelledError`), calling `start()` again right as the new `listen_once()` call's entry calls
`stop()` again. Both orderings are safe given the idempotent guards.

**Frame size is fixed at 1280 samples (80ms @ 16kHz)** — openWakeWord's expected input shape,
confirmed by direct testing (mismatched frame sizes were not tested and are not assumed to
work).

### `daemon/main.py`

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

`serve()` gains, alongside its existing `stt.warmup(CFG)` / `start_hotkey(...)` calls:

```python
global WAKE_MODEL
if CFG.wake_word.enabled:
    WAKE_MODEL = wakeword.load_model(CFG)
_start_wakeword()
```

`listen_once()` gains a `wakeword.stop()` at its very first line and a `finally: _start_wakeword()`
wrapping its entire existing body — no other line of `listen_once()`'s current logic changes.

### `config.toml`

```toml
[wake_word]
enabled = true
model = "hey_jarvis"
threshold = 0.5
```

### `requirements.txt`

```
openwakeword<0.5.0
```

**Upper-bounded, not just floored.** Checked PyPI directly: `openwakeword>=0.5.0` (0.5.0,
0.5.1, 0.6.0) all declare `tflite-runtime<3,>=2.8.0 ; platform_system == "Linux"` as a **hard,
non-optional** dependency on Linux — not gated behind the `[full]` extra like the training
stack is. Since `tflite-runtime` has no Python 3.12 wheel, that would reintroduce exactly the
fragility this design chose the onnx-only path to avoid, on any machine/Python combination
where pip resolves a newer version. Pinning `<0.5.0` guarantees the base install never pulls
in `tflite-runtime` at all, regardless of environment — pip's resolver reaching 0.4.0
unprompted on this exact machine is what surfaced this in the first place, not something to
rely on happening again by chance elsewhere.

## Error handling

| Failure | Behaviour |
|---|---|
| `openwakeword` not installed, or model load raises | `load_model` returns `None`; `_start_wakeword()`'s guard makes every call a no-op — hotkey and click-to-activate remain fully functional |
| `[wake_word] enabled = false` | Same code path, `WAKE_MODEL` stays `None`, never starts |
| A detection fires exactly as state is transitioning away from idle | Harmless — `on_hotkey()`'s branches are already designed to be safe regardless of exact timing (this is the same property that already makes hotkey presses safe during barge-in) |
| Mic device unavailable for the wake-word stream | `sd.RawInputStream` raises inside the background thread; the thread exits, no detection ever fires again until the daemon restarts — degrades to hotkey-only, doesn't crash the daemon (the exception is confined to the background thread) |

## Testing

Extends `test_pipeline.py`:

1. **Real detection accuracy** (integration, no mocking of the model): a piper-synthesized
   "hey jarvis" utterance scores above threshold; a piper-synthesized unrelated sentence
   scores far below it. Uses the exact technique already validated manually during this
   design.
2. **Model load**: `load_model` returns a `WakeModel` with a real `.model` and non-empty
   `.key` for the configured pretrained name; returns `None` for a bogus model name.
3. **Start/stop lifecycle**: `start()` followed by `stop()` leaves no lingering thread;
   calling either twice in a row doesn't raise.
4. **`main.py` coupling** (monkeypatched, no real hardware): `wakeword.start`/`wakeword.stop`
   replaced with call-recording fakes; a fake `listen_once()`-style invocation proves
   `stop()` is called before the body runs and `start()` after, on both the success and the
   exception path.
5. **Live verification** (manual, same as every other hardware-facing piece in this project):
   run the real daemon, say "hey jarvis" aloud, confirm it starts listening exactly like the
   hotkey does; confirm it does *not* fire while Flames is mid-reply.

## File changes

| File | Change |
|---|---|
| `daemon/wakeword.py` | New. `WakeModel`, `load_model`, `start`, `stop`, `_watch_blocking`. |
| `daemon/main.py` | `WAKE_MODEL` global, `_start_wakeword()` helper, hooked into `serve()` and `listen_once()`. |
| `daemon/config.toml` | New `[wake_word]` table. |
| `requirements.txt` | `openwakeword<0.5.0` — see the constraint note above, this bound is load-bearing. |
| `test_pipeline.py` | New tests per the Testing section above. |
| `README.md` | Document the wake phrase and the `enabled`/`threshold` knobs. |

## Deliberate omissions

| Omitted | Add when |
|---|---|
| Custom "hey flames" model | If openWakeWord's training pipeline gets fixed for current Python/torch versions upstream, or if the "hey jarvis" name mismatch genuinely bothers daily use enough to justify the multi-day investment measured during this design's research |
| Barge-in via wake word | Never without solving the echo/false-trigger problem properly (acoustic echo cancellation) — the current design sidesteps it by construction rather than by choice, and that constraint should stay documented if this is ever revisited |
| Wake-word confidence tuning UI | If 0.5 proves wrong in practice; it's a single config value, trivial to adjust without a UI |
