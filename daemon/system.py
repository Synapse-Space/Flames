"""Spoken control of volume, brightness, radios, screenshots, media and lock."""
import ast
import asyncio
import os
import re
import unicodedata
from datetime import datetime
from pathlib import Path

from commands import Command, CommandError, normalize

TIMEOUT_S = 5
SHOTS_DIR = Path.home() / "Pictures" / "Screenshots"
STEP = 10            # percent, when no amount is spoken
MIN_BRIGHTNESS = 5   # below this some panels go black
SINK = "@DEFAULT_AUDIO_SINK@"

_ONES = {w: n for n, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: n * 10 for n, w in enumerate(
    "twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_NUM = (r"(?P<num>-?\d+|(?:a |one )?hundred|(?:%s)(?:[ -](?:%s))?|%s)\s*(?:%%|per ?cent)?" % (
    "|".join(_TENS), "|".join(list(_ONES)[1:10]), "|".join(sorted(_ONES, key=len, reverse=True))))
_LEVEL = r"(?:(?:the|my|current|screen|system|display|speaker) )*(?P<thing>volume|brightness)(?: level)?"
_AMOUNT = rf"(?: (?P<how>by|to) {_NUM})?"
_LEVEL_RES = [re.compile(p, re.I) for p in (
    rf"{_LEVEL} (?P<dir>up|down){_AMOUNT}",
    rf"turn {_LEVEL} (?P<dir>up|down){_AMOUNT}",
    rf"(?P<dir>increase|raise|turn up|decrease|reduce|lower|turn down) {_LEVEL}{_AMOUNT}",
    rf"turn it (?P<dir>up|down){_AMOUNT}",
    rf"(?:set|change|put|turn) {_LEVEL} (?P<how>to|at) {_NUM}",
    rf"{_LEVEL} (?:(?P<how>to|at) )?{_NUM}",
)]
_LEVEL_QUERY_RE = re.compile(rf"(?:what's|what is) {_LEVEL}(?: at| set to)?(?: right now| now)?", re.I)
_MUTE_RE = re.compile(
    r"(?P<un>un-?)?mute(?: (?:(?:the|my) )?(?:volume|sound|audio|speakers?|computer|laptop|it))?", re.I)

_SWITCH = (r"(?:the |my )?(?:(?P<wifi>wi[- ]?fi)|(?P<bluetooth>blue ?tooth)"
           r"|(?P<dnd>(?:do not|don't) disturb(?: mode)?|dnd))")
_SWITCH_RES = [re.compile(p, re.I) for p in (
    rf"(?:turn|switch) (?P<state>on|off) {_SWITCH}",
    rf"(?:turn|switch) {_SWITCH} (?P<state>on|off)",
    rf"(?P<state>enable|disable) {_SWITCH}",
    rf"{_SWITCH} (?P<state>on|off)",
)]
_SWITCH_QUERY_RES = [re.compile(p, re.I) for p in (
    rf"is {_SWITCH} (?:(?:turned|switched) )?(?:on|off|enabled|disabled)(?: right now| now)?",
    rf"(?:(?:what's|what is|check) )?{_SWITCH} status",
    rf"(?:(?:what's|what is|check) )?(?:the )?status of {_SWITCH}",
)]

_SHOT_RE = re.compile(
    r"(?:(?:take|grab|capture) )?(?:(?:a|the) )?screen ?shot"
    r"(?: of (?:this|the|my)(?: (?:current|active|whole|entire))? (?P<of>window|screen|desktop))?"
    r"|(?:screenshot|capture) (?:this|the|my)(?: (?:current|active|whole|entire))? "
    r"(?P<of2>window|screen|desktop)", re.I)

_MEDIA = r"(?:the |this |my |some )?(?:music|song|track|video|playback|media|audio)"
_MEDIA_RES = {action: re.compile(p, re.I) for action, p in {
    "Pause": rf"pause(?: (?:{_MEDIA}|it))?",
    "Play": rf"(?:play|resume|unpause)(?: (?:{_MEDIA}|it))?|(?:resume|continue) playing",
    # a bare "stop" stays with the assistant itself
    "Stop": rf"stop (?:{_MEDIA}|playing(?: {_MEDIA})?)",
    "Next": r"next|(?:(?:play|skip to|go to) )?(?:the )?next (?:song|track|video)"
            rf"|skip(?: {_MEDIA})?",
    "Previous": r"previous|(?:(?:play|skip to|go to|go back to) )?(?:the )?"
                r"(?:previous|last) (?:song|track|video)",
    "Query": r"(?:what's|what is) playing(?: right now| now)?"
             r"|(?:what|which) (?:song|track|music) is (?:this|playing)(?: right now| now)?"
             r"|(?:what's|what is) this song",
}.items()}

