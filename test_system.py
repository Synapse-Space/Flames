"""System commands, with every subprocess faked. Run: python test_system.py"""
import asyncio
import contextlib
import io
import stat
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "daemon"))
import system
from commands import CommandError

calls = []


class FakeProc:
    def __init__(self, out, code, hang):
        self.out, self.code, self.hang = out, code, hang
        self.returncode, self.killed = None, False

    async def communicate(self, stdin=None):
        if self.hang:
            await asyncio.sleep(60)
        self.returncode = self.code
        return self.out, None

    def kill(self):
        self.killed, self.returncode = True, -9

    async def wait(self):
        return self.returncode


def fake(handler):
    """handler(argv) -> str | bytes | int exit code | FakeProc | exception."""
    calls.clear()

    async def spawn(*argv, **kwargs):
        calls.append(argv)
        r = handler(argv)
        if isinstance(r, BaseException):
            raise r
        if isinstance(r, FakeProc):
            return r
        if isinstance(r, int):
            return FakeProc(b"", r, False)
        return FakeProc(r.encode() if isinstance(r, str) else r, 0, False)
    asyncio.create_subprocess_exec = spawn


def run(coro):
    try:
        return asyncio.run(coro)
    except CommandError as exc:
        return f"ERR {exc}"


def say(text):
    cmd = system.match(text, None)
    assert cmd is not None, f"not matched: {text}"
    return run(cmd.run())


def test_matching():
    def forbidden(argv):
        raise AssertionError(f"match ran {argv}")
    fake(forbidden)
    for text in ("what is a mutex", "play devil's advocate", "next question",
                 "pause and think about it", "how does Bluetooth work", "stop", "Stop.",
                 "continue", "play chess with me", "what's playing at the cinema",
                 "lock picking tutorial", "lock the door", "mute the mic",
                 "mute the microphone", "turn it off", "turn it up a notch in my essay",
                 "volume of a sphere", "what is the volume of a cube", "volume up and down",
                 "set volume to eleventy", "increase the volume of sales", "is wifi faster than ethernet",
                 "turn off the lights", "how do I take a screenshot", "skip breakfast",
                 "resume writing tips", "the previous song was better", "stop playing games",
                 "brightness of the sun", "what is wifi", ""):
        assert system.match(text, None) is None, text
    for text in ("Lock.", "Lock the screen.", "lock my computer", "Jarvis, lock screen please",
                 "Take a screenshot.", "screenshot", "Take a screen shot of my screen",
                 "Pause.", "Resume the music.", "Next.", "Next song.", "play the previous track",
                 "Skip this song.", "stop the music", "What\u2019s playing?", "what song is this?",
                 "is bluetooth on?", "Wi-Fi status", "DND on", "Mute.", "unmute the sound"):
        cmd = system.match(text, None)
        assert cmd and cmd.confirm is None, text
    for text in ("Turn off Wi-Fi.", "Turn off WiFi", "turn wi fi off", "disable wifi",
                 "Turn off Bluetooth.", "bluetooth off"):
        assert system.match(text, None).confirm, text
    for text in ("Turn on Wi-Fi.", "enable bluetooth", "turn off do not disturb"):
        assert system.match(text, None).confirm is None, text
    assert not calls


