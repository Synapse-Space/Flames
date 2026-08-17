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
