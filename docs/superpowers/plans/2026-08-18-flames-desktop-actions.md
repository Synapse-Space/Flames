# Flames Desktop Actions Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let three fixed voice/text commands — "open `<name>`", "close `<name>`", "lock the screen" — trigger real desktop actions in Flames, with no LLM in the decision path.

**Architecture:** A new `daemon/actions.py` owns parsing, resolution, the unsaved-work confirmation policy, and execution — mirroring how `llm.py` owns routing. `daemon/main.py`'s `respond()` gains two checks ahead of the existing `private_command()` check: a pending-confirmation check first, then an action-match check. Everything else in the pipeline (state machine, TTS, WS events) is reused unchanged.

**Tech Stack:** Python 3.11+ stdlib (`re`, `dataclasses`, `subprocess`, `shlex`, `asyncio`), `wmctrl` (external binary, not yet installed on this machine), `loginctl` (already present).

**Spec:** `docs/superpowers/specs/2026-08-18-flames-desktop-actions-design.md`

## Global Constraints

- **No LLM in the decision path.** Action detection is regex matching, run before any LLM call — same pattern as `llm.private_command()`. The LLM never sees action requests.
- **No arbitrary command execution from spoken text.** The only strings that ever reach `shlex.split`/subprocess are values already sitting in `config.toml`'s `[apps]` table — never a substring of the transcript itself.
- **In scope:** open app, close app, lock screen. **Out of scope:** shutdown/restart/sleep, opening arbitrary files/URLs, LLM tool-calling — do not implement any of these.
- **Close uses `WM_DELETE_WINDOW` via `wmctrl -i -c`, never `pkill`/`SIGKILL`** — the app must get its own chance to prompt/save.
- **Confirmation is single-turn.** A pending action that isn't confirmed by the very next transcript is cancelled, not left pending indefinitely.
- **`RELIABLY_MARKS_TITLE` = `{"gedit", "gimp", "libreoffice", "code"}`** lives in `actions.py`, not `config.toml` — it's a property of app behavior, not a per-install setting.
- **Every failure speaks a reason and returns to idle** — never a stack trace, never a hang, never a daemon crash.
- **Tests are plain asserts** appended to the existing `test_pipeline.py`, run as `python test_pipeline.py`. No new framework, no fixtures directory.
- **`wmctrl` is not currently installed on this machine.** A prerequisite step below installs it. The code must still degrade gracefully (speak "wmctrl isn't installed") if it's ever missing at runtime — this is not optional error handling, it's in the spec's error table.

---

## Prerequisite: install `wmctrl`

This needs `sudo` and cannot be done by an agent without a human at the terminal.

- [ ] **Run this yourself before Task 3:**

```bash
sudo apt-get install -y wmctrl
wmctrl -l   # should print your open windows with no error
```

Tasks 1-2 don't need it (pure functions only). Task 3 onward do.

---

## File Structure

| File | Responsibility |
|---|---|
| `daemon/actions.py` | New. `Action` dataclass, parsing, unsaved-work policy, wmctrl/loginctl wrappers, resolve/execute/handle orchestration. |
| `daemon/main.py` | Modified. `respond()` gains pending-confirmation and action-match checks; new `_PENDING_ACTION` state; small `_speak_and_finish()` helper extracted to deduplicate the three now-identical "emit, maybe speak, go idle" tails. |
| `daemon/config.toml` | Modified. New `[apps]` table. |
| `test_pipeline.py` | Modified. New tests per task below. |
| `README.md` | Modified (Task 6). New commands documented. |

---

## Task 1: Action parsing

**Files:**
- Create: `daemon/actions.py`
- Test: `test_pipeline.py`

**Interfaces:**
- Consumes: nothing
- Produces: `actions.Action` (dataclass: `kind: str`, `target: str | None = None`, `window_ids: list | None = None`), `actions.ActionError(RuntimeError)`, `actions.parse_action(text: str) -> Action | None`

- [ ] **Step 1: Write the failing test**

Append to `test_pipeline.py` (before `def run():`):