def test_volume():
    def at(level):
        fake(lambda a: f"Volume: {level}\n" if a[1] == "get-volume" else "")

    def written():
        return [a[3] for a in calls if a[1] == "set-volume"]

    for start, text, want in (
            ("0.40", "Volume up.", ["0.50"]), ("0.40", "volume down", ["0.30"]),
            ("0.40", "Turn it up.", ["0.50"]), ("0.40", "turn it down by 5", ["0.35"]),
            ("0.40", "Increase the volume by 10.", ["0.50"]),
            ("0.40", "increase the volume by twenty five percent", ["0.65"]),
            ("0.40", "turn the volume up to 70", ["0.70"]), ("0.95", "volume up", ["1.00"]),
            ("0.05", "volume down", ["0.00"]), ("0.40", "volume up by 500", ["1.00"]),
            ("1.53", "Set volume to 40%.", ["0.40"]), ("0.40", "volume 100", ["1.00"]),
            ("0.40", "set the volume to forty percent", ["0.40"]),
            # boosted past 100: up neither drops nor raises it, down steps from there
            ("1.53", "volume up", []), ("1.53", "volume down", ["1.43"]),
            ("1.00", "volume up", []), ("0.00", "volume down", []),
            ("0.40", "set volume to 140", []), ("0.40", "set volume to -5", [])):
        at(start)
        reply = say(text)
        assert written() == want, (start, text, written(), reply)
    assert say("set volume to 101").startswith("ERR The volume has to be between")
    at("1.53")
    assert "153 percent, as high as" in say("volume up")
    at("0.40 [MUTED]")
    assert say("What's the volume?") == "Volume is muted, set to 40 percent."
    assert say("Mute.") == "Muted." and calls[-1] == ("wpctl", "set-mute", system.SINK, "1")
    assert say("Unmute.") == "Unmuted." and calls[-1][-1] == "0"
    fake(lambda a: "Volume: 0.40" if a[1] == "get-volume" else 1)
    assert say("volume up") == "ERR I couldn't change the volume."
    assert say("mute").startswith("ERR")
    fake(lambda a: "garbage")
    assert say("volume up") == "ERR I couldn't read the volume." and len(calls) == 1


def test_brightness():
    for start, text, want in (
            (50, "Brightness up.", 60), (50, "lower the brightness by 20", 30),
            (50, "Set the brightness to 0%.", 5), (50, "set screen brightness to 80", 80),
            (8, "brightness down", 5), (3, "brightness down", None), (100, "brightness up", None),
            (50, "set brightness to 101", None), (-1, "set brightness to 40", None),
            (-1, "brightness up", None)):
        fake(lambda a: f"(<{start}>,)" if a[8].endswith(".Get") else "()")
        reply = say(text)
        sets = [a[-1] for a in calls if a[8].endswith(".Set")]
        assert sets == ([f"<int32 {want}>"] if want else []), (text, sets, reply)
    fake(lambda a: "(<-1>,)")
    assert say("what's the brightness") == "ERR This screen's brightness can't be controlled."


def test_switches():
    state = {}

    def handler(a):
        if a[0] == "nmcli":
            if a[1] == "radio":
                state["wifi"] = a[3] == "on"
                return ""
            return "enabled:" + ("enabled" if state["wifi"] else "disabled")
        if a[0] == "bluetoothctl":
            if a[1] == "power":
                state["bt"] = a[2] == "on"
                return ""
            return f"Controller X\n\tPowered: {'yes' if state['bt'] else 'no'}\n"
        if a[1] == "set":
            state["banners"] = a[4]
            return ""
        return state["banners"]
    fake(handler)
    assert say("Turn off Wi-Fi.") == "Wi-Fi is off." and state["wifi"] is False
    assert say("turn on wifi") == "Wi-Fi is on." and say("is wifi on") == "Wi-Fi is on."
    assert say("Turn off Bluetooth.") == "Bluetooth is off." and state["bt"] is False
    assert say("Turn on do not disturb.") == "Do not disturb is on." and state["banners"] == "false"
    assert say("do not disturb off") == "Do not disturb is off." and state["banners"] == "true"

    real_sleep = asyncio.sleep
    asyncio.sleep = lambda s: real_sleep(0)
    try:   # exit code 0, but nothing changed
        fake(lambda a: "" if a[1] == "radio" else "disabled:enabled")
        assert say("turn on wifi") == "ERR I couldn't turn on Wi-Fi."
        fake(lambda a: "" if a[1] == "power" else "Powered: yes")
        assert say("turn off bluetooth") == "ERR I couldn't turn off Bluetooth."
    finally:
        asyncio.sleep = real_sleep


