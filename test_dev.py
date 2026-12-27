"""Git status and test-runner commands. Run: python test_dev.py"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).parent / "daemon"))
import dev
from commands import CommandError


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t",
                    "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
                    *args], cwd=cwd, check=True, capture_output=True)


def say(text, cfg):
    """(confirm, reply) for a sentence that must be a command."""
    cmd = dev.match(text, cfg)
    assert cmd is not None, f"not matched: {text}"
    try:
        return cmd.confirm, asyncio.run(cmd.run())
    except CommandError as exc:
        return cmd.confirm, f"ERR {exc}"


def alive(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return False


def wait_for(check):
    deadline = time.time() + 5
    while not check():
        assert time.time() < deadline, "timed out waiting"
        time.sleep(0.02)


def test_git(root, cfg):
    repo = root / "NewsWave"
    git(root, "init", "-q", "-b", "main", "NewsWave")
    assert "on main with no commits yet" in say("git status of news wave", cfg)[1]
    (repo / "a").write_text("1")
    (repo / "b").write_text("1")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "one")
    want = "NewsWave is on main, with nothing to commit. It has no upstream branch."
    for said in ("git status of news wave", "What's the git status of News Wave?",
                 "What\u2019s the git status of the news wave project?",
                 "git status for news wave", "get status of news wave",
                 "Hey Jarvis, what branch is news wave on?"):
        assert say(said, cfg) == (None, want), (said, say(said, cfg))

    git(root, "init", "-q", "--bare", "-b", "main", "origin.git")
    git(repo, "remote", "add", "origin", str(root / "origin.git"))
    git(repo, "push", "-qu", "origin", "main")
    assert "level with its upstream" in say("git status of news wave", cfg)[1]
    git(repo, "commit", "-q", "--allow-empty", "-m", "two")
    assert "It is 1 ahead of its" in say("git status of news wave", cfg)[1]
    git(repo, "push", "-q")
    git(repo, "reset", "-q", "--hard", "HEAD~1")
    assert "It is 1 behind its" in say("git status of news wave", cfg)[1]
    git(repo, "commit", "-q", "--allow-empty", "-m", "three")
    (repo / "a").write_text("2")
    git(repo, "mv", "b", "c")
    (repo / "sub").mkdir()
    (repo / "sub" / "x y").write_text("")
    (repo / "sub" / "z").write_text("")
    index = (repo / ".git" / "index").read_bytes()
    reply = say("git status of news wave", cfg)[1]
    assert reply == ("NewsWave is on main, with 2 changed files and 2 untracked files. "
                     "It is 1 ahead and 1 behind its upstream as of the last fetch."), reply
    assert (repo / ".git" / "index").read_bytes() == index, "status must be read-only"
    git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    assert "upstream branch is gone" in say("git status of news wave", cfg)[1]
    git(repo, "checkout", "-q", "--detach")
    assert "head is detached" in say("what branch is news wave on", cfg)[1]

    (root / "plain").mkdir()
    assert say("git status of plain", cfg)[1] == "ERR plain is not a git repository."
    # a plain folder inside a repository must not report its parent
    (repo / "nested").mkdir()
    inner = NS(places=NS(roots=[str(repo)], aliases=NS()), dev=cfg.dev)
    assert "not a git repository" in say("git status of nested", inner)[1]
    assert "don't know a folder" in say("git status of banana", cfg)[1]


def test_detection(root, cfg):
    def project(name, files):
        for rel, body in files.items():
            f = root / name / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(body)
        return dev._test_argv(root / name, name, cfg)

    def pkg(script):
        return json.dumps({"scripts": {"test": script}})

    def nothing(name, files):
        try:
            argv = project(name, files)
        except CommandError as exc:
            assert "couldn't find any tests" in str(exc)
        else:
            raise AssertionError(argv)

    placeholder = pkg('echo "Error: no test specified" && exit 1')
    assert project("jsapp", {"package.json": pkg("vitest")}) == ["npm", "test"]
    nothing("placeholder", {"package.json": placeholder})
    nothing("broken", {"package.json": "{oops"})
    nothing("oddscripts", {"package.json": '{"scripts": []}'})
    nothing("jstests", {"tests/a.test.js": ""})
    system = ["python3", "-m", "pytest"]
    assert project("mixed", {"package.json": placeholder, "tests/test_a.py": ""}) == system
    assert project("ini", {"pyproject.toml": "[tool.pytest.ini_options]"}) == system
    assert project("venvd", {"pytest.ini": "", ".venv/bin/python": ""}) == [
        str(root / "venvd/.venv/bin/python"), "-m", "pytest"]
    assert dev._test_argv(root / "over", "over", cfg) == ["prog", "two words"]

    for said in ("run tests in jsapp", "run the tests for JS app", "Run JS app tests.",
                 "please run the jsapp tests", "run all the tests in jsapp"):
        cmd = dev.match(said, cfg)
        assert cmd and cmd.confirm == "Run tests in jsapp?", said
    assert dev.match("run tests in favourite", cfg).confirm == "Run tests in favourite?"
    for said, want in {"run tests in banana": "don't know a folder",
                       "run the tests": "Which folder",
                       "run some tests": "Which folder",
                       "run tests in placeholder": "couldn't find any tests"}.items():
        confirm, reply = say(said, cfg)
        assert confirm is None and want in reply, (said, reply)


def test_runs(root, cfg):
    """The project's test command is a small script, set through the override."""
    proj = root / "fake"
    proj.mkdir()

    def run(body):
        (proj / "t.py").write_text(body)
        return say("run tests in fake", cfg)[1]

    assert run("import os, sys; assert os.environ['CI'] == '1' and not sys.stdin.read();"
               "print(os.getcwd()); print('4/4 passed')") == "Tests passed in fake: 4 passed."
    assert dev.LOG_PATH.read_text() == f"{proj}\n4/4 passed\n"
    assert run("print('all tests passed')") == "Tests passed in fake."
    assert run("print('all 9 passed'); print('9/9 passed'); raise SystemExit(3)") == \
        "Tests failed in fake."
    assert run("print('== 2 failed, 3 passed, 1 warning in 0.12s ==')\nraise SystemExit(1)") \
        == "Tests failed in fake: 2 failed, 3 passed."
    assert "reports 2 failed" in run("print('3/5 passed')")
    # a background process holding stdout must not make a finished run hang
    began = time.time()
    run("import subprocess; p = subprocess.Popen(['sleep', '8']);"
        "open('bg.pid', 'w').write(str(p.pid))")
    assert time.time() - began < 1.5
    os.kill(int((proj / "bg.pid").read_text()), 9)
    # far more output than the tail that gets parsed
    assert run("for _ in range(300): print('x' * 10000)\nprint('7/7 passed')") == \
        "Tests passed in fake: 7 passed."
    assert dev.LOG_PATH.stat().st_size > 3_000_000

    spawn = ("import subprocess, time; p = subprocess.Popen(['sleep', '60']);"
             "f = open('gc.tmp', 'w'); f.write(str(p.pid)); f.close();"
             "import os; os.rename('gc.tmp', 'gc.pid'); time.sleep(60)")
    pid_file = proj / "gc.pid"
    assert "still running after 2 seconds" in run(spawn)
    pid = int(pid_file.read_text())
    wait_for(lambda: not alive(pid))
    pid_file.unlink()

    async def cancel():
        task = asyncio.create_task(dev.match("run tests in fake", cfg).run())
        ticks = 0
        while not pid_file.exists():
            await asyncio.sleep(0.02)
            ticks += 1
            assert ticks < 90, "grandchild never started"
        pid = int(pid_file.read_text())
        assert alive(pid) and ticks > 0
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            return pid
        raise AssertionError("cancellation was swallowed")
    pid = asyncio.run(cancel())
    wait_for(lambda: not alive(pid))

    assert "couldn't start prog" in say("run tests in over", cfg)[1]