```python
def test_parse_action_open():
    import actions
    a = actions.parse_action("open firefox")
    assert a == actions.Action(kind="open", target="firefox")


def test_parse_action_close():
    import actions
    a = actions.parse_action("close spotify")
    assert a == actions.Action(kind="close", target="spotify")


def test_parse_action_lock():
    import actions
    assert actions.parse_action("lock the screen") == actions.Action(kind="lock")
    assert actions.parse_action("lock screen") == actions.Action(kind="lock")
    assert actions.parse_action("lock") == actions.Action(kind="lock")


def test_parse_action_is_case_insensitive():
    import actions
    assert actions.parse_action("OPEN Firefox") == actions.Action(kind="open", target="Firefox")


def test_parse_action_rejects_sentences_that_merely_contain_the_words():
    """Anchoring test: these must NOT be parsed as commands."""
    import actions
    assert actions.parse_action("tell me about open source software") is None
    assert actions.parse_action("what's the plan for closing this deal") is None
    assert actions.parse_action("i locked my keys in the car") is None


def test_parse_action_returns_none_for_ordinary_chat():
    import actions
    assert actions.parse_action("what is a mutex") is None
    assert actions.parse_action("") is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `ModuleNotFoundError: No module named 'actions'`

- [ ] **Step 3: Write minimal implementation**

Create `daemon/actions.py`:

```python
"""Desktop actions: open app, close app, lock screen.

No LLM in this file's decision path. Parsing is regex matching, resolution
only ever touches names already present in config.toml's [apps] table or
window titles wmctrl reports — never a raw substring of spoken text.
"""
import re
from dataclasses import dataclass


class ActionError(RuntimeError):
    pass


@dataclass
class Action:
    kind: str                    # "open" | "close" | "lock"
    target: str | None = None    # app name for open/close; None for lock
    window_ids: list | None = None  # resolved wmctrl window ids, close only


_OPEN_RE = re.compile(r"^\s*open\s+(.+?)\s*$", re.I)
_CLOSE_RE = re.compile(r"^\s*close\s+(.+?)\s*$", re.I)
_LOCK_RE = re.compile(r"^\s*lock(\s+(the\s+)?screen)?\s*$", re.I)


def parse_action(text):
    """Whole-transcript anchored matching, not keyword search — a sentence
    that merely mentions "open" or "close" must not parse as a command."""
    if _LOCK_RE.match(text):
        return Action(kind="lock")
    m = _OPEN_RE.match(text)
    if m:
        return Action(kind="open", target=m.group(1))
    m = _CLOSE_RE.match(text)
    if m:
        return Action(kind="close", target=m.group(1))
    return None
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python test_pipeline.py`
Expected: `56/56 passed` (50 existing + 6 new)

- [ ] **Step 5: Commit**

```bash
git add daemon/actions.py test_pipeline.py
git commit -m "feat: action parsing (open/close/lock), anchored against false positives"
```

---

## Task 2: Unsaved-work policy

**Files:**
- Modify: `daemon/actions.py`
- Test: `test_pipeline.py`

**Interfaces:**
- Consumes: nothing new
- Produces: `actions.RELIABLY_MARKS_TITLE: set[str]`, `actions.looks_unsaved(title: str) -> bool`, `actions.should_confirm_close(target: str, titles: list[str]) -> bool`

- [ ] **Step 1: Write the failing test**

Append to `test_pipeline.py`:

```python
def test_looks_unsaved_detects_common_markers():
    import actions
    assert actions.looks_unsaved("*Untitled Document 1")
    assert actions.looks_unsaved("script.py — VS Code •")
    assert actions.looks_unsaved("report.odt (Modified) - LibreOffice")
    assert actions.looks_unsaved("unsaved-notes.txt")


def test_looks_unsaved_is_false_for_plain_titles():
    import actions
    assert not actions.looks_unsaved("Mozilla Firefox")
    assert not actions.looks_unsaved("bash — 80x24")


def test_should_confirm_close_when_marker_present_regardless_of_app():
    import actions
    assert actions.should_confirm_close("gedit", ["*notes.txt - gedit"]) is True


def test_should_confirm_close_skips_for_known_reliable_app_with_no_marker():
    import actions
    assert actions.should_confirm_close("gedit", ["notes.txt - gedit"]) is False


def test_should_confirm_close_defaults_to_confirm_for_unknown_app():
    import actions
    assert actions.should_confirm_close("firefox", ["Mozilla Firefox"]) is True


def test_should_confirm_close_checks_every_matched_window():
    """One window with a marker is enough to confirm, even if others look clean."""
    import actions
    assert actions.should_confirm_close(
        "code", ["main.py - Code", "*unsaved.py - Code"]) is True
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `AttributeError: module 'actions' has no attribute 'looks_unsaved'`

- [ ] **Step 3: Write minimal implementation**

Append to `daemon/actions.py`:

```python
RELIABLY_MARKS_TITLE = {"gedit", "gimp", "libreoffice", "code"}

_UNSAVED_MARKERS = ("*", "•", "(modified)", "unsaved")


def looks_unsaved(title):
    lowered = title.lower()
    return any(marker in lowered for marker in _UNSAVED_MARKERS)


def should_confirm_close(target, titles):
    """Three-way policy:
    1. any matched window's title looks unsaved -> confirm
    2. no marker, and target is known to mark titles reliably -> skip confirm
    3. no marker, target unknown -> confirm (the heuristic is blind here,
       so silence is not evidence of safety)
    """
    if any(looks_unsaved(t) for t in titles):
        return True
    if target.lower() in RELIABLY_MARKS_TITLE:
        return False
    return True
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python test_pipeline.py`
Expected: `62/62 passed`

- [ ] **Step 5: Commit**

```bash
git add daemon/actions.py test_pipeline.py
git commit -m "feat: three-way unsaved-work policy for close confirmation"
```

---

## Task 3: Target resolution (wmctrl parsing, open lookup)

**Files:**
- Modify: `daemon/actions.py`, `daemon/config.toml`
- Test: `test_pipeline.py`

**Interfaces:**
- Consumes: `actions.ActionError`
- Produces: `actions.parse_wmctrl_output(raw: str) -> list[tuple[str, str]]`, `actions.match_windows(target: str, windows: list[tuple[str, str]]) -> list[tuple[str, str]]`, `actions.run_wmctrl_list() -> list[tuple[str, str]]`, `actions.resolve_open(cfg, target: str) -> str`, `actions.resolve_close(target: str) -> list[tuple[str, str]]`, `actions.is_affirmative(text: str) -> bool`

`parse_wmctrl_output`/`match_windows` are pure functions split out specifically so `resolve_close` is testable without a real window manager — same reasoning as `sse_delta` in `llm.py`.

- [ ] **Step 1: Add the `[apps]` table**

Append to `daemon/config.toml`:

```toml
[apps]
firefox = "firefox"
terminal = "gnome-terminal"
text-editor = "gnome-text-editor"
calculator = "gnome-calculator"
```

- [ ] **Step 2: Write the failing test**

Append to `test_pipeline.py`:

```python
def test_parse_wmctrl_output():
    import actions
    raw = (
        "0x02a00007  0 myhost Mozilla Firefox\n"
        "0x04c00003 -1 myhost bash — 80x24\n"
        "0x05000001  0 myhost *notes.txt - gedit\n"
    )
    windows = actions.parse_wmctrl_output(raw)
    assert windows == [
        ("0x02a00007", "Mozilla Firefox"),
        ("0x04c00003", "bash — 80x24"),
        ("0x05000001", "*notes.txt - gedit"),
    ]


def test_parse_wmctrl_output_skips_malformed_lines():
    import actions
    assert actions.parse_wmctrl_output("\n\ngarbage\n") == []


def test_match_windows_is_case_insensitive_substring():
    import actions
    windows = [("0x1", "Mozilla Firefox"), ("0x2", "bash — 80x24")]
    assert actions.match_windows("firefox", windows) == [("0x1", "Mozilla Firefox")]
    assert actions.match_windows("FIREFOX", windows) == [("0x1", "Mozilla Firefox")]
    assert actions.match_windows("nonexistent", windows) == []


def test_resolve_open_known_app():
    import actions, config
    cfg = config.load_config()
    assert actions.resolve_open(cfg, "firefox") == "firefox"
    assert actions.resolve_open(cfg, "Firefox") == "firefox"


def test_resolve_open_unknown_app_raises():
    import actions, config
    cfg = config.load_config()
    try:
        actions.resolve_open(cfg, "some-app-that-does-not-exist")
    except actions.ActionError as e:
        assert "some-app-that-does-not-exist" in str(e)
        return
    assert False, "expected ActionError"


def test_resolve_close_uses_run_wmctrl_list():
    """run_wmctrl_list is monkeypatched, matching the codebase's existing
    pattern for faking module-level dependencies (see audio.record fakes)."""
    import actions
    saved = actions.run_wmctrl_list
    actions.run_wmctrl_list = lambda: [
        ("0x1", "Mozilla Firefox"), ("0x2", "bash — 80x24")]
    try:
        assert actions.resolve_close("firefox") == [("0x1", "Mozilla Firefox")]
    finally:
        actions.run_wmctrl_list = saved


def test_resolve_close_raises_when_not_found():
    import actions
    saved = actions.run_wmctrl_list
    actions.run_wmctrl_list = lambda: [("0x1", "Mozilla Firefox")]
    try:
        try:
            actions.resolve_close("spotify")
        except actions.ActionError as e:
            assert "spotify" in str(e)
            return
        assert False, "expected ActionError"
    finally:
        actions.run_wmctrl_list = saved


def test_resolve_close_returns_all_matches():
    """Multiple windows for the same app all come back — close-all, not
    guess-one."""
    import actions
    saved = actions.run_wmctrl_list
    actions.run_wmctrl_list = lambda: [
        ("0x1", "GitHub - Mozilla Firefox"), ("0x2", "Inbox - Mozilla Firefox")]
    try:
        assert len(actions.resolve_close("firefox")) == 2
    finally:
        actions.run_wmctrl_list = saved


def test_is_affirmative():
    import actions
    for phrase in ["yes", "Yeah", "yep.", "sure", "do it", "confirm", "go ahead"]:
        assert actions.is_affirmative(phrase), phrase
    for phrase in ["no", "wait", "yes but actually no", "what time is it"]:
        assert not actions.is_affirmative(phrase), phrase
```

