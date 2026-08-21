# Flames

A local-first voice assistant for Ubuntu GNOME/X11 with an animated desktop avatar.

## Requirements

- Ubuntu with GNOME on **X11** (`echo $XDG_SESSION_TYPE` must print `x11`)
- Python 3.11+
- `ollama` running with `qwen2.5:1.5b` pulled (offline fallback) and `qwen3:8b` pulled
  (daily briefing generation only — never the interactive voice path)
- PipeWire with `paplay` available
- Node 18+ (overlay only)

## Setup

    python -m venv .venv && source .venv/bin/activate
    pip install -r requirements.txt
    python -m piper.download_voices en_US-amy-medium --download-dir voices
    ollama pull qwen2.5:1.5b
    cp .env.example .env   # fill in FLAMES_CLOUD_KEY and FLAMES_CLOUD_BASE_URL
    source .env

## Run

    python daemon/main.py --text            # type instead of speaking
    python daemon/main.py --text --silent   # no TTS, fastest iteration
    python daemon/main.py                   # voice mode
    cd overlay && npm install && npm start  # avatar

## Tests

    python test_pipeline.py

## Notes

- **Electron transparency on X11** may need `--enable-transparent-visuals`; it is already
  passed in `overlay/main.js`. Window creation is also delayed ~200ms after `ready`, which is
  a known Electron/Linux requirement for transparent windows.
- **Private mode** pins all inference to the local model. Toggle in `config.toml`, or say
  "go private" / "go public".
- **Calibration:** `silence_ms`, `rms_threshold`, and `tts.level_gain` in `daemon/config.toml`
  depend on your microphone and room. Expect to tune them once.
- **Cloud credential:** the router still works with no cloud config at all — it falls back to
  the local model permanently. `FLAMES_CLOUD_KEY` and `FLAMES_CLOUD_BASE_URL` (see
  `.env.example`) are only needed once you have a real cloud endpoint; `config.toml` never
  holds either value directly, only the *names* of the env vars that do.
- Running `python test_pipeline.py` writes to your real `~/.config/flames/state.json`
  (position and private-mode persistence are exercised by the test suite). If you've been
  dragging the avatar around, re-check that file after a test run.
- **Electron sandbox:** if `npm start` fails with "SUID sandbox helper binary was found, but
  is not configured correctly", either run `sudo chown root:root
  node_modules/electron/dist/chrome-sandbox && sudo chmod 4755
  node_modules/electron/dist/chrome-sandbox`, or launch with
  `./node_modules/.bin/electron . --no-sandbox` for local development.

## Desktop launcher

A click-to-toggle icon in GNOME's Activities overview / Dash, instead of two manual terminal
commands each time.

    cp scripts/flames.desktop ~/.local/share/applications/
    update-desktop-database ~/.local/share/applications

Then search "Flames" in Activities, or drag it onto the Dash to pin it. Click once to start
the daemon and overlay together (backgrounded, logged to `~/.local/share/flames/*.log`); click
again to stop both.

If you use a real cloud endpoint, put `export FLAMES_CLOUD_KEY='...'` and
`export FLAMES_CLOUD_BASE_URL='...'` in `~/.config/flames/env` — the launcher sources that
file if it exists, keeping both out of the `.desktop` file entirely.

`scripts/flames.desktop` hardcodes this repo's absolute path — re-copy it if you move the
project.

## Controls

| Input | Effect |
|---|---|
| `Ctrl+Alt+Space` (configurable via `[ui] hotkey`) | idle → listen; listening → cancel; speaking/thinking → barge in and listen |
| Click the orb | same as the hotkey from idle |
| `Esc` (overlay focused) | cancel |
| Drag the orb | move it; position persists to `~/.config/flames/state.json` |
| Say "go private" | pin all inference to the local model |
| Say "go public" | allow the cloud again |
| Say "open `<app>`" / "close `<app>`" | Launches or closes a configured app (see `[apps]` in `daemon/config.toml`) |
| Say "lock the screen" | Locks your session |
| Say "what's my briefing" | Learning topic + trending GitHub repo, generated once per day and cached |
| Say "forget everything" / "start fresh" / "new conversation" | Clears conversation history immediately |

## Avatar

The overlay draws a real-time waveform with [siriwave](https://github.com/kopiro/siriwave)
(MIT licensed) instead of a static image — its amplitude is driven directly by the daemon's
`level` events (mic RMS while listening, playback RMS while speaking), so it actually reacts
to what's happening rather than looping.

| State | Look |
|---|---|
| idle | dim blue, slow autonomous breathing (no live audio to react to) |
| listening | cyan, amplitude follows your mic level |
| thinking | purple, faster autonomous pulse |
| speaking | green, amplitude follows the output audio |
| error | red, flat — shown with a caption (e.g. "daemon offline") |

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

## Daily briefing

"What's my briefing" (or "daily briefing" / "today's briefing" / "give me my briefing")
returns a learning topic and a real trending GitHub repo in one combined answer — see
`docs/superpowers/specs/2026-08-19-flames-daily-briefings-design.md` for the full design.

- Generated once per calendar day via the local `qwen3:8b` model (`[local] background_model`
  in `daemon/config.toml`) and cached in `~/.config/flames/briefing.json`. Every later ask
  that same day returns instantly from cache.
- Bypasses the cloud router entirely — a once-a-day background job has no reason to use the
  interactive-latency-optimized path.
- If GitHub's API is unreachable, the briefing degrades to the learning topic alone rather
  than failing outright.

## Conversation memory

The chat path (not actions or briefings) remembers the last `[system] history_turns`
exchanges (default 6) and includes them in the next prompt, so a follow-up like "what did I
just tell you" actually works.

- In-memory only — resets on daemon restart, no new state file. Say "forget everything" /
  "start fresh" / "new conversation" to clear it early.
- A failed generation is never added to history, so a broken exchange can't poison later
  context.
- Chat-only scope: action/briefing replies are deterministic one-shot commands, not something
  you'd naturally follow up on conversationally, so they never touch history.

## Not in v1

Wake word, LLM tool-calling, Wayland, and any desktop action beyond open/close/lock (shutdown,
restart, sleep, arbitrary files/URLs). See the design docs at
`docs/superpowers/specs/2026-08-17-flames-voice-overlay-design.md`,
`docs/superpowers/specs/2026-08-18-flames-desktop-actions-design.md`, and
`docs/superpowers/specs/2026-08-19-flames-daily-briefings-design.md`.