_LOCK_RE = re.compile(
    r"lock(?: (?:(?:the|my|this) )?(?:screen|computer|laptop|desktop|pc|machine))?", re.I)


def match(text, cfg):
    text = normalize(text).replace("\u2019", "'")
    if _LOCK_RE.fullmatch(text):
        return Command(lock)
    if m := _MUTE_RE.fullmatch(text):
        return Command(lambda: set_mute(not m["un"]))
    if m := _SHOT_RE.fullmatch(text):
        window = (m["of"] or m["of2"] or "").lower() == "window"
        return Command(lambda: screenshot(window))
    for action, regex in _MEDIA_RES.items():
        if regex.fullmatch(text):
            return Command(now_playing if action == "Query" else lambda: media(action))
    return _match_level(text) or _match_switch(text)


def _match_level(text):
    if m := _LEVEL_QUERY_RE.fullmatch(text):
        return Command(lambda: level_status(m["thing"].lower()))
    for regex in _LEVEL_RES:
        if m := regex.fullmatch(text):
            g = m.groupdict()
            thing = (g.get("thing") or "volume").lower()
            num = _number(g["num"]) if g.get("num") else None
            if "dir" in g and g["how"] != "to":
                up = g["dir"].lower() in ("up", "increase", "raise", "turn up")
                step = STEP if num is None else num
                return Command(lambda: change_level(thing, step if up else -step))
            return Command(lambda: set_level(thing, num))
    return None


def _number(words):
    words = words.lower()
    if words.lstrip("-").isdigit():
        return int(words)
    if "hundred" in words:
        return 100
    return sum(_TENS.get(w, _ONES.get(w, 0)) for w in re.split("[ -]", words))


def _match_switch(text):
    for regex in _SWITCH_QUERY_RES:
        if m := regex.fullmatch(text):
            key = _switch_key(m)
            return Command(lambda: switch_status(key))
    for regex in _SWITCH_RES:
        if m := regex.fullmatch(text):
            key, on = _switch_key(m), m["state"].lower() in ("on", "enable")
            return Command(lambda: set_switch(key, on), confirm=None if on else _OFF_CONFIRM.get(key))
    return None


def _switch_key(m):
    return next(k for k in ("wifi", "bluetooth", "dnd") if m[k])


# --- subprocess --------------------------------------------------------------

async def run_tool(argv, error, stdin=None, timeout=TIMEOUT_S):
    """Raw stdout of a tool. Anything but a clean exit speaks `error`."""
    name = Path(argv[0]).name
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            stdin=asyncio.subprocess.DEVNULL if stdin is None else asyncio.subprocess.PIPE,
            # fixed English output to parse, but still UTF-8 for xdotool's input
            env=os.environ | {"LC_ALL": "C.UTF-8"})
    except OSError:
        raise CommandError(f"I can't do that, {name} isn't available.") from None
    try:
        out, _ = await asyncio.wait_for(proc.communicate(stdin), timeout)
    except BaseException as exc:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
        if isinstance(exc, asyncio.TimeoutError):
            raise CommandError(f"{error} It took too long.") from None
        raise
    if proc.returncode:
        raise CommandError(error)
    return out


async def _text(argv, error):
    return (await run_tool(argv, error)).decode(errors="replace").strip()


async def _gdbus(dest, path, method, *args, error):
    return await _text(["gdbus", "call", "--session", "--dest", dest, "--object-path", path,
                        "--method", method, *args], error)


# --- volume and brightness ---------------------------------------------------

async def _get_volume():
    error = "I couldn't read the volume."
    out = await _text(["wpctl", "get-volume", SINK], error)
    m = re.fullmatch(r"Volume: (\d+(?:\.\d+)?)( \[MUTED\])?", out)
    if not m:
        raise CommandError(error)
    return round(float(m[1]) * 100), bool(m[2])


_POWER = ("org.gnome.SettingsDaemon.Power", "/org/gnome/SettingsDaemon/Power")
_SCREEN = ("org.gnome.SettingsDaemon.Power.Screen", "Brightness")


