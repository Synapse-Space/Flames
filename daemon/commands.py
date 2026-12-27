"""Shared contract for spoken commands.

Every command module exposes `match(text, cfg) -> Command | None`. `match` only
recognises a sentence: it must have no side effects, and must return None for
anything that isn't clearly its command so ordinary chat still reaches the LLM.
Work happens in `Command.run`, an async callable returning the sentence to
speak. Failures the user should hear raise CommandError.
"""
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass


class CommandError(RuntimeError):
    """The message is spoken aloud, so write it as a short sentence."""


@dataclass
class Command:
    run: Callable[[], Awaitable[str]]
    confirm: str | None = None   # when set, spoken as a question before run()


_LEAD_RE = re.compile(
    r"^(?:(?:hey|ok|okay)\s+jarvis|jarvis|(?:can|could|would|will) you|please|and|then)\b[\s,]*",
    re.I)
_TAIL_RE = re.compile(r"(?:[\s,]+(?:please|for me|thanks|thank you))+$", re.I)


def normalize(text):
    """Strip what Whisper and politeness add around a command.

    "Hey Jarvis, please open Firefox." -> "open Firefox". Case is preserved:
    match with re.I.
    """
    text = " ".join(text.split()).strip(" .,!?")
    while (stripped := _LEAD_RE.sub("", text)) != text:
        text = stripped
    return _TAIL_RE.sub("", text).strip(" .,!?")


_YES = r"(?:yes|yeah|yep|yup|sure|ok|okay|confirm|do it|go ahead)"
# Only words that can pad out a yes. Anything else ("yes, what's the weather",
# "confirm my dentist appointment") is a new sentence, not consent.
_PAD = (r"(?:yes|yeah|sure|ok|okay|please|thing|do|it|them|now|go|ahead|and|then|"
        r"close|quit|run|turn|off|the|that|this|all|tests?|windows?|confirm|jarvis|flames)")
_AFFIRMATIVE_RE = re.compile(rf"{_YES}(?:[\s,]+{_PAD})*", re.I)


def is_affirmative(text):
    """The whole reply must be a yes, not merely start with one."""
    return bool(_AFFIRMATIVE_RE.fullmatch(" ".join(text.split()).strip(" .,!")))
