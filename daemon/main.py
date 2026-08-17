"""Flames daemon: state machine, event emission, pipeline orchestration."""
import argparse
import asyncio
import json
import sys
import time

import audio
import config
import llm
import stt
import tts

CFG = config.load_config()
ROUTER = llm.Router(CFG)
STATE = "idle"
_CLIENTS = set()


async def emit(type_, **kw):
    """Broadcast one event. Task 13 attaches real WebSocket clients."""
    payload = json.dumps({"type": type_, **kw})
    if not _CLIENTS:
        print(f"[event] {payload}", flush=True)
    for ws in list(_CLIENTS):
        try:
            await ws.send(payload)
        except Exception:
            _CLIENTS.discard(ws)


async def set_state(value):
    global STATE
    if value != STATE:
        STATE = value
        await emit("state", value=value)


async def _stream_with_fallback(messages):
    """Yield reply deltas, falling back from cloud to local on any failure.

    Emits exactly one `route` event naming the path that actually produced text.
    """
    choice = ROUTER.choose(time.monotonic())
    if choice == "cloud":
        try:
            agen = ROUTER.client("cloud").stream(messages)
            guarded = llm.guard_first_token(
                agen, CFG.cloud.first_token_timeout_s)
            first = await guarded.__anext__()
            await emit("route", via="cloud")
            yield first
            async for delta in guarded:
                yield delta
            return
        except (asyncio.TimeoutError, StopAsyncIteration, Exception) as exc:
            ROUTER.trip(time.monotonic())
            await emit("error", message=f"cloud unavailable: {type(exc).__name__}")
    await emit("route", via="local")
    try:
        async for delta in ROUTER.client("local").stream(messages):
            yield delta
    except Exception as exc:
        await emit("error", message="backend's not running")
        raise


async def speak_reply(deltas):
    """Consume reply deltas, speaking each sentence as soon as it completes."""
    chunker = tts.Chunker(CFG.tts.min_chunk_chars)
    parts = []

    async def on_level(v):
        await emit("level", rms=v)

    async for delta in deltas:
        parts.append(delta)
        await emit("reply", delta=delta)
        for sentence in chunker.feed(delta):
            await set_state("speaking")
            await tts.speak(sentence, CFG, on_level)
    tail = chunker.flush()
    if tail:
        await set_state("speaking")
        await tts.speak(tail, CFG, on_level)
    return "".join(parts)


async def respond(text, speak_aloud=True):
    """Full text->text (and optionally ->speech) path. Returns the reply."""
    tts.stop_speaking()

    cmd = llm.private_command(text)
    if cmd is not None:
        ROUTER.set_private(cmd)
        reply = ("Private mode on. Staying local."
                 if cmd else "Private mode off. Using the cloud again.")
        await emit("reply", delta=reply)
        if speak_aloud:
            await set_state("speaking")
            await tts.speak(reply, CFG, lambda v: emit("level", rms=v))
        await set_state("idle")
        return reply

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


async def text_loop(speak_aloud=True):
    print("flames --text ready. Type a message, Ctrl-D to quit.", flush=True)
    loop = asyncio.get_running_loop()
    while True:
        line = await loop.run_in_executor(None, sys.stdin.readline)
        if not line:
            return
        line = line.strip()
        if not line:
            continue
        reply = await respond(line, speak_aloud=speak_aloud)
        print(f"\nflames> {reply}\n", flush=True)


async def listen_once():
    """One activation: record -> transcribe -> respond -> speak."""
    tts.stop_speaking()
    await set_state("listening")

    async def on_level(v):
        await emit("level", rms=v)

    try:
        pcm = await audio.record(CFG, on_level)
    except Exception as exc:
        await emit("error", message=f"no microphone: {exc}")
        await set_state("error")
        return

    await set_state("thinking")
    text = await asyncio.to_thread(stt.transcribe, pcm, CFG)
    await emit("transcript", text=text, final=True)
    if not text:
        await set_state("idle")   # shrug: never call the LLM on silence
        return

    await respond(text)


async def voice_loop():
    stt.warmup(CFG)
    await tts.ensure_filler(CFG)
    await set_state("idle")
    print("flames voice mode. Press Enter to talk, Ctrl-C to quit.", flush=True)
    loop = asyncio.get_running_loop()
    while True:
        line = await loop.run_in_executor(None, sys.stdin.readline)
        if not line:
            return
        await listen_once()


def main():
    ap = argparse.ArgumentParser(prog="flames")
    ap.add_argument("--text", action="store_true",
                    help="read stdin instead of the microphone")
    ap.add_argument("--silent", action="store_true",
                    help="skip TTS (fast iteration on the LLM path)")
    args = ap.parse_args()
    if args.text:
        asyncio.run(text_loop(speak_aloud=not args.silent))
    else:
        asyncio.run(voice_loop())


if __name__ == "__main__":
    main()
