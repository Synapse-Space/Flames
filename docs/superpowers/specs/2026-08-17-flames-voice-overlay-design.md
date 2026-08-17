# Flames — Voice Assistant + Animated Overlay (v1)

**Date:** 2026-08-17
**Scope:** Slice A+B of the Flames system — the voice loop and the animated desktop overlay.
**Out of scope (later slices):** daily briefings, long-term memory, desktop tool-calling, wake word.

## Goal

A local-first desktop assistant on Ubuntu GNOME/X11 that you hold a hotkey to talk to, that
answers out loud within a few seconds, and that is represented by a small draggable animated
avatar permanently visible on screen.

Success criteria:

1. Hotkey → speak → hear a spoken reply, with first audio under ~3s from end of speech.
2. Avatar visibly reacts: idle, listening, thinking, speaking, error.
3. Works with no network (degraded quality, not degraded function).
4. Nothing crashes the daemon — every failure has a spoken or visual fallback.

## Target environment (measured 2026-08-17)

| Property | Value |
|---|---|
| OS / session | Ubuntu GNOME, **X11** (`XDG_SESSION_TYPE=x11`) |
| CPU / RAM | 16 cores / 30 GB |
| GPU | **none** — all local inference is CPU-bound |
| Audio | PipeWire, `pactl` present, working input source |
| Installed | `ollama` (`qwen2.5:1.5b`, `qwen3:8b`, `qwen3-vl`, `nomic-embed-text`), `espeak-ng`, `spd-say` |
| Missing | `piper`, `faster-whisper` |

X11 is a hard assumption for v1. The overlay relies on X11 transparency and click-through
semantics; moving to Wayland is a v2 concern, not a v1 constraint to design around.

### Measured inference throughput (ollama, this machine)

| Model | Prefill | Generation | First sentence (~20 tok) |
|---|---|---|---|
| `qwen2.5:1.5b` | 0.75s | 20.5 tok/s | ~1.75s |
| `qwen3:8b` | 2.87s | 4.6 tok/s | ~7.2s |

Conclusion: `qwen3:8b` is unusable on the interactive path and is **not** part of v1.
`qwen2.5:1.5b` is the local model.

### Measured cloud endpoint

`POST https://maxai.knowmax.in/llm/chat/completions` — connect 0.23s, TTFB 0.47s, returns
`401 {"error":"Unauthorized"}` without credentials. OpenAI-compatible path shape.

## Prerequisites before implementation

These are inputs, not design decisions. Implementation step 1 resolves them:

1. **API credential** for `maxai.knowmax.in` and its header scheme (`Authorization: Bearer …`
   vs `x-api-key: …`). Determined by trying Bearer first; the 401 body is the oracle.
2. **Model identifier** served by that endpoint — read from `GET /llm/models` once
   authenticated, then written into `config.toml`.
3. **Real generation throughput** of the cloud model, measured the same way the local models
   were. If cloud first-token exceeds ~1.5s, revisit the default-path choice (see
   "Reversal condition" below).

The credential is read from an environment variable named in config. **No key is committed.**

## Architecture

Two processes, one WebSocket. The socket is the only contract between them.

```
┌─ daemon (Python, asyncio) ────────────────────────┐        ┌─ overlay (Electron) ──┐
│                                                   │        │                       │
│  hotkey ─► mic ─► silence detect ─► STT           │   WS   │  procedural SVG face  │
│                                     │             │◄──────►│  state animations     │
│                          router ────┤             │  :8765 │  drag + click-through │
│                          ├─ cloud (default)       │        │                       │
│                          └─ local 1.5b (fallback) │        │                       │
│                                     │             │        │                       │
│                     sentence chunker ─► piper ─► out       │                       │
└───────────────────────────────────────────────────┘        └───────────────────────┘
```

**Why two processes:** the overlay is a view with zero domain logic. It can crash, be
restarted, or be replaced (a different UI toolkit, a browser tab) without touching the
pipeline. Conversely the daemon is debuggable and testable with no display at all — which is
what makes the `--text` mode below possible.

