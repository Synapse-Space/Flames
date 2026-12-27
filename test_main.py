"""Routing, confirmation and activation checks for main.py. No mic, speaker,
window, model or network is touched. Run: python test_main.py"""
import asyncio
import inspect
import os
import subprocess
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "daemon"))
import main
from commands import Command, CommandError, is_affirmative


class Patch:
    """Set attributes for one test, then restore them."""
    def __init__(self, *triples):
        self.triples = triples

    def __enter__(self):
        self.saved = [(o, n, getattr(o, n)) for o, n, _ in self.triples]
        for o, n, v in self.triples:
            setattr(o, n, v)

    def __exit__(self, *a):
        for o, n, v in self.saved:
            setattr(o, n, v)


async def quiet(*a, **kw):
    pass


def reset():
    main._clear_followups()
    main._ACTIVE_TASK = None
    main.STATE = "idle"
    main._LISTEN_LOCK = asyncio.Lock()


async def say(text):
    return await main.respond(text, speak_aloud=False)


def llm_spy(calls):
    async def stream(messages):
        calls.append(messages[-1]["content"])
        yield "chat"
    return stream


def one_command(log, confirm=None, needs=False):
    async def run():
        log.append("ran")
        return "Done."

    async def ask():
        raise main.desktop.NeedsConfirm("Really?", run)
    return lambda t: Command(ask if needs else run, confirm) if t == "go" else None


def test_affirmative_is_the_whole_reply():
    for yes in ("yes", "Yeah.", "yes, close it", "yeah, close it please", "sure thing",
                "go ahead and close it", "Yes, run the tests.", "do it"):
        assert is_affirmative(yes), yes
    for no in ("no", "yes but actually no", "yes wait actually don't", "yeah never mind",
               "Yes, what's the weather tomorrow?", "Confirm my dentist appointment", ""):
        assert not is_affirmative(no), no


async def test_confirmation_runs_only_after_yes():
    for kw in ({"confirm": "Really?"}, {"needs": True}):
        log = []
        with Patch((main, "match_command", one_command(log, **kw))):
            assert await say("go") == "Really?" and log == []
            assert await say("Yes.") == "Done." and log == ["ran"]
            await say("go")
            assert "cancel" in (await say("what time is it")).lower()
            assert log == ["ran"] and main._PENDING is None


async def test_stale_yes_does_nothing():
    log, chat = [], []
    with Patch((main, "match_command", one_command(log, "Really?")),
               (main, "_stream_with_fallback", llm_spy(chat))):
        await say("go")
        run, _ = main._PENDING
        main._PENDING = (run, time.monotonic() - 1)
        await say("yes")
        assert log == [] and chat == ["yes"]
        await say("go")
        await main.handle_client_message({"type": "cancel"})
        await say("yes")
        assert log == [], "cancel must drop the open question"


async def test_failures_are_spoken_and_state_recovers():
    async def known():
        raise CommandError("Nope.")

    async def crash():
        raise ValueError("bug")
    for run, want in ((known, "Nope."), (crash, "Sorry")):
        with Patch((main, "match_command", lambda t: Command(run)),
                   (traceback, "print_exc", lambda: None)):
            assert want in await say("x") and main.STATE == "idle"


async def test_chat_is_not_swallowed_by_commands():
    for text in ("What is a mutex and why does it matter?", "Close the deal with Acme.",
                 "I should run tests more often.", "Play devil's advocate.",
                 "Remind me why we use locks.", "How does Bluetooth work?",
                 "Tell me about the history of Chrome.", "Next question."):
        assert main.match_command(text) is None, text


async def test_every_family_is_reachable_through_main():
    for text in ("Set a timer for 5 minutes.", "Search for python queues.", "Volume up.",
                 "Git status of flames.", "Start work.", "Lock the screen.",
                 "Minimize Chrome.", "Open flames in terminal.", "Start dictation.",
                 "Hey Jarvis, open Chrome, please.", "Take a screenshot."):
        assert main.match_command(text) is not None, text


def test_children_never_inherit_cloud_credentials():
    os.environ["FLAMES_CLOUD_KEY"] = os.environ["FLAMES_CLOUD_BASE_URL"] = "x"
    main.drop_credentials()
    out = subprocess.run(["env"], capture_output=True, text=True).stdout
    assert "FLAMES_CLOUD" not in out


async def test_config_work_mode_steps_are_all_known():
    for steps in vars(main.CFG.work_modes).values():
        for step in steps:
            assert main.match_command(step) is not None, step


async def test_work_mode_steps_cannot_skip_confirmation():
    log = []
    for kw in ({"confirm": "Really?"}, {"needs": True}):
        with Patch((main, "match_command", one_command(log, **kw))):
            try:
                await main._dispatch_step("go")
                assert False, "must refuse"
            except CommandError:
                pass
    assert log == []


