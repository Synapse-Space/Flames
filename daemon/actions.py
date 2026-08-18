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


RELIABLY_MARKS_TITLE = {"gedit", "gimp", "libreoffice", "code"}

_UNSAVED_MARKERS = ("*", "•", "(modified)", "unsaved")


def looks_unsaved(title):
    lowered = title.lower()
    return any(marker in lowered for marker in _UNSAVED_MARKERS)


def should_confirm_close(target, titles):
    """Three-way policy:
    1. any matched window's title looks unsaved -> confirm
    2. no marker, and target is known to mark titles reliably -> skip confirm
    3. no marker, target unknown -> confirm (the heuristic is blind here,
       so silence is not evidence of safety)
    """
    if any(looks_unsaved(t) for t in titles):
        return True
    if target.lower() in RELIABLY_MARKS_TITLE:
        return False
    return True
