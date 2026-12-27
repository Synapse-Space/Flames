"""Open apps and folders, and manage windows, by voice.

Spoken text only ever selects an installed app, a config.toml entry or a known
folder; it never becomes part of a command. Windows are identified by WM_CLASS,
not title: "close code" must not close a browser tab that mentions code.
"""
import asyncio
import configparser
import difflib
import os
import re
import shlex
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace

import places
from commands import Command, CommandError, normalize
from places import squash

TIMEOUT_S = 5


class NeedsConfirm(Exception):
    """Raised by Command.run() when only the live windows could show that a
    question is needed. Speak `question`; on yes, await `run()`, which returns
    the sentence to speak or raises CommandError."""

    def __init__(self, question, run):
        super().__init__(question)
        self.question = question
        self.run = run


# --- subprocesses ---------------------------------------------------------

_LAUNCHED = set()   # keeps the reaping tasks alive


async def _sh(*argv, check=True):
    """Run a short-lived tool and return its stdout."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=os.environ | {"LC_ALL": "C.UTF-8"})   # else xprop escapes "●"
    except OSError:
        raise CommandError(f"I can't do that. {argv[0]} isn't installed.") from None
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), TIMEOUT_S)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise CommandError("The desktop isn't responding.") from None
    if check and proc.returncode:
        raise CommandError("The desktop refused to do that.")
    return out.decode(errors="replace")


async def _launch(argv, what):
    """Start a program that outlives the daemon."""
    devnull = asyncio.subprocess.DEVNULL
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=devnull, stdout=devnull, stderr=devnull, cwd=Path.home(),
            env=os.environ | {"XDG_DATA_DIRS": ":".join(map(str, _data_dirs()[1:]))},
            start_new_session=True)
    except (OSError, ValueError):
        raise CommandError(f"I couldn't start {what}.") from None
    # The program may run for days, so reap it in the background and only wait
    # long enough to catch an immediate failure.
    task = asyncio.ensure_future(proc.wait())
    _LAUNCHED.add(task)
    task.add_done_callback(_LAUNCHED.discard)
    await asyncio.wait({task}, timeout=0.5)
    if task.done() and task.result() != 0:
        raise CommandError(f"I couldn't start {what}.")


# --- installed apps -------------------------------------------------------

@dataclass(frozen=True)
class App:
    id: str                       # desktop id without ".desktop"
    name: str
    exe: str = ""
    wm: tuple = ()                # lowercase window classes, most reliable first
    command: object = field(default=None, compare=False)   # from cfg.apps


THIS = App("", "this window")     # stands for the active window

# Real window classes, where the .desktop file doesn't say or is wrong.
_WM_CLASS = {
    "org.gnome.Terminal": ("gnome-terminal",),
    "org.gnome.Calculator": ("org.gnome.calculator", "gnome-calculator"),
    "antigravity": ("antigravity ide",),
    "libreoffice-startcenter": tuple(f"libreoffice-{p}" for p in (
        "startcenter", "writer", "calc", "impress", "draw", "math", "base")),
}
_ALIASES = {
    "chrome": "google-chrome", "vscode": "code", "visualstudio": "code",
    "filemanager": "org.gnome.Nautilus", "fileexplorer": "org.gnome.Nautilus",
    "console": "org.gnome.Terminal", "commandline": "org.gnome.Terminal",
    "store": "snap-store_snap-store", "appstore": "snap-store_snap-store",
    "software": "snap-store_snap-store", "taskmanager": "org.gnome.SystemMonitor",
    "teams": "teams-lite", "word": "libreoffice-writer", "writer": "libreoffice-writer",
    "excel": "libreoffice-calc", "spreadsheet": "libreoffice-calc",
    "powerpoint": "libreoffice-impress", "zoom": "zoom-client_zoom-client",
}
_HIDDEN_IDS = {"flames"}   # launching it toggles this daemon off


def _data_dirs():
    env = os.environ.get
    dirs = [env("XDG_DATA_HOME") or Path.home() / ".local/share",
            *(env("XDG_DATA_DIRS") or "").split(":"),
            "/usr/local/share", "/usr/share", "/var/lib/snapd/desktop"]
    return list(dict.fromkeys(Path(d) for d in dirs if d))


def _read_ini(path):
    ini = configparser.ConfigParser(interpolation=None, strict=False,
                                    delimiters=("=",), comment_prefixes=("#",))
    ini.optionxform = str
    try:
        ini.read_string(path.read_text(errors="replace"))
    except (OSError, configparser.Error):
        pass
    return ini


def _exe(command):
    """Program name in an Exec line, past any `env VAR=value` prefix."""
    try:
        words = shlex.split(command)
    except (ValueError, AttributeError, TypeError):
        return ""
    words = [w for w in words if w != "env" and not re.match(r"\w+=", w)]
    return os.path.basename(words[0]).lower() if words else ""


def installed_apps():
    """Apps the desktop would show in its menu."""
    # ponytail: re-read on every open/close sentence; cache if it ever feels slow
    here = set((os.environ.get("XDG_CURRENT_DESKTOP") or "ubuntu:GNOME").split(":"))
    entries = {}
    for base in _data_dirs():
        for path in sorted((base / "applications").glob("*.desktop")):
            entries.setdefault(path.stem, path)   # a user's file hides the system one
    apps = []
    for id_, path in entries.items():
        ini = _read_ini(path)
        if id_ in _HIDDEN_IDS or not ini.has_section("Desktop Entry"):
            continue
        entry = ini["Desktop Entry"]
        only, never = (set(filter(None, entry.get(k, "").split(";")))
                       for k in ("OnlyShowIn", "NotShowIn"))
        if (entry.get("Type") != "Application" or not entry.get("Name")
                or "true" in (entry.get("NoDisplay", "").lower(),
                              entry.get("Hidden", "").lower())
                or (only and not only & here) or never & here):
            continue
        apps.append(App(id_, entry["Name"], _exe(entry.get("Exec", "")),
                        (entry.get("StartupWMClass", "").lower(),)))
    exes = [a.exe for a in apps]
    # An exe shared by several apps (all of LibreOffice) identifies none of them.
    return [replace(a, exe=a.exe if exes.count(a.exe) == 1 else "",
                    wm=tuple(dict.fromkeys(filter(None, (
                        *_WM_CLASS.get(a.id, ()), *a.wm, a.id.lower(),
                        a.id.lower().split("_")[-1],
                        a.exe if exes.count(a.exe) == 1 else "")))))
            for a in apps]


def _app_names(cfg):
    """{squashed spoken name: App}. The first claim on a name wins."""
    apps = installed_apps()
    by_id = {a.id: a for a in apps}
    names = {}
    for name, command in vars(getattr(cfg, "apps", SimpleNamespace())).items():
        exe = _exe(command)
        known = next((a for a in apps if exe and exe in (a.exe, a.id.lower())), None)
        names[squash(name)] = (
            replace(known, command=command) if known else
            App("", re.sub(r"[-_]+", " ", name), exe, (exe,), command))
    for app in apps:
        names.setdefault(squash(app.name), app)
    default = _read_ini(Path.home() / ".config/mimeapps.list").get(
        "Default Applications", "x-scheme-handler/http", fallback="google-chrome")
    browser = default.split(";")[0].removesuffix(".desktop")
    for alias, id_ in {**_ALIASES, "browser": browser, "webbrowser": browser}.items():
        if id_ in by_id:
            names.setdefault(alias, by_id[id_])
    for app in apps:
        if "." not in app.id:   # "org.gnome.eog" is nothing anyone says
            names.setdefault(squash(app.id.split("_")[-1]), app)
    for app in apps:
        if app.exe:
            names.setdefault(squash(app.exe), app)
    names.pop("", None)
    return names


# --- spoken names ---------------------------------------------------------

_ARTICLE_RE = re.compile(r"^(?:all )?(?:(?:the|my|an?|another) )?(?:new )?", re.I)
_KIND_RE = re.compile(r" (?:app|application|program|browser|windows?)$", re.I)
_THIS_RE = re.compile(
    r"(?:this|it|window|(?:this|the|the current|the active|current|active) window"
    r"|this (?:app|one))", re.I)


def _spellings(name):
    """The name as said, then without "the", then without "window" too."""
    bare = _ARTICLE_RE.sub("", name)
    return [s for n in (name, bare, _KIND_RE.sub("", bare)) if (s := squash(n))]


def _exact(name, names):
    return next((names[s] for s in _spellings(name) if s in names), None)


def _fuzzy(name, names):
    """Closest of {name: target}, None if nothing is close. Raises when two
    different targets are about equally close."""
    want = (_spellings(name) or [""])[-1]
    if len(want) < 4:
        return None
    scored = []
    for known, target in names.items():
        key = squash(known)
        # one browser must never stand in for the other
        if (("chromium" in want and "chromium" not in key)
                or ("chrome" in want and "chromium" in key)):
            continue
        scored.append((difflib.SequenceMatcher(None, want, key).ratio(), known, target))
    scored.sort(key=lambda s: -s[0])
    if not scored or scored[0][0] < places.CUTOFF:
        return None
    score, known, best = scored[0]
    for other_score, other, target in scored[1:]:
        if target != best and score - other_score < places.MARGIN:
            first, second = (getattr(t, "name", k)
                             for t, k in ((best, known), (target, other)))
            raise CommandError(f"Did you mean {first} or {second}?")
    return best


# --- windows --------------------------------------------------------------

@dataclass(frozen=True)
class Window:
    id: int
    instance: str
    cls: str
    title: str
    desktop: int                  # -1: on every workspace
    states: frozenset
    shadow: tuple                 # left, right, top, bottom, drawn by the app
    border: tuple                 # the same, drawn by the window manager


_STRING_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')


def _parse_window(wid, raw):
    def prop(name):
        m = re.search(rf"^{name}\([^)]*\) = (.*)$", raw, re.M)
        return m[1] if m else ""

    def extents(name):
        numbers = tuple(map(int, re.findall(r"\d+", prop(name))))
        return numbers if len(numbers) == 4 else (0, 0, 0, 0)

    names = _STRING_RE.findall(prop("WM_CLASS"))
    if len(names) != 2 or "gjs" in (n.lower() for n in names):   # desktop icons
        return None
    if "flames" in squash("".join(names)):   # our own overlay
        return None
    title = _STRING_RE.findall(prop("_NET_WM_NAME") or prop("WM_NAME"))
    desktop = int(prop("_NET_WM_DESKTOP") or 0)
    return Window(wid, *names, title[0] if title else "",
                  -1 if desktop == 0xFFFFFFFF else desktop,
                  frozenset(re.findall(r"_NET_WM_STATE_(\w+)", prop("_NET_WM_STATE"))),
                  extents("_GTK_FRAME_EXTENTS"), extents("_NET_FRAME_EXTENTS"))


async def _window(wid):
    try:
        return _parse_window(wid, await _sh(
            "xprop", "-id", hex(wid), "WM_CLASS", "_NET_WM_NAME", "WM_NAME",
            "_NET_WM_DESKTOP", "_NET_WM_STATE", "_GTK_FRAME_EXTENTS",
            "_NET_FRAME_EXTENTS"))
    except CommandError:
        return None   # closed since it was listed


async def _windows():
    """Every app window, most recently used first."""
    raw = await _sh("xprop", "-root", "_NET_CLIENT_LIST_STACKING")
    ids = [int(x, 16) for x in re.findall(r"0x[0-9a-f]+", raw)][::-1]
    found = [w for w in await asyncio.gather(*map(_window, ids)) if w]
    # "google-chrome (/some/profile)" is a browser run by automation. It is
    # still Chrome, but never the one meant when only one can be acted on.
    return sorted(found, key=lambda w: " (" in w.instance)


def _owned(app, windows):
    """The windows belonging to an app, by its most reliable matching class."""
    for key in app.wm:
        hits = [w for w in windows if key in
                (w.cls.lower(), re.sub(r"-\d[\d.]*$", "", w.instance.lower()))]
        if hits:
            return hits
    return []


async def _find(app):
    if app is not THIS:
        if found := _owned(app, await _windows()):
            return found
        raise CommandError(f"{app.name} isn't open.")
    active = (await _sh("xdotool", "getactivewindow", check=False)).strip()
    window = await _window(int(active)) if active.isdigit() else None
    if window is None:
        raise CommandError("I can't tell which window you mean.")
    return [window]


# --- actions --------------------------------------------------------------

async def _state(window, change):
    await _sh("wmctrl", "-i", "-r", hex(window.id), "-b", change)


async def _raise(window):
    await _sh("wmctrl", "-i", "-a", hex(window.id))


_MAXIMIZED = "maximized_vert,maximized_horz"


async def _open_app(app):
    argv = ["gtk-launch", app.id]
    if app.command is not None:
        try:
            argv = shlex.split(app.command)
        except (ValueError, AttributeError, TypeError):
            argv = []
        if not argv:
            raise CommandError(f"The config entry for {app.name} is broken.")
    await _launch(argv, app.name)
    return f"Opening {app.name}."


_OPENERS = {
    "terminal": ("the terminal", lambda d: ["gnome-terminal", f"--working-directory={d}"]),
    "code": ("Code", lambda d: ["code", d]),
    "antigravity": ("Antigravity",
                    lambda d: ["/opt/antigravity/bin/antigravity-ide", d]),
    "files": ("Files", lambda d: ["gio", "open", d]),
}
_OPENER_NAMES = {
    **{k: k for k in _OPENERS}, "gnometerminal": "terminal", "console": "terminal",
    "vscode": "code", "visualstudiocode": "code", "visualstudio": "code",
    "antigravityide": "antigravity", "filemanager": "files", "fileexplorer": "files",
    "nautilus": "files"}


async def _open_folder(path, opener):
    label, argv = _OPENERS[opener]
    await _launch(argv(str(path.absolute())), label)
    return f"Opening {path.name}" + ("." if opener == "files" else f" in {label}.")


def _looks_unsaved(title):
    # VS Code uses a black circle, GNOME Text Editor a bullet
    return any(m in title.lower() for m in ("*", "•", "●", "(modified)", "unsaved"))


def _marks_unsaved(window):
    """Does this app reliably show unsaved work in its title?"""
    return bool(re.match(r"(?:code|gedit|gimp(?:-[\d.]+)?|libreoffice.*)$",
                         window.cls.lower()))


async def _close(app):
    found = await _find(app)
    name = app.name
    if app is THIS:
        name = next((a.name for a in installed_apps() if _owned(a, found)),
                    found[0].cls)

    async def close():
        # ids get reused, so the window must still be the one we asked about
        now = {(w.id, w.instance, w.cls) for w in await _windows()}
        still = [w for w in found if (w.id, w.instance, w.cls) in now]
        if not still:
            return f"{name} is already closed."
        for window in still:
            await _sh("wmctrl", "-i", "-c", hex(window.id))
        return f"Closing {name}."

    if len(found) > 1:
        raise NeedsConfirm(f"Close all {len(found)} {name} windows?", close)
    if _looks_unsaved(found[0].title):
        raise NeedsConfirm(f"{name} has unsaved changes. Close it anyway?", close)
    if not _marks_unsaved(found[0]):
        raise NeedsConfirm(f"Close {name}? It may have unsaved work.", close)
    return await close()


async def _minimize(app):
    for window in await _find(app):
        await _sh("xdotool", "windowminimize", str(window.id))
    return f"Minimized {app.name}."


async def _focus(app):
    await _raise((await _find(app))[0])
    return f"Switched to {app.name}."


async def _maximize(app):
    window = (await _find(app))[0]
    await _raise(window)
    await _state(window, f"add,{_MAXIMIZED}")
    return f"Maximized {app.name}."


async def _unmaximize(app):
    await _state((await _find(app))[0], f"remove,{_MAXIMIZED}")
    return f"Restored {app.name}."


async def _restore(app):
    """Bring back minimized windows; if there are none, undo maximize."""
    found = await _find(app)
    hidden = [w for w in found if "HIDDEN" in w.states]
    if not hidden:
        return await _unmaximize(app)
    for window in reversed(hidden):   # the most recent one ends up on top
        await _raise(window)
    return f"Restored {app.name}."


async def _fullscreen(app):
    window = (await _find(app))[0]
    await _raise(window)
    await _state(window, "add,fullscreen")
    return f"{app.name[0].upper()}{app.name[1:]} is full screen."


async def _exit_fullscreen(app):
    found = await _find(app)
    window = next((w for w in found if "FULLSCREEN" in w.states), None)
    if window is None:
        raise CommandError(f"{app.name[0].upper()}{app.name[1:]} isn't full screen.")
    await _state(window, "remove,fullscreen")
    return "Left full screen."


def _half(areas, center, side):
    """Left or right half of the work area holding `center`, or nearest to it."""
    cx, cy = center

    def distance(area):
        x, y, w, h = area
        return max(x - cx, 0, cx - (x + w - 1)) + max(y - cy, 0, cy - (y + h - 1))

    x, y, w, h = min(areas, key=distance)
    left = w // 2
    return (x, y, left, h) if side == "left" else (x + left, y, w - left, h)


def _request(rect, shadow, border):
    """Size to ask for so the visible window fills rect. The window manager
    counts an app's own shadow as part of the window, but not its own border."""
    x, y, w, h = rect
    left, right, top, bottom = (s - b for s, b in zip(shadow, border))
    return (x - shadow[0], y - shadow[2], w + left + right, h + top + bottom)


