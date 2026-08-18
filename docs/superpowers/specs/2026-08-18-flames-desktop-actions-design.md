# Flames — Desktop Actions (open app / close app / lock screen)

**Date:** 2026-08-18
**Scope:** Slice E from the original v1 design's deferred list — the first cut of desktop
control. Three actions only: open an application, close an application, lock the screen.
**Out of scope:** shutdown/restart/sleep, opening arbitrary files or URLs, LLM tool-calling,
any action beyond the three above. These are explicitly the "most destructive tier" and are
deferred until this narrower slice has proven itself in daily use.

## Goal

Let a small, fixed set of spoken/typed commands trigger real desktop actions, with no LLM in
the decision path and no arbitrary command execution from spoken text — closing the gap
flagged in the v1 spec's "Deliberate omissions" table ("Tool calling / desktop control —
highest-risk surface, deserves its own spec").

Success criteria:

1. "open `<name>`" launches a configured app; unknown names are rejected, never executed.
2. "close `<name>`" asks the app to quit via its normal window-close path, with a
   confirmation step whenever unsaved work can't be ruled out.
3. "lock the screen" locks the session.
4. None of this ever routes through the LLM — matching is deterministic and auditable.
5. Every failure speaks a reason and returns to idle; nothing hangs, nothing crashes the
   daemon.

## Why no LLM in the loop

The user chose determinism over naturalness here, explicitly: a fixed command set matched
before the LLM, the same pattern `private_command()` already uses in `llm.py`. Giving the LLM
a `close_app`/`lock_screen` tool would make it the gatekeeper for real system side effects —
a prompt-injected transcript, a routing hiccup to a worse model, or an ordinary bad reply all
become "something on your desktop actually closed" instead of "a wrong sentence." A regex
match is auditable by reading it; a model's decision to call a tool is not.

## Architecture

Slots into the existing pipeline as one more matcher before chat, exactly where
`private_command()` already sits in `daemon/main.py`'s `respond()`:

```
transcript
   │
   ▼
pending confirmation? ──yes──► resolve yes/no, execute or cancel, done
   │ no
   ▼
private_command()? ──match──► (existing) toggle private mode, done
   │ no
   ▼
action_command()? ──match──► resolve target → maybe confirm → execute → speak result
   │ no
   ▼
existing LLM chat path (unchanged)
```

`action_command()` lives in a new `daemon/actions.py`, mirroring how `llm.py` owns routing —
one file, one responsibility: parse a transcript into an `Action` or `None`, and know how to
run one. `main.py`'s `respond()` gains the two checks (pending-confirmation, action match)
ahead of the existing private-command check.

## Components

### `daemon/actions.py`

**Parsing** — two patterns, matched case-insensitively against the whole transcript:

```
r"^\s*open\s+(.+?)\s*$"   -> Action(kind="open", target=<name>)
r"^\s*close\s+(.+?)\s*$"  -> Action(kind="close", target=<name>)
r"^\s*lock(\s+(the\s+)?screen)?\s*$" -> Action(kind="lock", target=None)
```

`parse_action(text) -> Action | None`. Deliberately whole-transcript patterns, not keyword
search — "can you tell me about open source software" must not parse as an open command. This
is the same anchoring discipline already used for `private_command()`'s "go private" vs "what
is a private method" distinction.

**Resolving a target:**

- `open`: look up `target.lower()` in `config.toml`'s `[apps]` table (a name → command
  mapping). Not found → `ActionError("I don't have <name> configured")`.
- `close`: run `wmctrl -l` (via a wrapper, see below), match `target` case-insensitively
  against window titles/classes. No match → `ActionError("<name> isn't open")`. Multiple
  matches → close all of them (e.g. several browser windows) rather than guessing which one.

**Unsaved-work heuristic** (`looks_unsaved(window_title) -> bool`): a pure string check for
`*`, `•`, `(modified)`, `unsaved` (case-insensitive) anywhere in the title. This is
deliberately narrow and known to under-detect (most apps — browsers, terminals, most GTK apps
without a marked-title convention — will never match).

The policy that consumes it is three-way, matching the trade-off chosen in brainstorming:

1. **Marker found** → always confirm. The signal is positive; act on it.
2. **No marker, and `target` is in a small `RELIABLY_MARKS_TITLE` set** (apps we know mark
   their title reliably when modified — v1 ships this with `gedit`, `gimp`, `libreoffice`,
   `code`) → close directly. Absence of the marker is trustworthy *only* for apps known to use
   the convention.
3. **No marker, and `target` is not in that set** (browsers, terminals, anything unknown) →
   confirm anyway. The heuristic is blind here, so silence is not evidence of safety.

`RELIABLY_MARKS_TITLE` lives in `actions.py`, not `config.toml` — it's a property of how an
app behaves, not something a user tunes per install.

