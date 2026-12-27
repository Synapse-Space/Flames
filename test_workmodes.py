"""Work mode commands. Run: python test_workmodes.py"""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).parent / "daemon"))
import config
import workmodes
from commands import CommandError

CFG = NS(work_modes=NS(**{
    "work": ["open code", "open chrome", "open terminal"],
    "deep-focus": ["mute"],
    "loop": ["start loop", "start work mode", "mute"],
    "broken": ["open chrome"], "empty": [], "private": ["mute"]}))
DONE = []


async def dispatch(step):
    if step == "open chrome":
        raise CommandError("Chrome isn't installed.")
    if step == "open terminal":
        await asyncio.sleep(0)
    DONE.append(step)
    return "ok"


async def crash(step):
    raise OSError("unexpected")


def say(text, fn=dispatch):
    DONE.clear()
    cmd = workmodes.match(text, CFG, fn)
    assert cmd is not None, f"not matched: {text}"
    assert DONE == [], "match must have no side effects"
    try:
        return asyncio.run(cmd.run())
    except CommandError as exc:
        return f"ERR {exc}"


if __name__ == "__main__":
    for said in ("start work", "Start work mode.", "work mode",
                 "Hey Jarvis, start my work mode please"):
        assert say(said) == "Work mode started, but this failed: open chrome.", said
        assert DONE == ["open code", "open terminal"], DONE
    assert say("deep focus mode") == "Deep focus mode started."
    assert "start loop, start work mode" in say("start loop") and DONE == ["mute"]
    assert say("broken mode").startswith("ERR Broken mode failed")
    assert say("start work", crash).startswith("ERR Work mode failed")
    assert "no steps" in say("start empty")
    for said in ("private mode", "public mode", "start private mode", "start",
                 "start working on the essay", "start work on the essay", "mode",
                 "I start work at nine", "party mode", "start firefox", "work", ""):
        assert workmodes.match(said, CFG, dispatch) is None, said
    assert workmodes.match("start work", NS(), dispatch) is None
    assert workmodes.match("start work", config.load_config(), dispatch)
    print("test_workmodes: ok")