def test_screenshot():
    png = b"\x89PNG data"
    with tempfile.TemporaryDirectory() as tmp:
        system.SHOTS_DIR = Path(tmp) / "a" / "Screenshots"
        fake(lambda a: "123\n" if a[0] == "xdotool" else png)
        assert say("Take a screenshot.").startswith("Screenshot saved")
        assert calls == [("import", "-silent", "-window", "root", "png:-")]
        say("take a screenshot of this window")
        assert calls[-1][3] == "123"
        files = list(system.SHOTS_DIR.iterdir())
        assert len(files) == 2 and all(f.read_bytes() == png for f in files)
        assert all(stat.S_IMODE(f.stat().st_mode) == 0o600 for f in files)
        for bad in (1, "", "not a png"):
            fake(lambda a: bad)
            assert say("take a screenshot") == "ERR I couldn't take a screenshot."
        fake(lambda a: 1)
        assert say("screenshot this window") == "ERR There is no active window."
        assert len(list(system.SHOTS_DIR.iterdir())) == 2


def test_media():
    P = "org.mpris.MediaPlayer2."
    state, meta, can = {}, "", "true"

    def handler(a):
        dest, method = a[4], a[8]
        if method.endswith("ListNames"):
            return "(['org.freedesktop.DBus', ':1.5', " + ", ".join(f"'{p}'" for p in state) + "],)"
        if method.endswith("Properties.Get"):
            if a[-1] == "PlaybackStatus":
                return state[dest] if isinstance(state[dest], int) else f"(<'{state[dest]}'>,)"
            return f"(<{can}>,)" if a[-1].startswith("CanGo") else f"(<{{{meta}}}>,)"
        verb = method.rsplit(".", 1)[1]
        state[dest] = {"Play": "Playing", "Pause": "Paused", "Stop": "Stopped"}.get(verb, state[dest])
        return "()"

    def sent():
        return [(a[4], a[8].rsplit(".", 1)[1]) for a in calls if ".Player." in a[8]]

    def reset(**players):
        state.clear()
        state.update({P + k: v for k, v in players.items()})
        fake(handler)

    reset(dead=1, vlc="Paused", web="Playing", idle="Stopped")
    assert say("Pause.") == "Paused." and sent() == [(P + "web", "Pause")]
    assert say("pause") == "ERR Nothing is playing."
    reset(idle="Stopped", vlc="Paused")
    assert say("resume the music") == "Playing." and sent() == [(P + "vlc", "Play")]
    assert say("Next song.").startswith("Skipping") and sent()[-1] == (P + "vlc", "Next")
    assert say("stop the music") == "Stopped."
    can = "false"
    assert say("previous") == "ERR There is no previous track."
    assert say("what's playing") == "Nothing is playing."
    reset()
    assert say("play") == "ERR I can't find a media player."

    reset(web="Playing")
    meta = r"""'xesam:artist': <['A\nB']>, 'xesam:title': <"it's \u202e\u0007 \"fine\"">"""
    assert say("What's playing?") == "Playing it's \"fine\" by A B."
    meta = "'xesam:title': <'" + "word " * 100 + "'>"
    assert len(say("what's playing")) < 100
    meta = ""
    assert say("what song is this") == "Playing something without a title."


def test_lock_and_failures():
    fake(lambda a: "")
    assert say("Lock the screen.") == "Locking the screen."
    assert calls == [("loginctl", "lock-session", "auto")]
    fake(lambda a: 1)
    assert say("lock") == "ERR I couldn't lock the screen."
    fake(lambda a: FileNotFoundError())
    assert say("lock") == "ERR I can't do that, loginctl isn't available."

    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        for reply, want in (("(false,)\n", False), ("(true,)\n", True)):
            fake(lambda a: reply)
            assert run(system.is_locked()) is want
        assert log.getvalue() == ""
        for reply in (1, "what", FileNotFoundError()):
            fake(lambda a: reply)
            assert run(system.is_locked()) is True
    assert log.getvalue().count("assuming locked") == 3

    system.TIMEOUT_S, proc = 0.05, FakeProc(b"", 0, True)
    fake(lambda a: proc)
    assert "too long" in run(system.run_tool(["x"], "It failed.", timeout=0.05)) and proc.killed


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print(f"ok {name}")