async def _get_brightness():
    error = "I couldn't read the brightness."
    out = await _gdbus(*_POWER, "org.freedesktop.DBus.Properties.Get", *_SCREEN, error=error)
    m = re.fullmatch(r"\(<(?:int32 )?(-?\d+)>,\)", out)
    if not m:
        raise CommandError(error)
    if int(m[1]) < 0:
        raise CommandError("This screen's brightness can't be controlled.")
    return int(m[1])


async def _write_level(thing, percent):
    error = f"I couldn't change the {thing}."
    if thing == "volume":
        await run_tool(["wpctl", "set-volume", SINK, f"{percent / 100:.2f}"], error)
    else:
        await _gdbus(*_POWER, "org.freedesktop.DBus.Properties.Set", *_SCREEN,
                     f"<int32 {percent}>", error=error)


async def _read_level(thing):
    return await _get_volume() if thing == "volume" else (await _get_brightness(), False)


def _say_level(thing, percent, muted):
    return f"{thing.capitalize()} is {'muted, set to' if muted else 'at'} {percent} percent."


async def level_status(thing):
    return _say_level(thing, *await _read_level(thing))


async def set_level(thing, percent):
    if not 0 <= percent <= 100:
        raise CommandError(f"The {thing} has to be between 0 and 100 percent.")
    if thing == "brightness":
        percent = max(MIN_BRIGHTNESS, percent)
    _, muted = await _read_level(thing)   # also reports an unsupported screen
    await _write_level(thing, percent)
    return _say_level(thing, percent, muted)


async def change_level(thing, delta):
    current, muted = await _read_level(thing)
    # Volume may already be boosted past 100: keep it there rather than
    # dropping it on "volume up", but never boost it any further.
    low = min(current, MIN_BRIGHTNESS if thing == "brightness" else 0)
    high = max(current, 100)
    target = min(high, max(low, current + delta))
    if target == current:
        limit = "high" if delta > 0 else "low"
        return f"{_say_level(thing, current, muted)[:-1]}, as {limit} as I can set it."
    await _write_level(thing, target)
    return _say_level(thing, target, muted)


async def set_mute(mute):
    await run_tool(["wpctl", "set-mute", SINK, "1" if mute else "0"],
                   f"I couldn't {'mute' if mute else 'unmute'} the sound.")
    return "Muted." if mute else "Unmuted."


# --- Wi-Fi, Bluetooth, do not disturb ----------------------------------------

_LABEL = {"wifi": "Wi-Fi", "bluetooth": "Bluetooth", "dnd": "Do not disturb"}
_OFF_CONFIRM = {
    "wifi": "Turn off Wi-Fi? You may lose your connection.",
    "bluetooth": "Turn off Bluetooth? That disconnects any headset, keyboard or mouse using it.",
}
_BANNERS = ("org.gnome.desktop.notifications", "show-banners")


async def _get_switch(key):
    error = f"I couldn't check {_LABEL[key]}."
    if key == "wifi":
        # the hardware switch counts too: enabled in software is not enough
        return await _text(["nmcli", "-t", "-f", "WIFI-HW,WIFI", "radio"], error) == "enabled:enabled"
    if key == "bluetooth":
        m = re.search(r"^\s*Powered: (yes|no)\b", await _text(["bluetoothctl", "show"], error), re.M)
        if not m:
            raise CommandError(error)
        return m[1] == "yes"
    return await _text(["gsettings", "get", *_BANNERS], error) == "false"


async def switch_status(key):
    return f"{_LABEL[key]} is {'on' if await _get_switch(key) else 'off'}."


async def set_switch(key, on):
    state = "on" if on else "off"
    error = f"I couldn't turn {state} {_LABEL[key]}."
    await run_tool({"wifi": ["nmcli", "radio", "wifi", state],
                    "bluetooth": ["bluetoothctl", "power", state],
                    "dnd": ["gsettings", "set", *_BANNERS, "false" if on else "true"]}[key], error)
    if not await _becomes(lambda: _get_switch(key), on):
        raise CommandError(error)
    return f"{_LABEL[key]} is {state}."


async def _becomes(read, want):
    """The tools can exit before the change lands, so look for up to 2 seconds."""
    for _ in range(10):
        if await read() == want:
            return True
        await asyncio.sleep(0.2)
    return False


# --- screenshot --------------------------------------------------------------

async def active_window():
    """The focused window's id. Raises CommandError when there is none."""
    error = "There is no active window."
    out = await _text(["xdotool", "getactivewindow"], error)
    if not out.isdecimal() or int(out) == 0:
        raise CommandError(error)
    return out


