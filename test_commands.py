"""Command contract and folder-name checks. Run: python test_commands.py"""
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).parent / "daemon"))
import config
import places
from commands import CommandError, normalize


def raises(fn):
    try:
        fn()
    except CommandError as exc:
        return str(exc)
    raise AssertionError("expected CommandError")


if __name__ == "__main__":
    assert normalize("Hey Jarvis, please open Firefox.") == "open Firefox"
    assert normalize("Could you lock the screen, please?") == "lock the screen"
    assert normalize("  Minimize   Chrome. ") == "Minimize Chrome"
    assert normalize("and minimize chrome.") == "minimize chrome"   # clipped "hey jarvis"
    assert normalize("android") == "android"
    assert normalize("pleased to meet you") == "pleased to meet you"
    config.load_config().places.aliases.home
    with tempfile.TemporaryDirectory() as d:
        for n in ("NewsWave", "RideStories", "RideStories-backend-api", "new",
                  "client-app-one", "client-app-two", ".hidden"):
            (Path(d) / n).mkdir()
        cfg = NS(places=NS(roots=[d, "/nonexistent"], aliases=NS(flames=f"{d}/new")))
        for said, want in {"news wave": "NewsWave", "News Waves": "NewsWave",
                           "the ride stories project": "RideStories",
                           "ride stories backend API": "RideStories-backend-api",
                           "flames": "new", "my new folder": "new"}.items():
            assert places.resolve(said, cfg).name == want, said
        assert "Did you mean" in raises(lambda: places.resolve("client app", cfg))
        for bad in ("../../etc", "/etc", "hidden", "banana", ".", "the"):
            raises(lambda: places.resolve(bad, cfg))
    print("test_commands: ok")