**Why WebSocket over stdio:** independent restart, and opening the socket in a browser gives a
free debug view of every event the overlay receives.

### Protocol

Daemon → overlay:

| Event | Payload | Purpose |
|---|---|---|
| `state` | `{value: "idle"\|"listening"\|"thinking"\|"speaking"\|"error"}` | drives avatar expression |
| `transcript` | `{text, final}` | shows what was heard |
| `reply` | `{delta}` | streamed reply text |
| `level` | `{rms}` 0.0–1.0 | mic level when listening, output level when speaking; drives ring pulse and mouth morph |
| `error` | `{message}` | human-readable failure |
| `route` | `{via: "cloud"\|"local"}` | small badge; makes fallback visible instead of mysterious |

Overlay → daemon:

| Event | Payload |
|---|---|
| `activate` | `{}` — avatar clicked |
| `cancel` | `{}` — Esc pressed |
| `move` | `{x, y}` — persist avatar position |

## Components

### `daemon/main.py` — state machine + WS server

Owns the single state variable (`idle`/`listening`/`thinking`/`speaking`/`error`) and the
asyncio loop. Every transition emits a `state` event. Accepts `--text` to read stdin instead
of the microphone.

**Hotkey semantics — tap, not hold.** A tap while `idle` opens the microphone; end of speech is
detected by silence, not by key release. A tap while `listening` cancels. A tap while
`thinking` or `speaking` is barge-in: abort and reopen the microphone. One key, four meanings,
determined entirely by current state — which is why the state variable lives here and nowhere
else.

**Hotkey mechanism:** `pynput.keyboard.GlobalHotKeys`, which grabs on X11 with no
desktop-environment configuration.
`# ponytail: pynput X11 grab; if it conflicts with another app's binding, bind a GNOME custom
shortcut to a tiny "flames toggle" CLI that pokes the WebSocket instead.`

**`--text` mode is a first-class requirement, not a debug afterthought.** The pipeline will be
exercised hundreds of times during development and speaking each one aloud is not viable. It
also makes the LLM and routing layers testable with no audio hardware.

### `daemon/audio.py` — capture and playback

- Capture at **16 kHz mono int16** (faster-whisper's native rate — no resampling).
- End-of-speech: RMS below `rms_threshold` continuously for `silence_ms`. Hard cap at
  `max_record_s` so a stuck mic can't record forever.
- Playback: piper's raw output is read in chunks by the daemon, RMS-measured per chunk (that
  measurement is what feeds `level` for lip-sync), then written to `paplay --raw`. Piping
  through Python rather than shelling out is what buys real mouth animation.
- The playback subprocess handle is retained so **barge-in** can kill it.

### `daemon/stt.py` — speech to text

`faster-whisper`, model `base.en`, `compute_type=int8`. ~0.8s for a 5s clip on 16 cores.
Single function: `transcribe(pcm) -> str`. Empty or whitespace-only results short-circuit —
the LLM is never called on silence.

### `daemon/llm.py` — routing, streaming, fallback

Two clients behind one `stream(messages) -> AsyncIterator[str]` interface:

- **`CloudClient`** — `POST {base_url}/chat/completions`, `stream: true`, SSE parsing
  (`data:` lines, `[DONE]` sentinel, blank keepalives ignored).
- **`LocalClient`** — ollama `POST /api/chat`, `stream: true`, NDJSON.

**Routing rule:** cloud, unless any of — `private_mode` is on, the circuit breaker is open, or
cloud produces no first token within `first_token_timeout_s` (2.5s). Any of those routes to
local and emits `route: local`.

**Circuit breaker:** a cloud failure records a timestamp; cloud is skipped entirely for
`circuit_open_s` (60s) afterwards. Without this, every request pays the 2.5s timeout while the
network is down.

