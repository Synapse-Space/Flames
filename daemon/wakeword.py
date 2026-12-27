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


import contextlib
import queue
import threading
import time

import numpy as np

_thread = None
_stop_event = None


FRAME = 1280          # 80 ms at 16 kHz, openWakeWord's native step
FLUSH_FRAMES = 25     # 2 s: longer than the model's ~1.3 s feature window


def flush(wake_model):
    """Push silence through the detector so it forgets what it last heard.

    The model scores a sliding window that outlives stop()/start(). Without
    this, the phrase that triggered one activation scores ~1.0 again on the
    next start and reopens the mic with nobody speaking. Model.reset() is not
    enough: it clears past scores, not the audio features behind them.
    """
    silence = np.zeros(FRAME, dtype="<i2")
    for _ in range(FLUSH_FRAMES):
        wake_model.model.predict(silence)


RETRY_S = 3       # between attempts to reopen a mic that failed
STALL_S = 3       # a stream that delivers nothing for this long is dead


def _watch_blocking(wake_model, threshold, on_detected, stop_event, on_error=None):
    """Keep listening through mic failures. An audio-service restart or an
    unplugged headset must not leave Flames permanently deaf."""
    failed = False
    while not stop_event.is_set():
        try:
            return _watch_once(wake_model, threshold, on_detected, stop_event)
        except Exception as exc:
            print(f"wake word: mic unavailable, retrying: {exc}", flush=True)
            if not failed and on_error is not None:
                on_error()   # once per outage, not once per retry
            failed = True
        if stop_event.wait(RETRY_S):
            return
        with contextlib.suppress(Exception):
            # PortAudio lists devices once, at init: without this it keeps
            # looking for the ones that went away.
            import sounddevice as sd
            sd._terminate()
            sd._initialize()


def _watch_once(wake_model, threshold, on_detected, stop_event):
    """Listens until the phrase is heard once, then exits. The caller re-arms
    with start() after handling it, so one utterance is one activation."""
    import sounddevice as sd

    flush(wake_model)
    q = queue.Queue()

    def callback(indata, frames, time_info, status):
        q.put(bytes(indata))

    with sd.RawInputStream(samplerate=16000, channels=1, dtype="int16",
                           blocksize=FRAME, callback=callback):
        heard_at = time.monotonic()
        while not stop_event.is_set():
            try:
                block = q.get(timeout=0.5)
            except queue.Empty:
                if time.monotonic() - heard_at > STALL_S:
                    raise RuntimeError("the mic stopped sending audio")
                continue
            heard_at = time.monotonic()
            frame = np.frombuffer(block, dtype="<i2")
            score = wake_model.model.predict(frame)[wake_model.key]
            if score > threshold and not stop_event.is_set():
                on_detected()
                return


def start(wake_model, cfg, on_detected, on_error=None):
    """Idempotent: a no-op if already running. Replaces a listener that has
    exited, whether from a detection or a mic error."""
    global _thread, _stop_event
    if _thread is not None and _thread.is_alive():
        return
    _stop_event = threading.Event()
    _thread = threading.Thread(
        target=_watch_blocking,
        args=(wake_model, cfg.wake_word.threshold, on_detected, _stop_event,
              on_error),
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