- [ ] **Step 3: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `AttributeError: module 'actions' has no attribute 'parse_wmctrl_output'`

- [ ] **Step 4: Write minimal implementation**

Append to `daemon/actions.py`:

```python
import subprocess


def parse_wmctrl_output(raw):
    windows = []
    for line in raw.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 4:
            continue
        window_id, _desktop, _host, title = parts
        windows.append((window_id, title))
    return windows


def match_windows(target, windows):
    t = target.lower()
    return [(wid, title) for wid, title in windows if t in title.lower()]


def run_wmctrl_list():
    try:
        result = subprocess.run(["wmctrl", "-l"], capture_output=True,
                                text=True, check=True)
    except FileNotFoundError:
        raise ActionError("I can't do that — wmctrl isn't installed")
    except subprocess.CalledProcessError:
        raise ActionError("couldn't list windows")
    return parse_wmctrl_output(result.stdout)


def resolve_open(cfg, target):
    apps = vars(cfg.apps)
    command = apps.get(target.lower())
    if command is None:
        raise ActionError(f"I don't have {target} configured")
    return command


def resolve_close(target):
    windows = match_windows(target, run_wmctrl_list())
    if not windows:
        raise ActionError(f"{target} isn't open")
    return windows


_YES_RE = re.compile(
    r"^\s*(yes|yeah|yep|sure|do it|confirm|go ahead)\s*[.!]?\s*$", re.I)


def is_affirmative(text):
    return bool(_YES_RE.match(text))
```

- [ ] **Step 5: Run test to verify it passes**

Run: `python test_pipeline.py`
Expected: `71/71 passed`

- [ ] **Step 6: Commit**

```bash
git add daemon/actions.py daemon/config.toml test_pipeline.py
git commit -m "feat: wmctrl-based window resolution and open-app lookup

parse_wmctrl_output/match_windows are pure functions specifically so
resolve_close is testable without a real window manager."
```

---

## Task 4: Execution wrappers and orchestration

**Files:**
- Modify: `daemon/actions.py`
- Test: `test_pipeline.py`

**Interfaces:**
- Consumes: everything from Tasks 1-3
- Produces: `actions.run_open(command: str) -> Awaitable[None]`, `actions.run_wmctrl_close(window_id: str) -> None`, `actions.run_lock() -> None`, `async actions.execute(action: Action, cfg) -> str`, `async actions.handle(action: Action, cfg) -> tuple[str, Action | None]`

- [ ] **Step 1: Write the failing test**

Append to `test_pipeline.py`:

