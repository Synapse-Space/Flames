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
    r"^(?:(?:hey|ok|okay)\s+jarvis|jarvis|(?:can|could|would|will) you|please)\b[\s,]*",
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
