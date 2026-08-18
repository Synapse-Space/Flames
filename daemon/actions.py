"""Desktop actions: open app, close app, lock screen.

No LLM in this file's decision path. Parsing is regex matching, resolution
only ever touches names already present in config.toml's [apps] table or
window titles wmctrl reports — never a raw substring of spoken text.
"""
import re
from dataclasses import dataclass


class ActionError(RuntimeError):
    pass


@dataclass
class Action:
    kind: str                    # "open" | "close" | "lock"
    target: str | None = None    # app name for open/close; None for lock
    window_ids: list | None = None  # resolved wmctrl window ids, close only


_OPEN_RE = re.compile(r"^\s*open\s+(.+?)\s*$", re.I)
_CLOSE_RE = re.compile(r"^\s*close\s+(.+?)\s*$", re.I)
_LOCK_RE = re.compile(r"^\s*lock(\s+(the\s+)?screen)?\s*$", re.I)


def parse_action(text):
    """Whole-transcript anchored matching, not keyword search — a sentence
    that merely mentions "open" or "close" must not parse as a command."""
    if _LOCK_RE.match(text):
        return Action(kind="lock")
    m = _OPEN_RE.match(text)
    if m:
        return Action(kind="open", target=m.group(1))
    m = _CLOSE_RE.match(text)
    if m:
        return Action(kind="close", target=m.group(1))
    return None