```python
def test_execute_open_launches_the_configured_command():
    """Integration: actually launches a real process (gnome-calculator, per
    Task 3's config.toml), then confirms it started and is reachable via
    wmctrl. Skipped gracefully if wmctrl still isn't installed."""
    import asyncio, subprocess, time, actions, config
    cfg = config.load_config()
    try:
        subprocess.run(["wmctrl", "-l"], capture_output=True, check=True)
    except (FileNotFoundError, subprocess.CalledProcessError):
        print("  (skipping: wmctrl not installed)")
        return
    asyncio.run(actions.execute(actions.Action(kind="open", target="calculator"), cfg))
    time.sleep(1.5)
    windows = actions.run_wmctrl_list()
    assert any("calc" in t.lower() for _, t in windows), \
        f"calculator window not found among: {windows}"
    # cleanup
    for wid, title in windows:
        if "calc" in title.lower():
            actions.run_wmctrl_close(wid)


def test_execute_lock_calls_loginctl():
    """Does not actually lock the session (that's Task 6's manual pass) —
    just proves the wrapper shells out correctly by faking subprocess.run."""
    import asyncio, actions
    calls = []
    saved = actions.subprocess.run

    def fake_run(cmd, **kw):
        calls.append(cmd)
        class R:
            returncode = 0
        return R()

    actions.subprocess.run = fake_run
    try:
        asyncio.run(actions.execute(actions.Action(kind="lock"), None))
    finally:
        actions.subprocess.run = saved
    assert calls == [["loginctl", "lock-session"]]


def test_handle_open_executes_immediately_no_confirmation():
    import asyncio, actions, config
    cfg = config.load_config()
    saved = actions.run_open

    async def fake_run_open(command):
        pass

    actions.run_open = fake_run_open
    try:
        message, pending = asyncio.run(
            actions.handle(actions.Action(kind="open", target="firefox"), cfg))
    finally:
        actions.run_open = saved
    assert pending is None
    assert "firefox" in message.lower()


def test_handle_close_defers_when_confirmation_needed():
    import asyncio, actions, config
    cfg = config.load_config()
    saved = actions.run_wmctrl_list
    actions.run_wmctrl_list = lambda: [("0x1", "Mozilla Firefox")]
    try:
        message, pending = asyncio.run(
            actions.handle(actions.Action(kind="close", target="firefox"), cfg))
    finally:
        actions.run_wmctrl_list = saved
    assert pending is not None
    assert pending.kind == "close"
    assert pending.window_ids == ["0x1"]
    assert "firefox" in message.lower()


def test_handle_close_executes_directly_for_reliable_app_with_no_marker():
    import asyncio, actions, config
    cfg = config.load_config()
    saved_list, saved_close = actions.run_wmctrl_list, actions.run_wmctrl_close
    closed = []
    actions.run_wmctrl_list = lambda: [("0x1", "notes.txt - gedit")]
    actions.run_wmctrl_close = lambda wid: closed.append(wid)
    try:
        message, pending = asyncio.run(
            actions.handle(actions.Action(kind="close", target="gedit"), cfg))
    finally:
        actions.run_wmctrl_list = saved_list
        actions.run_wmctrl_close = saved_close
    assert pending is None
    assert closed == ["0x1"]


def test_handle_lock_executes_immediately():
    import asyncio, actions
    saved = actions.run_lock
    called = []
    actions.run_lock = lambda: called.append(True)
    try:
        message, pending = asyncio.run(actions.handle(actions.Action(kind="lock"), None))
    finally:
        actions.run_lock = saved
    assert pending is None
    assert called == [True]
    assert "lock" in message.lower()


def test_handle_propagates_action_error_for_unknown_open_target():
    import asyncio, actions, config
    cfg = config.load_config()
    try:
        asyncio.run(actions.handle(
            actions.Action(kind="open", target="not-configured-app"), cfg))
    except actions.ActionError:
        return
    assert False, "expected ActionError to propagate"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `AttributeError: module 'actions' has no attribute 'run_open'`

- [ ] **Step 3: Write minimal implementation**

Append to `daemon/actions.py`:

```python
import asyncio
import shlex


async def run_open(command):
    try:
        await asyncio.create_subprocess_exec(*shlex.split(command))
    except FileNotFoundError:
        raise ActionError(f"couldn't start {command}")


def run_wmctrl_close(window_id):
    try:
        subprocess.run(["wmctrl", "-i", "-c", window_id], check=True)
    except FileNotFoundError:
        raise ActionError("I can't do that — wmctrl isn't installed")
    except subprocess.CalledProcessError:
        raise ActionError("couldn't close that window")


def run_lock():
    try:
        subprocess.run(["loginctl", "lock-session"], check=True)
    except FileNotFoundError:
        raise ActionError("I can't do that — loginctl isn't installed")
    except subprocess.CalledProcessError:
        raise ActionError("couldn't lock the screen")


async def execute(action, cfg):
    """Perform an already-resolved (and, for close, already-approved) action."""
    if action.kind == "open":
        command = resolve_open(cfg, action.target)
        await run_open(command)
        return f"Opening {action.target}."
    if action.kind == "close":
        window_ids = action.window_ids
        if window_ids is None:
            window_ids = [wid for wid, _ in resolve_close(action.target)]
        for wid in window_ids:
            run_wmctrl_close(wid)
        return f"Closed {action.target}."
    if action.kind == "lock":
        run_lock()
        return "Locking the screen."
    raise ActionError(f"unknown action {action.kind}")