async def test_dictation_types_until_stopped():
    typed, chat = [], []

    async def fake_type(text):
        typed.append(text)
    with Patch((main.dictation, "type_text", fake_type),
               (main, "_stream_with_fallback", llm_spy(chat))):
        main._set_dictating(True)
        await say("Close Firefox.")
        assert typed == ["Close Firefox."] and chat == []
        await say("Stop dictation.")
        assert not main._DICTATING and typed == ["Close Firefox."]


def listening(log, texts):
    """Fakes for a whole activation: each recording yields the next text."""
    texts = iter(texts)

    async def record(cfg, on_level, cancel_event=None):
        log.append("record")
        return b""
    return Patch((main.audio, "record", record), (main.tts, "speak", quiet),
                 (main.stt, "transcribe", lambda pcm, cfg: next(texts, "")),
                 (main.wakeword, "stop", lambda: log.append("disarm")),
                 (main, "_start_wakeword", lambda: log.append("arm")))


async def test_question_reopens_the_mic_for_its_answer():
    log = []
    with listening(log, ["go", "yes"]), \
            Patch((main, "match_command", one_command(log, "Really?"))):
        await main.listen_once()
        assert log == ["disarm", "record", "record", "ran", "arm"], log
    log.clear()
    with listening(log, ["go", ""]), \
            Patch((main, "match_command", one_command(log, "Really?"))):
        await main.listen_once()
        assert "ran" not in log and main._PENDING is None


async def test_barge_in_never_rearms_wake_word_mid_recording():
    log = []
    release = asyncio.Event()

    async def slow_cleanup(text, speak_aloud=True):
        await main.set_state("thinking")
        try:
            await asyncio.sleep(60)
        finally:
            await asyncio.sleep(0.05)   # like a closing HTTP stream

    async def record(cfg, on_level, cancel_event=None):
        log.append("record")
        if log.count("record") == 2:
            await release.wait()
        return b""
    with listening(log, ["hello"]), Patch((main, "respond", slow_cleanup),
                                          (main.audio, "record", record)):
        await main.on_hotkey()
        await asyncio.sleep(0.05)
        assert main.STATE == "thinking"
        await main.on_hotkey()
        await asyncio.sleep(0.2)
        assert log == ["disarm", "record", "arm", "disarm", "record"], log
        release.set()
        await main._ACTIVE_TASK
        assert log[-1] == "arm"


async def test_wake_word_only_starts_and_respects_the_lock_screen():
    log = []

    async def locked():
        return True

    async def unlocked():
        return False

    async def fake_listen():
        log.append("listen")
        await asyncio.sleep(0.05)
    with Patch((main, "listen_once", fake_listen), (main.wakeword, "stop", lambda: None),
               (main, "_start_wakeword", lambda: log.append("arm"))):
        with Patch((main.system, "is_locked", locked)):
            await main.on_wake()
            assert log == ["arm"], "locked: ignore, but stay armed"
        log.clear()
        with Patch((main.system, "is_locked", unlocked)):
            await asyncio.gather(*(main.on_wake() for _ in range(3)))
            await main.on_wake()
            assert log == ["listen"], log
            await main._ACTIVE_TASK


async def test_reminder_waits_for_conversation_and_reports_total_failure():
    log = []

    async def busy():
        await asyncio.sleep(0.05)
        log.append("talk done")

    async def speak(text, cfg, on_level):
        log.append(text)

    async def broken(text, cfg, on_level):
        raise RuntimeError("no audio")

    async def no_popup(*a, **kw):
        raise FileNotFoundError
    fakes = Patch((asyncio, "create_subprocess_exec", no_popup),
                  (main.wakeword, "stop", lambda: None), (main, "_start_wakeword", lambda: None))
    with fakes, Patch((main.tts, "speak", speak)):
        main._ACTIVE_TASK = asyncio.ensure_future(busy())
        await main.announce("Call the bank")
        assert log == ["talk done", "Call the bank"], log
    with fakes, Patch((main.tts, "speak", broken)):
        try:
            await main.announce("x")
            assert False, "must raise so the reminder is kept"
        except RuntimeError:
            pass


if __name__ == "__main__":
    main.emit = quiet
    failed = 0
    for name, fn in [(n, f) for n, f in list(globals().items()) if n.startswith("test_")]:
        async def go():
            reset()
            if inspect.iscoroutinefunction(fn):
                await fn()
            else:
                fn()
        try:
            asyncio.run(go())
            print(f"  ok   {name}")
        except Exception:
            failed += 1
            print(f"  FAIL {name}")
            traceback.print_exc()
    print("test_main:", f"{failed} failed" if failed else "ok")
    sys.exit(bool(failed))