def test_counts():
    for output, want in {
        "===== 12 passed in 3.40s =====": (12, 0),
        "3 passed, 2 errors in 1.0s": (3, 2),
        "Tests:       1 failed, 2 passed, 3 total": (2, 1),
        "      Tests  1 failed | 2 passed (3)": (2, 1),
        "      Tests  3 passed (3)": (3, 0),
        "5/6 passed": (5, 1),
        "3 passed in 0.1s\n4 passed in 0.1s": None,
        "12 passed the exam": None,
        "": None,
    }.items():
        assert dev._counts(output) == want, (output, dev._counts(output))
    assert "found no tests" in dev._verdict(5, "no tests ran in 0.01s", "x", True)
    try:
        dev._verdict(1, "python3: No module named pytest", "x", True)
    except CommandError as exc:
        assert "isn't installed" in str(exc)
    else:
        raise AssertionError("missing pytest must not read as a test failure")


def test_negatives(cfg):
    for said in ("I should run tests more often", "start working on the essay",
                 "what is git status", "how do I run tests in python",
                 "tell me about git", "get status of my order", "run a marathon",
                 "which branch of physics is hardest", "the tests passed", ""):
        assert dev.match(said, cfg) is None, said


if __name__ == "__main__":
    # git exports these inside hooks; they would redirect every repo used here
    for var in [v for v in os.environ if v.startswith("GIT_")]:
        del os.environ[var]
    with tempfile.TemporaryDirectory() as d:
        root = Path(d).resolve() / "projects"
        for name in ("over", "fav"):
            (root / name).mkdir(parents=True)
        (root / "fav" / "pytest.ini").write_text("")
        dev.LOG_PATH = Path(d) / "logs" / "last-test.log"
        cfg = NS(places=NS(roots=[str(root)], aliases=NS(favourite=str(root / "fav"))),
                 cloud=NS(api_key_env="FLAMES_CLOUD_KEY", base_url_env="FLAMES_CLOUD_BASE_URL"),
                 dev=NS(test_timeout_s=2, tests=NS(over="prog 'two words'",
                                                   fake=f"{sys.executable} t.py")))
        test_git(root, cfg)
        test_detection(root, cfg)
        test_runs(root, cfg)
        test_counts()
        test_negatives(cfg)
    print("test_dev: ok")