async def handle(action, cfg):
    """Resolve and either execute immediately or request confirmation.

    Returns (message_to_speak, pending_action). pending_action is not None
    only when confirmation is needed — the caller stores it and re-enters
    via execute() once the user confirms.
    """
    if action.kind == "close":
        windows = resolve_close(action.target)
        titles = [t for _, t in windows]
        window_ids = [wid for wid, _ in windows]
        if should_confirm_close(action.target, titles):
            pending = Action(kind="close", target=action.target, window_ids=window_ids)
            return f"{action.target} may have unsaved changes — close it anyway?", pending
        resolved = Action(kind="close", target=action.target, window_ids=window_ids)
        message = await execute(resolved, cfg)
        return message, None
    message = await execute(action, cfg)
    return message, None
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python test_pipeline.py`
Expected: `78/78 passed`. If `wmctrl` still isn't installed, `test_execute_open_launches_the_configured_command` prints "(skipping: wmctrl not installed)" and returns early — it still counts as passed, since it returns rather than asserting.

- [ ] **Step 5: Commit**

```bash
git add daemon/actions.py test_pipeline.py
git commit -m "feat: action execution wrappers and confirm-or-execute orchestration

handle() is the single entry point main.py will call: it resolves,
applies the unsaved-work policy, and either executes immediately or
returns a pending Action for the caller to store."
```

---

## Task 5: Wire into `main.py`

**Files:**
- Modify: `daemon/main.py`
- Test: `test_pipeline.py`

**Interfaces:**
- Consumes: `actions.parse_action`, `actions.is_affirmative`, `actions.handle`, `actions.execute`, `actions.ActionError`
- Produces: `main._PENDING_ACTION` (module state), `main._speak_and_finish(reply: str, speak_aloud: bool) -> Awaitable[str]`

This also deduplicates `respond()`'s three now-identical "emit the reply, maybe speak it, go
idle" tails into one helper — a direct DRY cleanup enabled by touching this function anyway,
not a scope-creeping refactor of unrelated code.

- [ ] **Step 1: Write the failing test**

Append to `test_pipeline.py`:

```python
def test_respond_executes_lock_action_directly():
    import asyncio, main, actions
    main.emit = lambda type_, **kw: _noop()
    called = []
    saved = actions.run_lock
    actions.run_lock = lambda: called.append(True)
    try:
        reply = asyncio.run(main.respond("lock the screen", speak_aloud=False))
    finally:
        actions.run_lock = saved
    assert called == [True]
    assert "lock" in reply.lower()
    assert main._PENDING_ACTION is None


def test_respond_defers_close_then_confirms_on_yes():
    import asyncio, main, actions
    main.emit = lambda type_, **kw: _noop()
    saved_list, saved_close = actions.run_wmctrl_list, actions.run_wmctrl_close
    closed = []
    actions.run_wmctrl_list = lambda: [("0x1", "Mozilla Firefox")]
    actions.run_wmctrl_close = lambda wid: closed.append(wid)
    try:
        first = asyncio.run(main.respond("close firefox", speak_aloud=False))
        assert main._PENDING_ACTION is not None
        assert "firefox" in first.lower()

        second = asyncio.run(main.respond("yes", speak_aloud=False))
        assert closed == ["0x1"]
        assert main._PENDING_ACTION is None
        assert "closed" in second.lower() or "firefox" in second.lower()
    finally:
        actions.run_wmctrl_list = saved_list
        actions.run_wmctrl_close = saved_close


def test_respond_cancels_pending_action_on_non_affirmative():
    import asyncio, main, actions
    main.emit = lambda type_, **kw: _noop()
    saved_list, saved_close = actions.run_wmctrl_list, actions.run_wmctrl_close
    closed = []
    actions.run_wmctrl_list = lambda: [("0x1", "Mozilla Firefox")]
    actions.run_wmctrl_close = lambda wid: closed.append(wid)
    try:
        asyncio.run(main.respond("close firefox", speak_aloud=False))
        assert main._PENDING_ACTION is not None

        reply = asyncio.run(main.respond("what time is it", speak_aloud=False))
        assert closed == [], "must not close on a non-affirmative reply"
        assert main._PENDING_ACTION is None
        assert "cancel" in reply.lower()
    finally:
        actions.run_wmctrl_list = saved_list
        actions.run_wmctrl_close = saved_close


