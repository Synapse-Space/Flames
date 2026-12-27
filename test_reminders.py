"""Timer and reminder checks. Run: python test_reminders.py"""
import asyncio
import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "daemon"))
import reminders as r
from commands import CommandError

CLOCK = [0.0]
r.now = lambda: CLOCK[0]


def at(day, hour, minute=0):
    return datetime(2026, 3, day, hour, minute).timestamp()


def say(text):
    cmd = r.match(text, None)
    assert cmd, f"not matched: {text}"
    return asyncio.run(cmd.run())


def fails(text):
    try:
        reply = say(text)
    except CommandError as exc:
        return str(exc)
    raise AssertionError(f"expected CommandError: {text} -> {reply}")


def reset():
    r.PATH.unlink(missing_ok=True)
    CLOCK[0] = at(10, 15)   # a Tuesday, 3 PM


def check_timers():
    for said, want in {
        "Set a timer for 5 minutes.": 300, "ten minute timer": 600,
        "timer for an hour and a half": 5400, "set a 90-second timer": 90,
        "Hey Jarvis, set a timer for twenty five minutes please": 1500,
        "start a timer for 1 hour and 20 minutes": 4800, "set a half hour timer": 1800,
        "set a timer for two and a half hours": 9000, "set an hour timer": 3600,
        "timer for half an hour": 1800, "set a timer for 1.5 hours": 5400,
        "set a timer for a minute and 30 seconds": 90, "timer 5 minutes": 300,
        "set a timer for a quarter of an hour": 900,
    }.items():
        reset()
        assert say(said).startswith("Timer set for "), said
        (item,) = r.load()
        assert item["due"] - CLOCK[0] == want, (said, item)
    reset()
    assert say("timer for an hour and a half") == "Timer set for 1 hour 30 minutes."
    for bad in ("set a timer for 0 minutes", "set a timer for minus 5 minutes",
                "set a timer for -5 minutes", "set a timer for 9000 hours",
                f"set a timer for {'9' * 350} hours", "set a timer",
                "set a timer for a while", "remind me to eat in 0 seconds"):
        fails(bad)
    assert len(r.load()) == 1