`# ponytail: crude timestamp breaker, no half-open probing — add exponential backoff only if
flapping is observed in practice.`

**`private_mode`** pins routing to local. Toggled by config, or by the transcript matching
`go private` / `private mode` / `go public`, which is handled before any network call and
acknowledged locally. This exists because a personal assistant used for thinking out loud
sends personal content to a company-hosted endpoint by default.

### `daemon/tts.py` — chunking and speech

**Sentence chunker** — the one genuinely bug-prone pure function here, and the reason TTS can
start before generation finishes. Splits the token stream on `.!?` followed by whitespace or
end-of-stream, but must not split on:

- abbreviations: `Dr.`, `e.g.`, `etc.`, `vs.`
- decimals: `3.14`
- ellipses: `...`

Enforces a minimum chunk length (`min_chunk_chars`, 25) so speech isn't choppy, and flushes
any remainder when the stream closes.

**Synthesis** — piper with the configured voice, streamed to `audio.py`. On piper failure,
falls back to `espeak-ng`, which is already installed and therefore free insurance.

**Pre-rendered filler** — a small set of wavs synthesized once at first run ("let me think on
that", "one moment") so a slow route can start speaking at 0ms instead of sitting silent.

### `overlay/main.js` — the window

```
transparent: true, frame: false, alwaysOnTop: true (level 'screen-saver'),
skipTaskbar: true, resizable: false, hasShadow: false, focusable: false
```

`focusable: false` matters: the avatar must never steal keyboard focus from the window you're
working in.

**Click-through:** `setIgnoreMouseEvents(true, {forward: true})` by default. The renderer
watches `mousemove`; entering the avatar's bounding box IPCs the main process to disable
ignore-mouse so clicks and drags land, and leaving re-enables it. This is the reason the
overlay can sit permanently on screen without being in the way.

**Drag:** `-webkit-app-region: drag` on the avatar element; window `moved` event persists
bounds via a `move` message.

Electron transparency on X11 may require `--enable-transparent-visuals`; this is documented in
the README rather than designed around.

### `overlay/avatar.js` — procedural SVG face

No image assets, no animation runtime. Roughly five SVG elements — a glow ring, two eyes, a
mouth path, a hood arc — animated by CSS transitions on a state class plus CSS custom
properties written from the WS events.

| State | Animation |
|---|---|
| `idle` | slow breathe (scale 1 ↔ 1.02, 4s); blink (eye `scaleY` → 0.1 for 120ms at random 3–7s intervals) |
| `listening` | forward tilt ~2°, eyes widen, ring `stroke-width` driven by `--level` |
| `thinking` | eyes drift up-left, ring `stroke-dashoffset` rotates continuously |
| `speaking` | mouth path opening driven by `--level` |
| `error` | ring hue → red, eyes flatten to lines |

## Latency budget

| Step | Cost |
|---|---|
| silence detection | 700ms (tunable) |
| STT `base.en` int8, 5s clip | ~800ms |
| cloud first token (est., needs measurement) | ~500–900ms |
| first sentence accumulated | ~300–600ms |
| piper first chunk | ~150ms |
| **end of speech → first audio** | **≈2.5–3.1s**, continuous thereafter |

Local-fallback path substitutes ~1.75s for the two cloud rows, landing in the same range.

**Reversal condition:** if measured cloud first-token latency exceeds ~1.5s, flip the default
to local `qwen2.5:1.5b` and use cloud only for router-flagged hard questions. The client
interface is identical either way, so this is a config change plus a routing predicate — the
architecture does not change.

## Barge-in

Pressing the hotkey while Flames is speaking kills the playback subprocess and returns to
`listening`. Not polish — without it, any reply longer than a few sentences makes the
assistant unusable, because there is no way to stop it.

## Error handling

Every failure is non-fatal and observable. The daemon does not exit.

| Failure | Behaviour |
|---|---|
| Cloud 4xx/5xx/timeout | fall back to local, emit `route: local`; open circuit breaker |
| Ollama unreachable *and* cloud unreachable | `error` state, spoken "backend's not running" |
| piper missing or crashes | fall back to `espeak-ng` |
| No input device | `error` state + log; hotkey becomes a no-op with a spoken message |
| Empty transcript | return to `idle` without calling any LLM |
| Overlay disconnects | daemon keeps working headless; reconnect is idempotent |

## Testing

One file, `test_pipeline.py`, plain asserts run as `python test_pipeline.py`. No framework, no
fixtures directory.

1. **Chunker** — `"Dr. Smith went home. Next."` → 2 chunks split at the right place;
   `"3.14 is pi."` → 1; trailing partial text is flushed at stream close.
2. **Router** — `private_mode` forces local; an open circuit forces local; default is cloud.
3. **SSE parser** — multi-line `data:`, `[DONE]` termination, blank keepalive lines ignored.
4. **STT round-trip** — synthesize "hello world" with piper into a wav, feed it to
   `transcribe()`, assert `"hello"` appears. Self-contained: the TTS half generates the test
   input for the STT half, so no audio fixture is committed.

## Configuration

`daemon/config.toml`. The physical setup — mic sensitivity, room noise, preferred speech rate
— cannot be derived from the design, so every such value is a knob.

```toml
[cloud]
base_url = "https://maxai.knowmax.in/llm"
api_key_env = "FLAMES_CLOUD_KEY"   # name of the env var, never the key
model = ""                          # filled from GET /llm/models at setup
first_token_timeout_s = 2.5
circuit_open_s = 60

[local]
ollama_url = "http://localhost:11434"
model = "qwen2.5:1.5b"

[stt]
model = "base.en"
compute_type = "int8"

[tts]
voice = "en_US-amy-medium"
speed = 1.0
min_chunk_chars = 25

[audio]
silence_ms = 700
rms_threshold = 0.015
max_record_s = 30

[ui]
hotkey = "<super>+space"
x = -1            # -1 = default position, bottom-right
y = -1
private_mode = false
```

## File layout

```
flames/
  daemon/
    main.py        # asyncio loop, WS server, state machine, --text mode
    audio.py       # mic capture, silence detection, playback + RMS metering
    stt.py         # faster-whisper wrapper
    llm.py         # cloud + local clients, routing, circuit breaker
    tts.py         # sentence chunker, piper, espeak fallback, filler wavs
    config.toml
  overlay/
    main.js        # Electron window, click-through, IPC
    index.html
    avatar.js      # SVG face + state animations
  test_pipeline.py
  README.md
```

Deliberately flat: no `src/`, no abstract base classes, no plugin registry. Eleven files.

## Implementation order

Each milestone is independently runnable and testable, and none requires the UI to debug the
pipeline.

| # | Milestone | Proves |
|---|---|---|
| M1 | Text round-trip: stdin → route → cloud/local → stdout | credentials, SSE parsing, routing, fallback, circuit breaker |
| M2 | Voice out: + chunker + piper + barge-in | chunking correctness, playback control |
| M3 | Voice in: + mic + silence detection + STT | end-to-end latency against the budget |
| M4 | Overlay: Electron window + WS + avatar states | transparency, click-through, drag, animation |
| M5 | Polish: global hotkey, position persistence, error states, private mode | daily usability |

## Deliberate omissions

| Omitted | Add when |
|---|---|
| Wake word ("hey flames") | the hotkey loop is in daily use and the trigger is the friction |
| Conversation memory beyond the current exchange | you notice yourself repeating context |
| Tool calling / desktop control | after v1 is stable; highest-risk surface, deserves its own spec |
| Daily briefings (learning topic, trending repos) | own slice — bolts onto the same router with no redesign |
| pgvector / RAG (as used in Project-Aura next door) | personal memory is small; SQLite + FTS5 first |
| Rasa-style intent classification | the LLM routes; a second NLU layer is dead weight |
| Wayland support | if the session type changes |
```
