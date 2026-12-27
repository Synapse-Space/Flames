"""Dictation, with every subprocess faked. Run: python test_dictation.py"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "daemon"))
import dictation
from commands import CommandError

typed, argvs, dictating = [], [], []
desk = {}


class FakeProc:
    returncode = None

    def __init__(self, argv):
        self.argv = argv

    async def communicate(self, stdin=None):
        out, self.returncode = b"", 0
        if self.argv[0] == "gdbus":
            out = desk["locked"]
        elif self.argv[1] == "getactivewindow":
            out, self.returncode = desk["window"], 0 if desk["window"] else 1
        else:
            typed.append(stdin.decode())
            self.returncode = desk["type_exit"]
        return out, None


async def spawn(*argv, **kwargs):
    argvs.append(argv)
    return FakeProc(argv)


asyncio.create_subprocess_exec = spawn


def reset(locked=b"(false,)\n", window=b"42\n", type_exit=0):
    desk.update(locked=locked, window=window, type_exit=type_exit)
    for log in (typed, argvs, dictating):
        log.clear()


def match(text):
    return dictation.match(text, None, dictating.append)


def run(coro):
    try:
        return asyncio.run(coro)
    except CommandError as exc:
        return f"ERR {exc}"


def test_type_once():
    for text, want in (
            ("Type Hello, World!", "Hello, World!"), ("type git status", "git status"),
            ("Hey Jarvis, please type How are you?", "How are you?"),
            ("Type thank you.", "thank you."), ("type: error in line two", "error in line two"),
            ("Type, hint number one", "hint number one"), ("type caf\u00e9 \u20b950", "caf\u00e9 \u20b950"),
            ("type a type of thing", "a type of thing"),
            ("type rm -rf x\nls\r\tid", "rm -rf x ls id"),
            ("type a\x1b[Ab\x00\x03\x08\x7f\x9b\u2028c\u202e", "a[Ab c")):
        reset()
        assert run(match(text).run()) == "Typed.", text
        assert typed == [want], (text, typed)
        assert argvs[-1] == ("xdotool", "type", "--clearmodifiers", "--delay", "12", "--file", "-")


def test_chat_is_left_alone():
    reset()
    for text in ("type annotations in Python explain", "Type hints vs. type checking?",
                 "type 2 diabetes symptoms", "type C chargers", "type", "Type.", "type ...",
                 "typed languages", "typewriter history", "what type is this", "types of cheese",
                 "stop dictation", "what is dictation", "start dictation software review"):
        assert match(text) is None, text
    assert not argvs


def test_dictation_mode():
    for text in ("Start dictation.", "take dictation", "Jarvis, start dictating please"):
        reset()
        assert run(match(text).run()).startswith("Dictating") and dictating == [True], text
    for text in ("Stop dictation.", "end dictation", "Please stop dictating."):
        assert dictation.is_stop(text), text
    for text in ("stop", "stop dictation software from starting", "we should stop dictation"):
        assert not dictation.is_stop(text), text
    reset()
    run(dictation.type_text("Hello there."))
    run(dictation.type_text(" New\nline\x07 "))
    run(dictation.type_text("\n\x1b\t"))
    assert "".join(typed) == "Hello there. New line ", typed


def test_refusals():
    for state, want in (({"locked": b"(true,)"}, "locked"), ({"locked": b"?"}, "locked"),
                        ({"window": b""}, "no active window"), ({"window": b"0"}, "no active window")):
        reset(**state)
        for coro in (dictation.type_text("x"), match("type x").run(), match("start dictation").run()):
            reply = run(coro)
            assert reply.startswith("ERR") and want in reply, (state, reply)
        assert not typed and not dictating
    reset(type_exit=1)
    assert run(match("type x").run()) == "ERR I couldn't finish typing that."


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print(f"ok {name}")