async def _tile(app, side):
    window = (await _find(app))[0]
    raw = await _sh("xdotool", "getwindowgeometry", "--shell", str(window.id))
    geo = {k: int(v) for k, v in re.findall(r"^(X|Y|WIDTH|HEIGHT)=(-?\d+)$", raw, re.M)}
    # GNOME publishes one x,y,w,h per monitor, already without panel and dock
    raw = await _sh("xprop", "-root", "_GTK_WORKAREAS_D0")
    numbers = list(map(int, re.findall(r"-?\d+", raw.partition("=")[2])))
    areas = [tuple(numbers[i:i + 4]) for i in range(0, len(numbers) - 3, 4)]
    if len(geo) != 4 or not areas:
        raise CommandError("I can't read the screen layout.")
    center = (geo["X"] + geo["WIDTH"] // 2, geo["Y"] + geo["HEIGHT"] // 2)
    await _raise(window)
    await _state(window, "remove,fullscreen")
    await _state(window, f"remove,{_MAXIMIZED}")
    await asyncio.sleep(0.2)   # shadows only appear once it is unmaximized
    window = await _window(window.id) or window
    rect = _request(_half(areas, center, side), window.shadow, window.border)
    # gravity 1: x,y is the top left corner, whatever the app prefers
    await _sh("wmctrl", "-i", "-r", hex(window.id), "-e",
              ",".join(map(str, (1, *rect))))
    return f"Moved {app.name} to the {side}."


_NUMBERS = {w: n for n, words in enumerate(
    ("one", "two to too", "three", "four for", "five", "six", "seven", "eight",
     "nine", "ten"), 1) for w in words.split()}


async def _workspace(goal):
    """0-based index for a spoken number, "next" or "previous"."""
    async def number(name):
        m = re.search(r"= (\d+)", await _sh("xprop", "-root", name))
        if not m:
            raise CommandError("I can't read the workspaces.")
        return int(m[1])

    goal = goal.lower()
    count = await number("_NET_NUMBER_OF_DESKTOPS")
    if goal in ("next", "previous"):
        index = await number("_NET_CURRENT_DESKTOP") + (1 if goal == "next" else -1)
        if not 0 <= index < count:
            raise CommandError(f"There is no {goal} workspace.")
        return index
    index = int(_NUMBERS.get(goal, goal)) - 1
    if not 0 <= index < count:
        raise CommandError(f"There is no workspace {index + 1}. You have {count}.")
    return index


async def _go_workspace(goal):
    index = await _workspace(goal)
    await _sh("wmctrl", "-s", str(index))
    return f"Workspace {index + 1}."


async def _move_workspace(app, goal):
    window = (await _find(app))[0]
    if window.desktop == -1:
        raise CommandError(f"I can't move {app.name}. Windows on the external "
                           "monitor stay on every workspace.")
    index = await _workspace(goal)
    await _sh("wmctrl", "-i", "-r", hex(window.id), "-t", str(index))
    return f"Moved {app.name} to workspace {index + 1}."


async def _show_desktop(on):
    await _sh("wmctrl", "-k", "on" if on else "off")
    return "Showing the desktop." if on else "Windows are back."


# --- sentences ------------------------------------------------------------

def _rx(pattern):
    return re.compile(pattern, re.I)


_FULL = r"full[ -]?screen"
_WS = r"(?:workspace|work space|desktop)"
_GOAL = (rf"(?:the )?(?:(?P<rel>next|previous) {_WS}"
         rf"|{_WS} (?:number )?(?P<n>\d{{1,2}}|{'|'.join(_NUMBERS)}))")
_ALL = r"(?:everything|(?:all )?(?:of )?(?:the |my )?windows|all)"

_SHOW_DESKTOP_RE = _rx(rf"(?:show|go to)(?: me)?(?: the| my)? desktop|minimi[sz]e {_ALL}")
_UNDO_DESKTOP_RE = _rx(
    rf"(?:un-?minimi[sz]e|restore) {_ALL}|bring (?:back {_ALL}|{_ALL} back)"
    r"|(?:hide|undo)(?: show)?(?: the)? desktop")
_GO_WORKSPACE_RE = _rx(rf"(?:(?:switch|go|change|move) to )?{_GOAL}")
_MOVE_WORKSPACE_RE = _rx(rf"(?:move|send) (?P<x>.+?) to {_GOAL}")
_TILE_RE = _rx(r"(?:tile|snap|move|put) (?P<x>.+?) (?:(?:to|on) )?(?:the )?"
               r"(?P<side>left|right)(?: half| side)?(?: of the screen)?")

# (pattern, action, may a misheard name match?) The verbs that don't allow it
# also start ordinary sentences: "show me how", "go to sleep".
_VERBS = [
    (_rx(rf"(?:exit|leave|quit) {_FULL}(?: (?:on|for|in) (?P<x>.+))?"),
     _exit_fullscreen, True),
    (_rx(rf"{_FULL} (?P<x>.+)|(?:make|put) (?P<y>.+?) (?:in |on )?{_FULL}"
         rf"|(?:go |enter )?{_FULL}"), _fullscreen, True),
    (_rx(r"(?:close|quit|exit) (?P<x>.+)"), _close, True),
    (_rx(r"minimi[sz]e(?: (?P<x>.+))?"), _minimize, True),
    (_rx(r"maximi[sz]e(?: (?P<x>.+))?"), _maximize, True),
    (_rx(r"un-?maximi[sz]e(?: (?P<x>.+))?"), _unmaximize, True),
    (_rx(r"(?:restore|un-?minimi[sz]e) (?P<x>.+)"), _restore, True),
    (_rx(r"(?:switch(?: over)? to|focus(?: on)?|go to|show(?: me)?) (?P<x>.+)"),
     _focus, False),
]

_OPEN_RE = _rx(r"(?P<verb>open|launch|start)(?: up)? (?P<x>.+)")
_IN_RE = _rx(r"(?P<a>.+) (?:in|with|using|on|at) (?P<b>.+)")
_FOLDER_RE = _rx(r"(?:(?:the|my) )?(?:folder|directory) (?P<a>.+)"
                 r"|(?P<b>.+) (?:folder|directory|dir|project|repo|repository)")
# An unknown short name after "open" is a mistake worth reporting. These are
# conversation, or another module's business.
_NOT_A_NAME_RE = _rx(
    r"(?:the|an?|my|your|our|his|her|their|this|that|these|those|it|them|us|some|up)\b.*"
    r"|.*\b(?:mode|timers?|reminders?|alarms?|briefing|about|to|for|of|with|and"
    r"|windows?|questions?)"
    r"|enough|call|source|sesame|minded|ended|smoking|by|in|now|wide")


def _fail(message):
    async def run():
        raise CommandError(message)
    return Command(run)


def _match_open(m, cfg):
    x, start = m["x"], m["verb"].lower() == "start"
    if (pair := _IN_RE.fullmatch(x)):
        folder, opener = pair["a"], None
        if not start and not _rx(r"(?:an?|this|that|it)\b.*").fullmatch(folder):
            opener = (_exact(pair["b"], _OPENER_NAMES)
                      or _fuzzy(pair["b"], _OPENER_NAMES))
        if opener is None:
            folder, opener = pair["b"], _exact(pair["a"], _OPENER_NAMES)
        if opener:
            path = places.resolve(folder, cfg)
            return Command(lambda: _open_folder(path, opener))
    names = _app_names(cfg)
    app = _exact(x, names)
    if app or start:   # "start" is too common a word to guess after
        return Command(lambda: _open_app(app)) if app else None
    if (f := _FOLDER_RE.fullmatch(x)) and not _rx(r"an? .*").fullmatch(x):
        path = places.resolve(f["a"] or f["b"], cfg)
        return Command(lambda: _open_folder(path, "files"))
    folders = places.known_places(cfg)
    target = (_exact(x, {squash(k): p for k, p in folders.items()})
              or _fuzzy(x, {**folders, **names}))
    if isinstance(target, App):
        return Command(lambda: _open_app(target))
    if target:
        return Command(lambda: _open_folder(target, "files"))
    if len(x.split()) <= 2 and not _NOT_A_NAME_RE.fullmatch(x):
        return _fail(f"I don't know an app or folder called {x}.")
    return None


def _match(text, cfg):
    if _SHOW_DESKTOP_RE.fullmatch(text):
        return Command(lambda: _show_desktop(True))
    if _UNDO_DESKTOP_RE.fullmatch(text):
        return Command(lambda: _show_desktop(False))
    if m := _GO_WORKSPACE_RE.fullmatch(text):
        return Command(lambda: _go_workspace(m["rel"] or m["n"]))
    if m := _OPEN_RE.fullmatch(text):
        return _match_open(m, cfg)

    def target(name, fuzzy=True):
        if _THIS_RE.fullmatch(name):
            return THIS
        names = _app_names(cfg)
        return _exact(name, names) or (_fuzzy(name, names) if fuzzy else None)

    if m := _MOVE_WORKSPACE_RE.fullmatch(text):
        app = target(m["x"])
        return Command(lambda: _move_workspace(app, m["rel"] or m["n"])) if app else None
    if m := _TILE_RE.fullmatch(text):
        app = target(m["x"])
        return Command(lambda: _tile(app, m["side"].lower())) if app else None
    for pattern, action, fuzzy in _VERBS:
        if not (m := pattern.fullmatch(text)):
            continue
        name = next(filter(None, m.groups()), "this")
        app = target(name, fuzzy)
        if app is THIS and action is _focus:
            return None
        if app:
            return Command(lambda: action(app))
        if (action is _close and " " not in name and not text.lower().startswith("exit")
                and not _NOT_A_NAME_RE.fullmatch(name)):
            return _fail(f"I don't know an app called {name}.")
        return None
    return None


def match(text, cfg):
    try:
        return _match(normalize(text).replace(",", ""), cfg)
    except CommandError as exc:   # match must not raise: say it when run
        return _fail(str(exc))
