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