def check_reminders():
    T, W = 10, 11   # today, tomorrow
    for said, text, due in (
        ("remind me to call the bank in 20 minutes", "call the bank", at(T, 15, 20)),
        ("Remind me in 20 minutes to call the bank.", "call the bank", at(T, 15, 20)),
        ("remind me in an hour and a half to eat", "eat", at(T, 16, 30)),
        ("remind me at 5:30 pm to call Mom", "call Mom", at(T, 17, 30)),
        ("Remind me at 5.30 p.m. to call Mom.", "call Mom", at(T, 17, 30)),
        ("remind me to call Mom at 5.30 p.m.", "call Mom", at(T, 17, 30)),
        ("remind me to call Mom at 5 PM", "call Mom", at(T, 17)),
        ("remind me to call Mom at five thirty pm", "call Mom", at(T, 17, 30)),
        ("remind me to call Mom at 2 pm", "call Mom", at(W, 14)),
        ("remind me to call Mom at 3 pm", "call Mom", at(W, 15)),
        ("remind me to call Mom at 5", "call Mom", at(T, 17)),
        ("remind me to call Mom at 2", "call Mom", at(W, 2)),
        ("remind me to call Mom at 17:45", "call Mom", at(T, 17, 45)),
        ("remind me to call Mom at 08:00", "call Mom", at(W, 8)),
        ("remind me to call Mom at 12 am", "call Mom", at(W, 0)),
        ("remind me to call Mom at 12 pm", "call Mom", at(W, 12)),
        ("remind me to eat at noon", "eat", at(W, 12)),
        ("remind me to call Mom tomorrow at 5 pm", "call Mom", at(W, 17)),
        ("remind me to call Mom at 5 pm tomorrow", "call Mom", at(W, 17)),
        ("remind me tomorrow at 9 am to call Mom", "call Mom", at(W, 9)),
        ("remind me tomorrow morning at 9 to call Mom", "call Mom", at(W, 9)),
        ("remind me to call Mom tonight at 8", "call Mom", at(T, 20)),
        ("remind me to sleep tonight at 12", "sleep", at(W, 0)),
        ("remind me to look in the fridge at 6 pm", "look in the fridge", at(T, 18)),
        ("remind me to arrive at 5 in 20 minutes", "arrive at 5", at(T, 15, 20)),
        ("remind me to call Mom in the morning at 9", "call Mom", at(W, 9)),
        ("remind me to call Mom tomorrow in the evening at 7", "call Mom", at(W, 19)),
        ("remind me to call Mom at 5 in the evening", "call Mom", at(T, 17)),
        ("remind me to check in at 6 p.m.", "check in", at(T, 18)),
        ("remind me to log in in 10 minutes", "log in", at(T, 15, 10)),
        ("remind me at quarter to five to call Mom", "call Mom", at(T, 16, 45)),
        ("remind me to eat at half past five", "eat", at(T, 17, 30)),
        ("remind me to file it by Friday in 2 hours", "file it by Friday", at(T, 17)),
        ("remind me in 20 minutes to join the call at 5 pm", "join the call at 5 pm",
         at(T, 15, 20)),
        ("remind me about the meeting in 10 minutes", "the meeting", at(T, 15, 10)),
        ("set a reminder for 5 pm to call Mom", "call Mom", at(T, 17)),
        ("remind me in 2 days to pay rent", "pay rent", at(12, 15)),
        ("remind me to plan for Monday at 5 pm", "plan for Monday", at(T, 17)),
    ):
        reset()
        reply = say(said)
        (item,) = r.load()
        assert (item["text"], item["due"]) == (text, due), (
            said, item["text"], str(datetime.fromtimestamp(item["due"])))
        assert r.say_time(due, CLOCK[0]) in reply, reply
    reset()
    assert say("remind me to call Mom at 2 pm") == (
        "Okay, I'll remind you to call Mom, at 2 PM tomorrow.")
    CLOCK[0] = at(10, 0, 30)
    say("remind me to sleep tonight at 2")
    assert r.load()[0]["due"] == at(10, 2)
    reset()
    for bad in ("remind me to call Mom", "remind me to call Mom tomorrow",
                "remind me to call Mom on Friday at 5 pm", "remind me in 20 minutes",
                "remind me to call Mom at 5 pm on Friday",
                "remind me to call Mom the day after tomorrow at 5 pm",
                "remind me every day at 5 pm to stretch",
                "remind me to stretch every day at 5 pm", "remind me to eat at 25:00",
                "remind me to call Mom at 5 tomorrow", "remind me later to call Mom",
                "remind me on Friday to call Mom", "remind me to eat today at 1 pm",
                "remind me at 5 pm on Friday to call Mom", "remind me in a bit to eat"):
        fails(bad)
    assert r.load() == []


def check_chat():
    for said in ("remind me why we use locks", "I need a timer app", "remind me how to sort",
                 "remind me what a mutex is", "remind me about locks",
                 "remind me about what happened at 5 pm", "what is a timer",
                 "remind me in simple terms how to use git", "make a timer app in python",
                 "how do timers work in linux", "write a timer for my website",
                 "make a timer for my website", "cancel my subscription", "egg timer",
                 "she will remind me to call the bank in 20 minutes",
                 "the timer for 5 minutes is broken", "list my files", "5 minutes", "",
                 "remind me to " + "a in " * 3000):
        assert r.match(said, None) is None, said


