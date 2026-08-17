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