def test_respond_speaks_action_error_without_crashing():
    import asyncio, main
    main.emit = lambda type_, **kw: _noop()
    reply = asyncio.run(main.respond("open not-a-configured-app", speak_aloud=False))
    assert "don't have" in reply.lower() or "not-a-configured-app" in reply.lower()
    assert main.STATE == "idle"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `AttributeError: module 'main' has no attribute '_PENDING_ACTION'`

- [ ] **Step 3: Write minimal implementation**

In `daemon/main.py`, add the import next to the others:

```python
import actions
```

Replace the `respond` function entirely:

```python
_PENDING_ACTION = None


async def _speak_and_finish(reply, speak_aloud):
    await emit("reply", delta=reply)
    if speak_aloud:
        await set_state("speaking")
        await tts.speak(reply, CFG, lambda v: emit("level", rms=v))
    await set_state("idle")
    return reply


async def respond(text, speak_aloud=True):
    """Full text->text (and optionally ->speech) path. Returns the reply."""
    global _PENDING_ACTION
    tts.stop_speaking()

    if _PENDING_ACTION is not None:
        pending, _PENDING_ACTION = _PENDING_ACTION, None
        if actions.is_affirmative(text):
            try:
                reply = await actions.execute(pending, CFG)
            except actions.ActionError as exc:
                reply = str(exc)
        else:
            reply = "Okay, cancelled."
        return await _speak_and_finish(reply, speak_aloud)

    cmd = llm.private_command(text)
    if cmd is not None:
        ROUTER.set_private(cmd)
        reply = ("Private mode on. Staying local."
                 if cmd else "Private mode off. Using the cloud again.")
        return await _speak_and_finish(reply, speak_aloud)

    action = actions.parse_action(text)
    if action is not None:
        try:
            reply, pending = await actions.handle(action, CFG)
        except actions.ActionError as exc:
            reply, pending = str(exc), None
        if pending is not None:
            _PENDING_ACTION = pending
        return await _speak_and_finish(reply, speak_aloud)

    await set_state("thinking")
    messages = [{"role": "system", "content": CFG.system.prompt},
                {"role": "user", "content": text}]
    try:
        deltas = _stream_with_fallback(messages)
        if speak_aloud:
            reply = await speak_reply(deltas)
        else:
            reply = "".join([d async for d in deltas])
    except Exception:
        await set_state("error")
        return ""
    await set_state("idle")
    return reply
```

- [ ] **Step 4: Run test to verify it passes**

Run: `env FLAMES_CLOUD_KEY=placeholder python test_pipeline.py`
Expected: `82/82 passed`

- [ ] **Step 5: Verify manually with `--text`**

```bash
source .venv/bin/activate
python daemon/main.py --text --silent
```

Type each of these and confirm the printed reply matches:

```
open not-a-real-app        -> "I don't have not-a-real-app configured"
lock the screen            -> "Locking the screen." (and your session actually locks —
                               unlock it to keep testing)
```

- [ ] **Step 6: Commit**

```bash
git add daemon/main.py test_pipeline.py
git commit -m "feat: wire desktop actions into respond()

Pending-confirmation check runs before private_command, which runs
before action matching, which runs before the LLM chat path —
matching the spec's flow diagram exactly. Extracted _speak_and_finish
to deduplicate three identical branch tails in respond()."
```

---

## Task 6: Live verification and docs

**Files:**
- Modify: `README.md`

**Interfaces:**
- Consumes: nothing new
- Produces: nothing new (verification + documentation only)

- [ ] **Step 1: Verify `wmctrl` is installed**

```bash
wmctrl -l
```

If this errors, stop and run the Prerequisite step at the top of this plan first.

- [ ] **Step 2: Live-verify open + close with a real scratch window**

```bash
source .venv/bin/activate
python3 -c "
import asyncio, sys, time; sys.path.insert(0,'daemon')
import actions, config
cfg = config.load_config()
asyncio.run(actions.execute(actions.Action(kind='open', target='calculator'), cfg))
time.sleep(2)
windows = actions.run_wmctrl_list()
print('windows now open:', [t for _, t in windows])
calc = [w for w in windows if 'calc' in w[1].lower()]
assert calc, 'calculator window not found'
print('closing:', calc)
for wid, _ in calc:
    actions.run_wmctrl_close(wid)
time.sleep(1)
print('windows after close:', [t for _, t in actions.run_wmctrl_list()])
"
```

Expected: the calculator app visibly opens on your screen, then visibly closes, and the final
printed list no longer contains it.

- [ ] **Step 3: Live-verify lock/unlock**

```bash
source .venv/bin/activate
python3 -c "
import sys; sys.path.insert(0,'daemon')
import actions
actions.run_lock()
"
```

