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


import subprocess


def parse_wmctrl_output(raw):
    windows = []
    for line in raw.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 4:
            continue
        window_id, _desktop, _host, title = parts
        windows.append((window_id, title))
    return windows


def match_windows(target, windows):
    t = target.lower()
    return [(wid, title) for wid, title in windows if t in title.lower()]


def run_wmctrl_list():
    try:
        result = subprocess.run(["wmctrl", "-l"], capture_output=True,
                                text=True, check=True)
    except FileNotFoundError:
        raise ActionError("I can't do that — wmctrl isn't installed")
    except subprocess.CalledProcessError:
        raise ActionError("couldn't list windows")
    return parse_wmctrl_output(result.stdout)


def resolve_open(cfg, target):
    apps = vars(cfg.apps)
    command = apps.get(target.lower())
    if command is None:
        raise ActionError(f"I don't have {target} configured")
    return command


def resolve_close(target):
    windows = match_windows(target, run_wmctrl_list())
    if not windows:
        raise ActionError(f"{target} isn't open")
    return windows


_YES_RE = re.compile(
    r"^\s*(yes|yeah|yep|sure|do it|confirm|go ahead)\s*[.!]?\s*$", re.I)


def is_affirmative(text):
    return bool(_YES_RE.match(text))
