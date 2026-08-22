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