Expected: your session actually locks. Unlock it with your password to continue.

- [ ] **Step 4: Live-verify the full confirmation flow through the daemon**

```bash
python daemon/main.py --text
```

```
open calculator
close calculator          -> if gnome-calculator marks its title when there's unsaved
                              state it may ask; a fresh calculator has nothing to lose, so
                              this most likely closes directly (calculator isn't in
                              RELIABLY_MARKS_TITLE, so confirm-by-default applies unless
                              its title carries no marker in which case rule 3 still says
                              confirm) -> expect a confirmation question
yes                        -> closes it
```

Also try triggering the same close and typing something unrelated instead of "yes", and
confirm it says cancelled and the window is still open (`wmctrl -l` should still list it).

- [ ] **Step 5: Update README**

Read the current `## Controls` table in `README.md` and add a row plus a new subsection right
after it:

```markdown
| Say "open `<app>`" / "close `<app>`" | Launches or closes a configured app (see `[apps]` in `daemon/config.toml`) |
| Say "lock the screen" | Locks your session |
```

```markdown
## Desktop actions

Three fixed commands, matched before the LLM ever sees the transcript — see
`docs/superpowers/specs/2026-08-18-flames-desktop-actions-design.md` for the full design.

- **"open `<name>`"** — `<name>` must be a key in `daemon/config.toml`'s `[apps]` table.
  Unlisted names are rejected, never guessed.
- **"close `<name>`"** — sends `WM_DELETE_WINDOW` (like clicking the window's X), so the
  app gets its own chance to prompt for unsaved changes. Flames asks its own "close it
  anyway?" confirmation unless the app is known to mark its title when modified (currently
  gedit, gimp, libreoffice, code) *and* its title carries no such marker right now.
- **"lock the screen"** — `loginctl lock-session`.
- Confirmation is single-turn: anything other than a clear yes ("yes", "yeah", "do it",
  "confirm", "go ahead") cancels the pending action rather than waiting indefinitely.

Requires `wmctrl` (`sudo apt-get install -y wmctrl`) for the close action; open and lock work
without it.
```

- [ ] **Step 6: Commit**

```bash
git add README.md
git commit -m "docs: document desktop actions (open/close app, lock screen)

Verified live: opening and closing a real scratch window (gnome-
calculator), locking and unlocking the real session, and the full
confirm/cancel flow through the running daemon."
```

---

## Self-Review

**Spec coverage:**

| Spec section | Task |
|---|---|
| No LLM in the decision path, matched like `private_command()` | 1, 5 |
| Parsing (open/close/lock patterns, anchoring) | 1 |
| Resolving open target via `[apps]` | 3 |
| Resolving close target via `wmctrl -l` | 3 |
| Unsaved-work heuristic + three-way policy + `RELIABLY_MARKS_TITLE` | 2 |
| Executing: `run_open`, `wmctrl -i -c`, `loginctl lock-session` | 4 |
| Confirmation state (`_PENDING_ACTION`, single-turn, yes/anything-else) | 5 |
| `config.toml` `[apps]` table | 3 |
| Error handling table (all 5 rows) | 3 (`ActionError` on unknown app / not running), 4 (`FileNotFoundError` → "isn't installed", launch failure), 5 (`ActionError` speaks without crashing), state is in-memory so a restart drops it (true by construction — `_PENDING_ACTION` is a plain module global, no persistence added) |
| Testing section (parser, heuristic, close policy, confirmation state, target resolution, live verification) | 1, 2, 3, 4, 5, 6 |
| File changes table | 1, 3, 4, 5, 6 |

No gaps.

**Placeholder scan:** the Task 6 live-verification transcript includes a genuinely uncertain
outcome ("most likely closes directly... unless") because `gnome-calculator`'s title-marking
behavior isn't something to assert blind — the step still tells the executor exactly what
command to run and what both possible real outcomes mean, which is what live verification of
third-party app behavior looks like. No TODO/TBD, no "add error handling" prose, no
unresolved references.

**Type consistency:** `Action(kind, target, window_ids)` fields identical across Tasks 1-5.
`resolve_close`/`run_wmctrl_list`/`match_windows` return the same `list[tuple[str, str]]`
shape (window_id, title) throughout Tasks 3-4. `handle()` returns `(message: str, pending:
Action | None)` consistently in Task 4's implementation and Task 5's consumption in
`respond()`. `execute()` accepts an `Action` and a `cfg` (nullable when the action doesn't
need config, e.g. lock/close) and returns `str` everywhere it's called.
