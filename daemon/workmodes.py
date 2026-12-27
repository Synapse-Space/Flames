"""Spoken work modes: one phrase that runs several commands, from config.toml."""
import re
from types import SimpleNamespace

from commands import Command, CommandError, normalize
from places import squash

_MODE_RE = re.compile(
    r"start (?:the |my )?(?P<a>.+?)(?: mode)?|(?P<b>.+) mode", re.I)
_RESERVED = {"private", "public"}   # llm.private_command owns these


def match(text, cfg, dispatch):
    """`dispatch` is `async (str) -> str`: it runs one step as if spoken and
    raises CommandError if the step fails."""
    m = _MODE_RE.fullmatch(normalize(text))
    want = squash(m["a"] or m["b"]) if m else ""
    if not want or want in _RESERVED:
        return None
    for name, steps in vars(getattr(cfg, "work_modes", SimpleNamespace())).items():
        if squash(name) == want and isinstance(steps, list):
            return Command(lambda: _run(name, steps, cfg, dispatch))
    return None


async def _run(name, steps, cfg, dispatch):
    failed = []
    for step in steps:
        try:
            # a mode that starts itself, or another mode, could loop forever
            if match(step, cfg, dispatch):
                raise CommandError("A work mode can't start another one.")
            await dispatch(step)
        except Exception as exc:   # one broken step must not stop the rest
            print(f"work mode step {step!r} failed: {exc!r}", flush=True)
            failed.append(step)
    label = re.sub(r"[-_]+", " ", name).capitalize()
    if not steps:
        raise CommandError(f"{label} mode has no steps.")
    if len(failed) == len(steps):
        raise CommandError(f"{label} mode failed. None of its steps worked.")
    if failed:
        return f"{label} mode started, but this failed: {', '.join(failed)}."
    return f"{label} mode started."
