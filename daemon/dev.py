"""Spoken git status and test runs for the folders in config.toml's [places]."""
import asyncio
import json
import os
import re
import shlex
import signal
from pathlib import Path
from types import SimpleNamespace

import places
from commands import Command, CommandError, normalize

LOG_PATH = Path.home() / ".local" / "share" / "flames" / "last-test.log"
GIT_TIMEOUT_S = 20
TAIL_BYTES = 1_000_000   # how much of the log is searched for a summary line

_GIT_RES = [re.compile(p, re.I) for p in (
    # "get" because that is how speech-to-text often hears "git"
    r"(?:(?:what's|what is|show|show me|tell me|check)\s+)?(?:the\s+)?"
    r"(?P<verb>git|get) status\s+(?:of|for|in|on)\s+(?P<name>.+)",
    r"(?:what|which) branch is\s+(?P<name>.+?)\s+on",
)]
_TEST_RES = [re.compile(p, re.I) for p in (
    r"run (?:(?:all )?the |all )?tests? (?:in|for|on|of)\s+(?P<name>.+)",
    r"run\s+(?P<name>.+?)\s+tests",
)]
_NO_NAME = {"the", "my", "all", "all the", "all my", "some", "these", "those"}


def match(text, cfg):
    text = normalize(text).replace("\u2019", "'")
    for regex in _GIT_RES:
        if m := regex.fullmatch(text):
            try:
                path = places.resolve(m["name"], cfg)
            except CommandError as exc:
                # "get status of my order" is ordinary chat, not a misheard folder
                if (m.groupdict().get("verb") or "").lower() == "get":
                    return None
                return _failing(exc)
            return Command(lambda: git_status(path, _label(path, cfg)))
    for regex in _TEST_RES:
        if m := regex.fullmatch(text):
            try:
                if m["name"].lower() in _NO_NAME:
                    raise CommandError("Which folder's tests should I run?")
                path = places.resolve(m["name"], cfg)
                label = _label(path, cfg)
                argv = _test_argv(path, label, cfg)
            except CommandError as exc:
                return _failing(exc)
            return Command(lambda: run_tests(path, label, argv, cfg),
                           confirm=f"Run tests in {label}?")
    return None


def _failing(exc):
    """Speak the problem instead of falling through to chat, where the LLM
    could invent a git status or claim that it ran the tests."""
    async def run():
        raise exc
    return Command(run)


def _label(path, cfg):
    """Prefer an alias: "flames" says more than the folder name "new"."""
    known = reversed(places.known_places(cfg).items())
    return next((name for name, p in known if p == path), path.name)


async def _start(argv, **kwargs):
    try:
        return await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.DEVNULL, start_new_session=True, **kwargs)
    except OSError:
        raise CommandError(f"I couldn't start {Path(argv[0]).name}.") from None


async def _finish(proc, awaitable, timeout):
    """Await the process; on timeout or cancellation kill its whole group."""
    try:
        return await asyncio.wait_for(awaitable, timeout)
    except BaseException:
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await proc.wait()
        raise


# --- git -------------------------------------------------------------------

async def git_status(path, label):
    path = path.resolve()
    proc = await _start(
        ["git", "-c", "core.fsmonitor=false", "status", "--porcelain=v2",
         "--branch", "--untracked-files=all"],
        cwd=path, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        # the ceiling stops a plain folder from reporting a parent's repository
        env=os.environ | {"GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C",
                          "GIT_CEILING_DIRECTORIES": str(path.parent)})
    try:
        out, err = await _finish(proc, proc.communicate(), GIT_TIMEOUT_S)
    except asyncio.TimeoutError:
        raise CommandError(f"Git took too long in {label}.") from None
    if proc.returncode:
        if b"not a git repository" in err:
            raise CommandError(f"{label} is not a git repository.")
        raise CommandError(f"Git couldn't read {label}.")
    return _describe(out.decode(errors="replace"), label)


def _describe(porcelain, label):
    head, changed, untracked = {}, 0, 0
    for line in porcelain.splitlines():
        if line.startswith("# "):
            key, _, value = line[2:].partition(" ")
            head[key] = value
        elif line[:2] in ("1 ", "2 ", "u "):
            changed += 1
        elif line.startswith("? "):
            untracked += 1

    branch = head.get("branch.head", "")
    where = ("not on a branch, the head is detached" if branch == "(detached)"
             else f"on {branch}")
    if head.get("branch.oid") == "(initial)":
        where += " with no commits yet"
    counts = [f"{n} {kind} file{'' if n == 1 else 's'}"
              for n, kind in ((changed, "changed"), (untracked, "untracked")) if n]
    first = f"{label} is {where}, with {' and '.join(counts) or 'nothing to commit'}."

    if branch == "(detached)" or head.get("branch.oid") == "(initial)":
        return first
    if "branch.upstream" not in head:
        return f"{first} It has no upstream branch."
    if "branch.ab" not in head:
        return f"{first} Its upstream branch is gone."
    ahead, behind = (int(n[1:]) for n in head["branch.ab"].split())
    if ahead and behind:
        drift = f"{ahead} ahead and {behind} behind"
    elif ahead:
        drift = f"{ahead} ahead of"
    elif behind:
        drift = f"{behind} behind"
    else:
        drift = "level with"
    # we never fetch, so this can only describe the last known upstream
    return f"{first} It is {drift} its upstream as of the last fetch."