`# ponytail: RELIABLY_MARKS_TITLE is a short hand-picked list, not researched per-app. Expand
it (or shrink it, if one of these turns out unreliable) as real usage reveals more.`

**Executing:**

- `open`: `asyncio.create_subprocess_exec(*shlex.split(command))`, fire-and-forget (don't
  await exit — a launched app keeps running after the launcher process would exit anyway).
  `shlex.split` on the configured command, never on spoken text — the only string that ever
  reaches a shell-adjacent call is one we wrote into `config.toml` ourselves.
- `close`: `wmctrl -i -c <window_id>` per matched window (this sends `WM_DELETE_WINDOW`,
  letting the app run its own quit/save-prompt path instead of being killed).
- `lock`: `loginctl lock-session`.

All three are thin wrappers (`run_wmctrl_list()`, `run_wmctrl_close(id)`, `run_open(cmd)`,
`run_lock()`) so `parse_action`/policy logic is testable without ever touching a real window
manager or session manager.

### Confirmation state

One new piece of state in `main.py`, next to `STATE`/`ROUTER`: `_PENDING_ACTION: Action |
None`. When `action_command()` decides confirmation is needed, it sets `_PENDING_ACTION` and
`respond()` speaks the question and returns *without* calling the LLM.

The **next** transcript, whatever it is, is checked first:

- Matches a yes-phrase (`yes`, `yeah`, `do it`, `confirm`, `go ahead`) → execute the pending
  action, clear it, speak the result.
- Anything else → clear it and speak "okay, cancelled." Not just no-phrases — a changed
  subject also cancels. This is a single-turn confirmation, not a slot that waits indefinitely
  for a yes/no; treating an unrelated sentence as "still pending" would let a stale
  confirmation fire on a much later, unrelated utterance.

### `config.toml` additions

```toml
[apps]
firefox = "firefox"
spotify = "spotify"
terminal = "gnome-terminal"
code = "code"
```

No secrets, no arbitrary paths — same "no placeholders, explicit list" property the user chose
over auto-discovery. An app not listed here is simply not voice-controllable; Flames says so
rather than guessing a binary name.

## Error handling

| Failure | Behaviour |
|---|---|
| `open` target not in `[apps]` | Speak "I don't have `<name>` configured", no execution |
| `wmctrl`/`loginctl` not installed | Speak "I can't do that — `<tool>` isn't installed", log once |
| `close` target not running | Speak "`<name>` isn't open" |
| Launch command fails to start (bad binary) | Speak "couldn't start `<name>`", don't crash |
| Confirmation pending but daemon restarts | State is in-memory only — a restart simply drops it, no stale confirmation survives a restart |

## Testing

Extends `test_pipeline.py` — no new framework:

1. **Parser**: open/close/lock match correctly; "tell me about open source" and "what's the
   plan for closing this deal" do **not** match (anchoring test, same spirit as the private-
   command false-positive tests already in the suite).
2. **Unsaved-work heuristic**: titles with `*`, `•`, `(modified)`, `unsaved` → True; plain
   titles → False.
3. **Close policy** (`should_confirm_close(target, title)`): marked title → confirm regardless
   of app; unmarked title + app in `RELIABLY_MARKS_TITLE` → skip confirm; unmarked title + app
   not in that set → confirm.
4. **Confirmation state machine**: pending + yes-phrase → executes and clears; pending +
   anything else → cancels and clears; no pending → action matching runs normally.
5. **Target resolution**: known app name resolves to its configured command; unknown name
   raises `ActionError`; multiple `wmctrl` matches for `close` all get closed.
6. **Live verification** (manual, like the TTS/mic passes in v1): actually open and close a
   real scratch app (e.g. `xterm` or a text editor) and actually lock/unlock the session once,
   confirming the real `wmctrl`/`loginctl` calls behave as designed on this machine.

## File changes

| File | Change |
|---|---|
| `daemon/actions.py` | New. Parsing, resolution, execution wrappers. |
| `daemon/main.py` | `respond()` gains pending-confirmation and action-match checks ahead of the existing private-command check. New `_PENDING_ACTION` state. |
| `daemon/config.toml` | New `[apps]` table. |
| `test_pipeline.py` | New tests per the Testing section above. |

## Deliberate omissions (reaffirmed from v1 + new for this slice)

| Omitted | Add when |
|---|---|
| Shutdown/restart/sleep | Never in this slice — separate spec if ever wanted, given the blast radius |
| Open arbitrary files/URLs | A future slice; needs its own safe-path rules distinct from the fixed app allowlist here |
| LLM tool-calling for actions | Only if the fixed command set proves too rigid in daily use — a deliberate trade made in brainstorming, not an oversight |
| Auto-discovery of installed apps | Rejected in brainstorming in favor of an explicit, auditable list |
