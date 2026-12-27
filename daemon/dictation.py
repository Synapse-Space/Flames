"""Typing spoken words into the focused window.

That window may be a terminal, so only printable text is ever typed: no Enter,
no Tab, no key combinations. Running what was typed is left to the user.
"""
import re
import unicodedata

import system
from commands import Command, CommandError, normalize

_START_RE = re.compile(r"(?:start|begin|take) (?:a )?(?:dictation|dictating)", re.I)
_STOP_RE = re.compile(r"(?:stop|end|finish) (?:the )?(?:dictation|dictating)", re.I)

# "type hello" is a command, but "type annotations in Python explain" is about
# types. The two can't be told apart by grammar, so sentences opening with a
# common technical "type ..." phrase go to chat. Limits: an unlisted phrase gets
# typed (never submitted), and a listed one needs a pause or colon to be typed
# ("type: error in line two"), which is honoured as an explicit command.
_TYPE_RE = re.compile(r"type(?P<sep>\s*[:,]\s*|\s+)(?P<words>\S.*)", re.I)
_TOPIC_RE = re.compile(
    r"(?:annotations?|hints?|hinting|errors?|check(?:s|ing|ers?)?|inference|systems?|safety|"
    r"theory|class(?:es)?|cast(?:s|ing)?|coercion|conversions?|erasure|alias(?:es)?|"
    r"parameters?|variables?|arguments?|guards?|definitions?|declarations?|"
    r"(?:1|2|one|two|i|ii) (?:diabetes|errors?|civili[sz]ations?)|"
    r"[abco] (?:blood|personality|personalities|chargers?|cables?|ports?))\b", re.I)


def match(text, cfg, set_dictating):
    command = normalize(text)
    if _START_RE.fullmatch(command):
        return Command(lambda: _start(set_dictating))
    if not re.match(r"type\b", command, re.I):
        return None
    # normalize only trims the ends, so its result locates the command in the
    # original, whose ending ("?", "thank you") is part of what to type
    raw = " ".join(text.split())
    m = _TYPE_RE.fullmatch(raw[raw.index(command):])
    if not m or not any(c.isalnum() for c in m["words"]):
        return None
    if m["sep"].isspace() and _TOPIC_RE.match(m["words"]):
        return None
    return Command(lambda: _type_once(m["words"]))


def is_stop(text):
    return bool(_STOP_RE.fullmatch(normalize(text)))


async def type_text(text):
    """Type one dictated utterance, with a space so the next one doesn't join it."""
    if text := _clean(text):
        await _type(text + " ")


async def _start(set_dictating):
    await _check_target()
    set_dictating(True)
    return "Dictating. Say stop dictation when you're done."


async def _type_once(words):
    await _type(_clean(words))
    return "Typed."


def _clean(text):
    """One line without control, format or unassigned characters (Unicode C*)."""
    return "".join(c for c in " ".join(text.split()) if unicodedata.category(c)[0] != "C")


async def _check_target():
    if await system.is_locked():
        raise CommandError("I can't type while the screen is locked.")
    await system.active_window()


async def _type(text):
    await _check_target()
    # on stdin, so the words never show up in the process list
    await system.run_tool(
        ["xdotool", "type", "--clearmodifiers", "--delay", "12", "--file", "-"],
        "I couldn't finish typing that.", stdin=text.encode(errors="ignore"),
        timeout=system.TIMEOUT_S + 0.05 * len(text))
