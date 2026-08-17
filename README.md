# Flames

A local-first voice assistant for Ubuntu GNOME/X11 with an animated desktop avatar.

## Requirements

- Ubuntu with GNOME on **X11** (`echo $XDG_SESSION_TYPE` must print `x11`)
- Python 3.11+
- `ollama` running with `qwen2.5:1.5b` pulled (offline fallback)
- PipeWire with `paplay` available
- Node 18+ (overlay only)

## Setup

    python -m venv .venv && source .venv/bin/activate
    pip install -r requirements.txt
    python -m piper.download_voices en_US-amy-medium --download-dir voices
    ollama pull qwen2.5:1.5b
    export FLAMES_CLOUD_KEY='<your key>'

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
- **Cloud credential:** the router still works with no cloud key at all — it falls back to
  the local model permanently. `FLAMES_CLOUD_KEY` and `[cloud] model` in `config.toml` are
  only needed once you have real credentials for `maxai.knowmax.in`.
- Running `python test_pipeline.py` writes to your real `~/.config/flames/state.json`
  (position and private-mode persistence are exercised by the test suite). If you've been
  dragging the avatar around, re-check that file after a test run.
- **Electron sandbox:** if `npm start` fails with "SUID sandbox helper binary was found, but
  is not configured correctly", either run `sudo chown root:root
  node_modules/electron/dist/chrome-sandbox && sudo chmod 4755
  node_modules/electron/dist/chrome-sandbox`, or launch with
  `./node_modules/.bin/electron . --no-sandbox` for local development.

## Controls

| Input | Effect |
|---|---|
| `Super+Space` (configurable via `[ui] hotkey`) | idle → listen; listening → cancel; speaking/thinking → barge in and listen |
| Click the orb | same as the hotkey from idle |
| `Esc` (overlay focused) | cancel |
| Drag the orb | move it; position persists to `~/.config/flames/state.json` |
| Say "go private" | pin all inference to the local model |
| Say "go public" | allow the cloud again |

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

## Not in v1

Wake word, conversation memory, tool calling, daily briefings, Wayland. See the design doc at
`docs/superpowers/specs/2026-08-17-flames-voice-overlay-design.md`.