# --- tests -----------------------------------------------------------------

def _read(path):
    try:
        return path.read_text(errors="replace")
    except OSError:
        return ""


def _test_argv(path, label, cfg):
    override = vars(getattr(cfg.dev, "tests", SimpleNamespace())).get(path.name)
    if override:
        try:
            argv = shlex.split(override)
        except ValueError:
            argv = []
        if not argv:
            raise CommandError(f"The test command configured for {label} is not valid.")
        return argv
    try:
        script = json.loads(_read(path / "package.json"))["scripts"]["test"]
    except (ValueError, KeyError, TypeError):
        script = ""
    if isinstance(script, str) and script.strip() and "no test specified" not in script:
        return ["npm", "test"]
    if _uses_pytest(path):
        python = path / ".venv" / "bin" / "python"
        return [str(python) if python.exists() else "python3", "-m", "pytest"]
    raise CommandError(f"I couldn't find any tests to run in {label}.")


def _uses_pytest(path):
    return (any((path / n).is_file() for n in ("pytest.ini", ".pytest.ini", "conftest.py"))
            or "[tool.pytest" in _read(path / "pyproject.toml")
            or "[tool:pytest]" in _read(path / "setup.cfg")
            or "[pytest]" in _read(path / "tox.ini")
            # needs Python in it: a JavaScript project may have tests/ as well
            or any((path / "tests").rglob("*.py")))


def _child_env(cfg):
    """Project code has no business seeing the assistant's own credentials."""
    ours = {cfg.cloud.api_key_env, cfg.cloud.base_url_env}
    return {k: v for k, v in os.environ.items() if k not in ours}


async def run_tests(path, label, argv, cfg):
    timeout = cfg.dev.test_timeout_s
    # Output goes straight to the file, so memory stays flat however much is
    # printed, and a background process the tests leave behind can't hold a
    # pipe open and make a finished run look hung.
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        log = LOG_PATH.open("wb")
    except OSError:
        raise CommandError("I couldn't write the test log.") from None
    with log:
        proc = await _start(argv, cwd=path, stdout=log, stderr=asyncio.subprocess.STDOUT,
                            env=_child_env(cfg) | {"CI": "1"})
        try:
            code = await _finish(proc, proc.wait(), timeout)
        except asyncio.TimeoutError:
            raise CommandError(f"I stopped the tests in {label}. They were still "
                               f"running after {timeout} seconds.") from None
    return _verdict(code, _tail(LOG_PATH), label, "pytest" in argv)


def _tail(path):
    with path.open("rb") as f:
        f.seek(max(0, f.seek(0, os.SEEK_END) - TAIL_BYTES))
        return re.sub(r"\x1b\[[0-9;]*m", "", f.read().decode(errors="replace"))


_SUMMARY_RES = [re.compile(p, re.M) for p in (
    r"^=*[ ]*((?:\d+ [a-z]+(?:, )?)+) in [\d.]+s\b.*$",          # pytest
    r"^[ ]*Tests:?[ ]+(\d+ [a-z]+(?:(?:, | \| )\d+ [a-z]+)*).*$",  # jest, vitest
)]


def _counts(output):
    """(passed, failed), or None unless there is exactly one summary line.
    With several (a monorepo, say) any single one would understate the run."""
    found = []
    for regex in _SUMMARY_RES:
        for m in regex.finditer(output):
            n = {word.rstrip("s"): int(num)
                 for num, word in re.findall(r"(\d+) ([a-z]+)", m[1])}
            found.append((n.get("passed", 0), n.get("failed", 0) + n.get("error", 0)))
    for m in re.finditer(r"^[^\w\n]{0,20}(\d+)/(\d+) (?:tests? )?passed\b", output, re.M):
        found.append((int(m[1]), int(m[2]) - int(m[1])))
    return found[0] if len(found) == 1 else None


def _verdict(code, output, label, is_pytest):
    """The exit code alone decides; counts only add detail."""
    if is_pytest and "No module named pytest" in output and code:
        raise CommandError(f"Pytest isn't installed for {label}.")
    if is_pytest and code == 5:
        return f"Pytest found no tests in {label}."
    passed, failed = _counts(output) or (0, 0)
    if code:
        detail = f": {failed} failed, {passed} passed" if failed > 0 else ""
        return f"Tests failed in {label}{detail}."
    if failed > 0:
        return (f"The test command in {label} succeeded, "
                f"but its output reports {failed} failed.")
    return f"Tests passed in {label}{f': {passed} passed' if passed else ''}."
