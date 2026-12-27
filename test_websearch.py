"""Web search checks; no browser opens. Run: python test_websearch.py"""
import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).parent / "daemon"))
import websearch
from commands import CommandError

CFG = NS(search=NS(url="https://www.google.com/search?q={query}"))
CALLS = []


def fake_exec(code=0, delay=0.0, error=None):
    async def spawn(*args, **kw):
        if error:
            raise error
        CALLS.append((args, kw))

        async def wait():
            await asyncio.sleep(delay)
            return code
        return NS(wait=wait)
    return spawn


async def main():
    real = asyncio.create_subprocess_exec
    try:
        asyncio.create_subprocess_exec = fake_exec()
        for said, want in {
            "Search for python decorators.": "python+decorators",
            "Hey Jarvis, search the web for C++ & Rust": "C%2B%2B+%26+Rust",
            "google best pizza near me": "best+pizza+near+me",
            "Look up asyncio on Google": "asyncio",
            "look asyncio up on google": "asyncio",
            "search google for $(reboot); ls": "%24%28reboot%29%3B+ls",
            "search for café 100%": "caf%C3%A9+100%25",
            "search for what is a monad": "what+is+a+monad",
            "search online for {query}": "%7Bquery%7D",
        }.items():
            cmd = websearch.match(said, CFG)
            assert cmd, said
            assert not CALLS, "match must not have side effects"
            assert (await cmd.run()).startswith("Searching for "), said
            args, kw = CALLS.pop()
            assert args == ("xdg-open", "https://www.google.com/search?q=" + want), args
            assert kw["start_new_session"] is True
            assert {kw[k] for k in ("stdin", "stdout", "stderr")} == {
                asyncio.subprocess.DEVNULL}

        for said in ("google is a company", "Google Chrome", "open google chrome",
                     "search for my keys", "search for the config file",
                     "search for errors in this project", "the search for meaning",
                     "search for meaning is a human trait", "google it", "search",
                     "search for", "how does google work", "I should google that",
                     "what is a binary search", "look up", "Google announced a phone"):
            assert websearch.match(said, CFG) is None, said

        cmd = websearch.match("google cats", CFG)
        for spawn in (fake_exec(code=3), fake_exec(error=FileNotFoundError())):
            asyncio.create_subprocess_exec = spawn
            try:
                await cmd.run()
            except CommandError:
                continue
            raise AssertionError("expected CommandError")

        asyncio.create_subprocess_exec = fake_exec(delay=0.8)
        start = time.monotonic()
        await cmd.run()
        assert time.monotonic() - start < 0.75, "must not wait for the browser"
        assert len(websearch._OPENING) == 1
        await asyncio.sleep(0.5)
        assert not websearch._OPENING, "child must be reaped"
    finally:
        asyncio.create_subprocess_exec = real


if __name__ == "__main__":
    asyncio.run(main())
    print("test_websearch: ok")