def check_list_cancel():
    reset()
    assert say("list my reminders") == "You have no reminders."
    assert say("cancel the timer") == "You have no timers."
    say("remind me to call the bank at 5 pm")
    say("remind me to call the bank at 6 pm")
    say("remind me to buy milk in 10 minutes")
    say("set a timer for 5 minutes")
    say("set a timer for 90 seconds")
    CLOCK[0] += 30
    listed = say("What timers are running?")
    assert listed == ("You have 2 timers: a 1 minute 30 second timer with 1 minute left; "
                      "a 5 minute timer with 4 minutes 30 seconds left."), listed
    assert say("list my reminders").startswith("You have 3 reminders: buy milk at 3:10 PM;")
    assert "2 timers and 3 reminders" in say("show my timers and reminders")
    asked = fails("cancel my reminder to call the bank")
    assert "5 PM" in asked and "6 PM" in asked and "milk" not in asked, asked
    fails("cancel the timer")
    fails("cancel my reminder to walk the dog")
    assert len(r.load()) == 5
    say("cancel my reminder to call the bank at 5 p.m.")
    assert "call the bank at 6 PM" in say("cancel the bank reminder")
    say("cancel the 90 second timer")
    assert "5 minute" in say("cancel the timer")
    assert say("cancel all timers") == "You have no timers."
    assert say("cancel all reminders") == "Cancelled 1 reminder."
    assert r.load() == []


def check_storage():
    for junk in ("{not json", "{}", "null", "\x00", '[1, {"id": "x"}, {"due": NaN}]'):
        r.PATH.write_text(junk)
        assert r.load() == [], junk
    r.PATH.write_bytes(b"\xff\xfe\x00")
    assert r.load() == []
    say("set a timer for 5 minutes")
    assert len(r.load()) == 1
    assert [p.name for p in r.PATH.parent.iterdir()] == [r.PATH.name], "temp file left"


async def until(cond):
    for _ in range(400):
        if cond():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("timed out")


async def check_watch():
    r.POLL_S, r.RETRY_S = 0.005, 0
    reset()
    t = CLOCK[0]
    r._add("reminder", "old thing", t - 3600)
    r._add("timer", "5 minutes", t + 300)
    r._add("reminder", "bad", t + 300)
    r._add("reminder", "cancelled speech", t + 300)
    r._add("reminder", "good", t + 301)
    r._add("reminder", "slept through", t + 400)
    heard, attempts, broken = [], [], [True]

    async def notify(message):
        assert any(i["text"].rstrip("s") in message for i in r.load()), "removed before notify"
        attempts.append(message)
        if broken[0] and "bad" in message:
            raise RuntimeError("no speaker")
        if broken[0] and "cancelled" in message:
            raise asyncio.CancelledError
        heard.append(message)

    task = asyncio.create_task(r.watch(notify))
    await until(lambda: heard)
    await asyncio.sleep(0.05)
    assert heard == ["You missed this while I was away: old thing, due at 2 PM."], heard
    CLOCK[0] = t + 301
    await until(lambda: len(heard) == 3)
    assert heard[1:] == ["Your 5 minute timer is done.", "Reminder: good."], heard
    await until(lambda: attempts.count("Reminder: bad.") > 1)
    assert {i["text"] for i in r.load()} == {"bad", "cancelled speech", "slept through"}
    broken[0] = False
    await until(lambda: len(heard) == 5)
    CLOCK[0] = t + 4000
    await until(lambda: len(heard) == 6)
    assert heard[-1].startswith("You missed this"), heard
    await asyncio.sleep(0.05)
    assert len(heard) == 6 and r.load() == [] and not task.done()

    # A failed removal must not announce the item twice.
    real, fail = r._save, [True]

    def flaky(items):
        if fail[0]:
            raise OSError("disk full")
        real(items)
    r._add("reminder", "once", t)
    r._save = flaky
    await until(lambda: len(heard) == 7)
    await asyncio.sleep(0.05)
    fail[0] = False
    await until(lambda: not r.load())
    r._save = real
    assert len(heard) == 7
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        return
    raise AssertionError("watch must stop when cancelled")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        r.PATH = Path(d) / "flames" / "reminders.json"
        check_timers()
        check_reminders()
        check_chat()
        check_list_cancel()
        check_storage()
        asyncio.run(check_watch())
    print("test_reminders: ok")
