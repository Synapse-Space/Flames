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

    for t in test_*.py; do .venv/bin/python "$t" || echo "FAILED: $t"; done

`test_pipeline.py` uses the real microphone, speakers, ollama and GitHub. The other files fake
all hardware and desktop calls, so they are safe to run while you work.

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
| Say "hey jarvis" | idle → listen (ignored while the screen is locked) |
| Say any command below | see [Voice commands](#voice-commands) |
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

## Voice commands

Matched by fixed patterns before the LLM sees the transcript; the LLM never triggers an action.

| Area | Examples |
|---|---|
| Apps | "open Firefox", "close Chrome", "switch to code" (any installed app) |
| Windows | "minimize Chrome", "maximize this", "restore the terminal", "make this full screen" |
| Layout | "tile Chrome left", "move this to workspace 2", "next workspace", "show desktop" |
| Folders | "open news wave in Antigravity", "open downloads in terminal", "open flames in code" |
| Sound and screen | "volume up", "set volume to 40 percent", "mute", "brightness down", "take a screenshot" |
| Switches | "turn on do not disturb", "turn off Wi-Fi", "Bluetooth status", "lock the screen" |
| Media | "pause", "next song", "what's playing" |
| Timers | "set a timer for 5 minutes", "remind me to call the bank at 5 pm", "list my reminders" |
| Dev | "git status of news wave", "run tests in flames" |
| Work modes | "start work" (steps are in `[work_modes]`) |
| Web | "search for python queues" |
| Dictation | "type hello world"; "start dictation" … "stop dictation" |

- **Folders** come only from `[places]` in `daemon/config.toml`: children of its roots, plus its
  aliases. A spoken name is never used as a path. Unclear names get "Did you mean X or Y?".
- **Confirmation:** closing windows (unless a single window shows it has nothing unsaved), running
  tests, and turning off Wi-Fi or Bluetooth all ask first. The mic reopens for the answer. The
  whole reply must be a yes; anything else cancels, and the question expires after 45 seconds.
- **Windows** are matched by application class, never by title.
- **Dictation** types printable text only. It never presses Enter or Tab.
- **Reminders** live in `~/.config/flames/reminders.json` and survive a restart. Only the running
  daemon announces them; `--text` mode does not.
- **Test output** is saved to `~/.local/share/flames/last-test.log`.
- **Wake word:** anyone within earshot can use it while the screen is unlocked. Set `[wake_word]
  enabled = false` to use only the hotkey.

Needs `wmctrl`, `xdotool`, `x11-utils` (xprop), `wpctl`, `imagemagick` (screenshots) and
`libnotify-bin`. Windows on a secondary monitor can't change workspace, because GNOME by default
only switches the primary one.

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

## Not included

LLM tool-calling, Wayland, shutdown/restart/sleep, repeating reminders, and muting the microphone.
See `docs/superpowers/specs/` for the original design docs; `daemon/desktop.py` and
`daemon/system.py` replace the `actions.py` described there.