async def screenshot(window=False):
    error = "I couldn't take a screenshot."
    target = await active_window() if window else "root"
    png = await run_tool(["import", "-silent", "-window", target, "png:-"], error, timeout=20)
    if not png.startswith(b"\x89PNG"):
        raise CommandError(error)
    path = SHOTS_DIR / f"flames-{datetime.now():%Y-%m-%d-%H-%M-%S-%f}.png"
    try:
        SHOTS_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        # O_EXCL: never overwrite. 0600: a screenshot can show anything.
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(png)
    except OSError:
        raise CommandError("I couldn't save the screenshot.") from None
    return "Screenshot saved in your Pictures folder."


# --- media -------------------------------------------------------------------

_MPRIS = "org.mpris.MediaPlayer2"
_DONE = {"Play": "Playing.", "Pause": "Paused.", "Stop": "Stopped.",
         "Next": "Skipping to the next one.", "Previous": "Going back to the previous one."}


async def _player_get(player, prop):
    return await _gdbus(player, "/org/mpris/MediaPlayer2", "org.freedesktop.DBus.Properties.Get",
                        f"{_MPRIS}.Player", prop, error="The media player didn't answer.")


async def _status(player):
    try:
        m = re.search(r"Playing|Paused|Stopped", await _player_get(player, "PlaybackStatus"))
        return m[0] if m else None
    except CommandError:
        return None   # one hung or closing player must not hide the others


async def _find_player():
    names = await _gdbus("org.freedesktop.DBus", "/org/freedesktop/DBus",
                         "org.freedesktop.DBus.ListNames", error="I couldn't look for media players.")
    players = re.findall(rf"'({re.escape(_MPRIS)}\.[\w.-]+)'", names)
    statuses = await asyncio.gather(*map(_status, players))
    for want in ("Playing", "Paused", "Stopped"):
        if want in statuses:
            return players[statuses.index(want)], want
    raise CommandError("I can't find a media player.")


async def media(action):
    player, status = await _find_player()
    if action == "Pause" and status != "Playing" or action == "Stop" and status == "Stopped":
        raise CommandError("Nothing is playing.")
    if action in ("Next", "Previous") and "true" not in await _player_get(player, f"CanGo{action}"):
        raise CommandError(f"There is no {action.lower()} track.")
    error = f"The media player didn't respond to {action.lower()}."
    await _gdbus(player, "/org/mpris/MediaPlayer2", f"{_MPRIS}.Player.{action}", error=error)
    if action in ("Play", "Pause", "Stop"):   # a skip has no state to check
        async def landed():
            return (await _status(player) == "Playing") == (action == "Play")
        if not await _becomes(landed, True):
            raise CommandError(error)
    return _DONE[action]


async def now_playing():
    player, status = await _find_player()
    if status == "Stopped":
        return "Nothing is playing."
    meta = await _player_get(player, "Metadata")
    title, artist = _meta(meta, "title"), _meta(meta, "artist")
    what = f"{title} by {artist}" if title and artist else title or "something without a title"
    return f"{'Playing' if status == 'Playing' else 'Paused on'} {what}."


def _meta(meta, key):
    """Web pages choose this text, so it is only ever cleaned up and spoken."""
    m = re.search(rf"'xesam:{key}': <\[?('(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")", meta)
    if not m:
        return ""
    try:
        text = ast.literal_eval(m[1])
    except (ValueError, SyntaxError):
        return ""
    text = " ".join("".join(" " if unicodedata.category(c)[0] == "C" else c for c in text).split())
    return text if len(text) <= 80 else text[:80].rsplit(" ", 1)[0]


# --- lock --------------------------------------------------------------------

async def lock():
    # "auto" finds the desktop session even when Flames runs as a user service
    await run_tool(["loginctl", "lock-session", "auto"], "I couldn't lock the screen.")
    return "Locking the screen."


async def is_locked():
    """True when the screen is locked, or when that can't be determined."""
    try:
        out = await _gdbus("org.gnome.ScreenSaver", "/org/gnome/ScreenSaver",
                           "org.gnome.ScreenSaver.GetActive", error="no answer from GNOME")
        if out in ("(true,)", "(false,)"):
            return out == "(true,)"
        reason = f"unexpected reply {out[:80]!r}"
    except CommandError as exc:
        reason = exc
    print(f"[lock] can't read the lock state, assuming locked: {reason}", flush=True)
    return True
