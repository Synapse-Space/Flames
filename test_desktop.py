"""Desktop voice commands. Run: python test_desktop.py

Every subprocess is faked: nothing here opens, moves or closes a real window.
"""
import asyncio
import atexit
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).parent / "daemon"))
import desktop
from commands import CommandError
from desktop import NeedsConfirm

TMP = Path(tempfile.mkdtemp(prefix="flames-test-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
USER, SYSTEM = TMP / "user", TMP / "system"
os.environ["HOME"] = str(TMP)
os.environ["XDG_CURRENT_DESKTOP"] = "ubuntu:GNOME"
desktop._data_dirs = lambda: [USER, SYSTEM]


def entry(id_, name, exe, extra="", base=SYSTEM):
    path = base / "applications" / f"{id_}.desktop"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"[Desktop Entry]\nType=Application\nName={name}\nExec={exe}\n"
                    f"{extra}\n[Desktop Action new]\nName=Other\nExec=other\n")


entry("google-chrome", "Google Chrome", "/usr/bin/google-chrome-stable %U",
      "StartupWMClass=google-chrome")
entry("chromium_chromium", "Chromium Web Browser", "/snap/bin/chromium %U",
      "StartupWMClass=chromium")
entry("chromium_daemon", "Chromium Web Browser", "/usr/bin/false", "OnlyShowIn=UbuntuFrame;")
entry("firefox_firefox", "Firefox", "/snap/bin/firefox %u", "StartupWMClass=firefox_firefox")
entry("code", "Visual Studio Code", "/usr/share/code/code %F", "StartupWMClass=Code")
entry("antigravity", "Antigravity", "/usr/share/antigravity/antigravity %F")
entry("antigravity", "Antigravity IDE", "/opt/antigravity/antigravity-ide %U",
      "StartupWMClass=Antigravity", USER)
entry("org.gnome.Nautilus", "Files", "nautilus --new-window %U")
entry("org.gnome.Terminal", "Terminal", "gnome-terminal",
      "StartupWMClass=Gnome-terminal\nOnlyShowIn=GNOME;Unity;")
entry("org.gnome.Calculator", "Calculator", "gnome-calculator")
entry("org.gnome.TextEditor", "Text Editor", "gnome-text-editor %U")
entry("snap-store_snap-store", "App Center", "/snap/bin/snap-store %U")
entry("libreoffice-writer", "LibreOffice Writer", "libreoffice --writer %U",
      "StartupWMClass=libreoffice-writer")
entry("libreoffice-calc", "LibreOffice Calc", "libreoffice --calc %U",
      "StartupWMClass=libreoffice-calc")
entry("org.wails.netbird", "NetBird", "env WEBKIT=1 /usr/bin/netbird-ui")
entry("north", "Meet North", "north")
entry("south", "Meet South", "south")
entry("flames", "Flames", "flames-toggle.sh")
entry("secret", "Secret", "secret", "NoDisplay=true")
entry("kde", "Kde Thing", "kde", "NotShowIn=KDE;GNOME;")
entry("gone", "Gone", "gone")
entry("gone", "Gone", "gone", "Hidden=true", USER)
(SYSTEM / "applications" / "broken.desktop").write_text("not an ini file")

for folder in ("NewsWave", "RideStories", "RideStories-backend-api", "new"):
    (TMP / "projects" / folder).mkdir(parents=True)
(TMP / "Downloads").mkdir()
CFG = NS(
    apps=NS(**{"firefox": "firefox --profile x", "music-player": "mpv --idle",
               "oops": "bad 'quote", "number": 7}),
    places=NS(roots=[str(TMP / "projects")],
              aliases=NS(downloads=str(TMP / "Downloads"),
                         flames=str(TMP / "projects" / "new"))))

# --- a fake X session -----------------------------------------------------

CHROME, ROBOT, CHROMIUM, TERM, CODE, IDE, WRITER, ICONS, OVERLAY = range(0x101, 0x10A)
WINDOWS, GEOMETRY, CALLS = {}, {}, []
ACTIVE, MISSING, HANG, EXIT = [CHROME], set(), set(), {}


def win(instance, cls, title, desk=0, states="", shadow="", border=""):
    return dict(instance=instance, cls=cls, title=title, desk=desk, states=states,
                shadow=shadow, border=border)


def reset():
    CALLS.clear(), MISSING.clear(), HANG.clear(), EXIT.clear(), GEOMETRY.clear()
    WINDOWS.clear()
    ACTIVE[0] = CHROMIUM
    WINDOWS.update({   # bottom to top
        ICONS: win("gjs", "Gjs", "Desktop Icons 1"),
        CHROMIUM: win("chromium", "Chromium", "Chat - Chromium", border="0, 0, 37, 0"),
        TERM: win("gnome-terminal-server", "Gnome-terminal", "* vim", 0xFFFFFFFF,
                  shadow="22, 22, 19, 25"),
        CODE: win("code", "Code", "main.py - new - Visual Studio Code"),
        IDE: win("antigravity ide", "Antigravity IDE", 'say "code" - Antigravity'),
        CHROME: win("google-chrome", "Google-chrome", "how to close code - Google Chrome"),
        ROBOT: win("google-chrome (/home/u/.cache/ms playwright/x)", "Google-chrome", "t"),
        OVERLAY: win("flames-overlay", "flames-overlay", "Flames"),
    })


def xprop_window(w):
    def line(name, value):
        return f"{name}(X) = {value}\n" if value else f"{name}:  not found.\n"
    title = w["title"].replace('"', '\\"')
    return (f'WM_CLASS(STRING) = "{w["instance"]}", "{w["cls"]}"\n'
            f'_NET_WM_NAME(UTF8_STRING) = "{title}"\n'
            + line("_NET_WM_DESKTOP", str(w["desk"])) + line("_NET_WM_STATE", w["states"])
            + line("_GTK_FRAME_EXTENTS", w["shadow"]) + line("_NET_FRAME_EXTENTS", w["border"]))


def answer(argv):
    if argv[:2] == ("xprop", "-root"):
        return {
            "_NET_CLIENT_LIST_STACKING": "_NET_CLIENT_LIST_STACKING(WINDOW): window id # "
                                         + ", ".join(map(hex, WINDOWS)),
            "_GTK_WORKAREAS_D0": "_GTK_WORKAREAS_D0(CARDINAL) = "
                                 "1920, 0, 1920, 1080, 64, 32, 1856, 1168",
            "_NET_NUMBER_OF_DESKTOPS": "_NET_NUMBER_OF_DESKTOPS(CARDINAL) = 2",
            "_NET_CURRENT_DESKTOP": "_NET_CURRENT_DESKTOP(CARDINAL) = 0"}[argv[2]]
    if argv[0] == "xprop":
        w = WINDOWS.get(int(argv[2], 16))
        return xprop_window(w) if w else None
    if argv[1] == "getactivewindow":
        return str(ACTIVE[0]) if ACTIVE[0] else None
    if argv[1] == "getwindowgeometry":
        x, y, w, h = GEOMETRY.get(int(argv[3]), (0, 0, 1920, 1200))
        return f"WINDOW=1\nX={x}\nY={y}\nWIDTH={w}\nHEIGHT={h}\nSCREEN=0\n"
    return ""


class FakeProc:
    def __init__(self, argv):
        self.argv, self.killed = argv, False
        self.out = answer(argv)
        self.returncode = EXIT.get(argv[0], 0 if self.out is not None else 1)

    async def communicate(self):
        if self.argv[0] in HANG:
            await asyncio.sleep(30)
        return (self.out or "").encode(), None

    async def wait(self):
        return self.returncode

    def kill(self):
        self.killed = True


async def fake_exec(*argv, **kw):
    assert all(isinstance(a, str) for a in argv), argv
    if argv[0] in MISSING:
        raise FileNotFoundError(argv[0])
    if argv[0] in ("wmctrl", "xdotool", "xprop"):
        if argv[0] == "wmctrl" or argv[1] == "windowminimize":
            CALLS.append(argv)
    else:
        assert kw["start_new_session"] and kw["stdout"] == asyncio.subprocess.DEVNULL
        CALLS.append(argv)
    return FakeProc(argv)


def forbidden(*a, **k):
    raise AssertionError("a test tried to run a real program")


asyncio.create_subprocess_exec = fake_exec
asyncio.create_subprocess_shell = subprocess.Popen = os.system = forbidden

# --- helpers --------------------------------------------------------------


def say(text, answer_yes=None, fresh=True):
    """What is spoken. Questions come back as "ASK ...", errors as "ERR ..."."""
    if fresh:
        reset()
    CALLS.clear()
    cmd = desktop.match(text, CFG)
    assert cmd is not None, f"not matched: {text}"
    assert not CALLS, "match must have no side effects"

    async def go():
        try:
            return await cmd.run()
        except NeedsConfirm as ask:
            if answer_yes is None:
                return f"ASK {ask.question}"
            answer_yes()
            return await ask.run()
    try:
        return asyncio.run(go())
    except CommandError as exc:
        return f"ERR {exc}"


def ran(text, *argvs, **kw):
    reply = say(text, **kw)
    assert CALLS == list(argvs), f"{text!r}: {reply!r} {CALLS}"
    return reply


def closes(*ids):
    return [("wmctrl", "-i", "-c", hex(i)) for i in ids]


# --- tests ----------------------------------------------------------------

def test_discovery():
    names = {a.id: a.name for a in desktop.installed_apps()}
    assert names["antigravity"] == "Antigravity IDE", "the user's entry must win"
    assert not {"secret", "kde", "gone", "chromium_daemon", "flames", "broken"} & set(names)
    assert len(names) == 15, names


def test_open_apps():
    for text, id_ in {
            "Open Google Chrome.": "google-chrome", "open chrome": "google-chrome",
            "Launch the calculator, please.": "org.gnome.Calculator",
            "open calculater": "org.gnome.Calculator", "Open VS Code.": "code",
            "Hey Jarvis, open Anti-Gravity.": "antigravity",
            "open chromium": "chromium_chromium", "open the store": "snap-store_snap-store",
            "open the browser": "google-chrome", "start net bird": "org.wails.netbird",
            "open a new terminal": "org.gnome.Terminal", "open word": "libreoffice-writer",
            "start the terminal": "org.gnome.Terminal", "open files": "org.gnome.Nautilus",
            "open the chrome browser": "google-chrome"}.items():
        ran(text, ("gtk-launch", id_))
    assert ran("Open Firefox.", ("firefox", "--profile", "x")) == "Opening Firefox."
    assert ran("open music player", ("mpv", "--idle")) == "Opening music player."
    assert say("open meet nouth") == "ERR Did you mean Meet North or Meet South?"
    for text in ("open oops", "open number"):
        assert "is broken" in ran(text), text
    assert say("Open Photoshop.") == "ERR I don't know an app or folder called Photoshop."
    reset()
    MISSING.add("gtk-launch")
    assert say("open chrome", fresh=False) == "ERR I couldn't start Google Chrome."
    reset()
    EXIT["gtk-launch"] = 2
    assert say("open chrome", fresh=False) == "ERR I couldn't start Google Chrome."


def test_open_folders():
    news, new, rides = (str(TMP / "projects" / d) for d in ("NewsWave", "new", "RideStories"))
    ide = "/opt/antigravity/bin/antigravity-ide"
    for text, argv in {
            "Open News Wave in Anti-Gravity.": (ide, news),
            "open news wave in antigravity": (ide, news),
            "Open NewsWave with Visual Studio Code.": ("code", news),
            "open the news wave folder in VS Code": ("code", news),
            "open flames in code": ("code", new),
            "open news wave in the terminal": ("gnome-terminal", f"--working-directory={news}"),
            "Open terminal in Ride Stories.": ("gnome-terminal", f"--working-directory={rides}"),
            "open a terminal in the news wave folder":
                ("gnome-terminal", f"--working-directory={news}"),
            "open code in news wave": ("code", news),
            "open news wave in files": ("gio", "open", news),
            "open news wave": ("gio", "open", news),
            "open new": ("gio", "open", new), "open flames": ("gio", "open", new),
            "Open Downloads folder.": ("gio", "open", str(TMP / "Downloads"))}.items():
        ran(text, argv)
    assert say("open news wave in code") == "Opening NewsWave in Code."
    assert "folder called" in ran("open mystery in terminal")
    assert "folder called" in ran("open the mystery folder")


def test_window_verbs():
    def w(flag, wid, *rest):
        return ("wmctrl", "-i", flag, hex(wid), *rest)
    maxi = "maximized_vert,maximized_horz"
    ran("Minimise Chrome.", ("xdotool", "windowminimize", str(CHROME)),
        ("xdotool", "windowminimize", str(ROBOT)))
    ran("minimize this window", ("xdotool", "windowminimize", str(CHROMIUM)))
    ran("maximise chrome", w("-a", CHROME), w("-r", CHROME, "-b", f"add,{maxi}"))
    ran("Maximize it.", w("-a", CHROMIUM), w("-r", CHROMIUM, "-b", f"add,{maxi}"))
    ran("unmaximise code", w("-r", CODE, "-b", f"remove,{maxi}"))
    ran("restore code", w("-r", CODE, "-b", f"remove,{maxi}"))
    reset()
    WINDOWS[CODE]["states"] = "_NET_WM_STATE_HIDDEN, _NET_WM_STATE_MAXIMIZED_VERT"
    ran("restore code", w("-a", CODE), fresh=False)
    for text in ("full screen code", "make code fullscreen", "fullscreen VS Code"):
        assert ran(text, w("-a", CODE), w("-r", CODE, "-b", "add,fullscreen"))
    assert say("exit full screen") == "ERR This window isn't full screen."
    WINDOWS[CHROMIUM]["states"] = "_NET_WM_STATE_FULLSCREEN"
    ran("Exit fullscreen.", w("-r", CHROMIUM, "-b", "remove,fullscreen"), fresh=False)
    for text in ("Switch to Chrome.", "focus chrome", "go to google chrome", "show me chrome"):
        ran(text, w("-a", CHROME))
    ran("switch to the terminal", w("-a", TERM))
    ran("switch to antigravity", w("-a", IDE))
    ran("show desktop", ("wmctrl", "-k", "on"))
    ran("Minimise everything.", ("wmctrl", "-k", "on"))
    ran("restore all windows", ("wmctrl", "-k", "off"))
    ran("bring my windows back", ("wmctrl", "-k", "off"))
    assert say("switch to calculator") == "ERR Calculator isn't open."


def test_class_isolation():
    assert say("close chrome") == "ASK Close all 2 Google Chrome windows?"
    ran("close chrome", *closes(ROBOT, CHROME)[::-1], answer_yes=lambda: None)
    ran("close chromium", *closes(CHROMIUM), answer_yes=lambda: None)
    # Chrome's title mentions code, and so does Antigravity's
    ran("close code", *closes(CODE))
    reset()
    del WINDOWS[CHROMIUM]
    assert say("close chromium", fresh=False) == "ERR Chromium Web Browser isn't open."
    reset()
    WINDOWS[WRITER] = win("libreoffice", "libreoffice-writer", "essay")
    assert say("close libreoffice calc", fresh=False) == "ERR LibreOffice Calc isn't open."


def test_close_policy():
    assert ran("Close VS Code.", *closes(CODE)) == "Closing Visual Studio Code."
    for title in ("● main.py - Visual Studio Code", "*main.py"):
        reset()
        WINDOWS[CODE]["title"] = title
        assert say("close code", fresh=False).startswith("ASK Visual Studio Code has unsaved")
        assert not CALLS
    assert say("close antigravity").startswith("ASK Close Antigravity IDE?")
    assert say("close this").startswith("ASK Close Chromium Web Browser?")
    assert not CALLS
    ran("close the window", *closes(CHROMIUM), answer_yes=lambda: None)
    assert say("close calculator") == "ERR Calculator isn't open."
    assert say("Close Photoshop.") == "ERR I don't know an app called Photoshop."

    # opened after the question: not covered by the yes
    def another():
        WINDOWS[0x999] = win("google-chrome", "Google-chrome", "new")
    ran("close chrome", *closes(CHROME, ROBOT), answer_yes=another)

    # one id now belongs to another app, and must survive
    def reuse():
        WINDOWS[CHROME] = win("code", "Code", "● precious.py")
    ran("close chrome", *closes(ROBOT), answer_yes=reuse)
    assert ran("close antigravity", answer_yes=lambda: WINDOWS.pop(IDE)) \
        == "Antigravity IDE is already closed."


def test_this_is_never_ours():
    for active in (OVERLAY, ICONS, 0):
        for text in ("close this", "minimise this", "tile this left"):
            reset()
            ACTIVE[0] = active
            assert say(text, fresh=False) == "ERR I can't tell which window you mean."
            assert not CALLS
    assert say("close flames").startswith("ERR I don't know an app")


def test_tiling():
    laptop, monitor = (64, 32, 1856, 1168), (1920, 0, 1920, 1080)
    areas = [monitor, laptop]
    half = desktop._half
    assert half(areas, (960, 600), "left") == (64, 32, 928, 1168)
    assert half(areas, (960, 600), "right") == (992, 32, 928, 1168)
    assert half(areas, (2880, 540), "left") == (1920, 0, 960, 1080)
    assert half(areas, (2880, 540), "right") == (2880, 0, 960, 1080)
    assert half(areas, (10, 5), "left")[0] == 64, "under the dock is still the laptop"
    assert half([(0, 0, 101, 50)], (0, 0), "right") == (50, 0, 51, 50)

    def tiled(text, wid, geometry):
        reset()
        GEOMETRY[wid] = geometry
        say(text, fresh=False)
        assert [c[2:] for c in CALLS[:3]] == [
            ("-a", hex(wid)), ("-r", hex(wid), "-b", "remove,fullscreen"),
            ("-r", hex(wid), "-b", "remove,maximized_vert,maximized_horz")], CALLS
        return CALLS[3][5]
    full, external = (64, 32, 1856, 1168), (1920, 0, 1920, 1080)
    assert tiled("Tile code left.", CODE, full) == "1,64,32,928,1168"
    assert tiled("snap code to the right", CODE, full) == "1,992,32,928,1168"
    assert tiled("move code to the right half", CODE, external) == "1,2880,0,960,1080"
    # the window manager's title bar is added on top of what we ask for
    assert tiled("tile this left", CHROMIUM, full) == "1,64,32,928,1131"
    # an app-drawn shadow must hang outside the half
    assert tiled("tile terminal left", TERM, external) == "1,1898,-19,1004,1124"


def test_workspaces():
    ran("Move code to workspace two.", ("wmctrl", "-i", "-r", hex(CODE), "-t", "1"))
    ran("move this to the next workspace", ("wmctrl", "-i", "-r", hex(CHROMIUM), "-t", "1"))
    ran("switch to workspace 1", ("wmctrl", "-s", "0"))
    ran("Go to workspace to.", ("wmctrl", "-s", "1"))
    ran("go to the next workspace", ("wmctrl", "-s", "1"))
    assert "no previous workspace" in ran("go to previous workspace")
    assert say("switch to workspace 5") == "ERR There is no workspace 5. You have 2."
    assert "no workspace 0" in say("switch to workspace 0")
    assert "external monitor" in ran("move terminal to workspace 2")


def test_tool_failures():
    reset()
    MISSING.add("wmctrl")
    assert say("switch to chrome", fresh=False) == "ERR I can't do that. wmctrl isn't installed."
    MISSING.add("xprop")
    assert "xprop isn't installed" in say("close chrome", fresh=False)
    reset()
    HANG.add("wmctrl")
    desktop.TIMEOUT_S = 0.05
    assert say("switch to chrome", fresh=False) == "ERR The desktop isn't responding."
    desktop.TIMEOUT_S = 5


def test_chat_is_left_alone():
    for text in (
            "close the deal with Acme", "open question about Python", "go to sleep",
            "show me how to sort a list", "open the pod bay doors", "start work",
            "start a conversation about X", "private mode", "switch to private",
            "switch to private mode", "switch to public", "start private mode",
            "open private mode", "start a timer for five minutes", "start timer", "",
            "close enough", "quit smoking", "open the door", "open source",
            "open a new folder", "open it", "close the door", "maximise profit",
            "minimise the risk", "focus on your breathing", "move fast to the left",
            "restore order", "show me the weather", "I want to open chrome",
            "how do I close firefox", "what is chrome", "open", "close", "the terminal",
            "put the cup on the left", "switch to Spanish", "show timers",
            "start a conversation with files", "exit strategy"):
        assert desktop.match(text, CFG) is None, text


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print(f"{name}: ok")
    print("test_desktop: ok")
