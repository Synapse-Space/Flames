"""Flames daemon: state machine, event emission, pipeline orchestration."""
import argparse
import asyncio
import json
import os
import sys
import threading
import time
import traceback
from collections import deque

import audio
import briefings
import config
import desktop
import dev
import dictation
import llm
import reminders
import stt
import system
import tts
import wakeword
import websearch
import websockets
import workmodes
from commands import CommandError, is_affirmative, normalize

CFG = config.load_config()
ROUTER = llm.Router(CFG)
STATE = "idle"
# In-memory only, resets on restart — say "forget everything" to clear early.
_HISTORY = deque(maxlen=2 * CFG.system.history_turns)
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


# A confirmation outlives the question only briefly: a "yes" said minutes later
# is about something else.
CONFIRM_TTL_S = 45
_PENDING = None        # (async callable, deadline) awaiting a spoken yes
_DICTATING = False


def _set_pending(run):
    global _PENDING
    _PENDING = (run, time.monotonic() + CONFIRM_TTL_S)


def _set_dictating(value):
    global _DICTATING
    _DICTATING = value


def _clear_followups():
    """Forget any open question or dictation session."""
    global _PENDING
    _PENDING = None
    _set_dictating(False)


def match_command(text):
    """First module to recognise the sentence wins. desktop is last because
    "open <name>" is the broadest pattern."""
    for match in (reminders.match, websearch.match, dev.match, system.match,
                  lambda t, c: dictation.match(t, c, _set_dictating),
                  lambda t, c: workmodes.match(t, c, _dispatch_step),
                  desktop.match):
        command = match(text, CFG)
        if command is not None:
            return command
    return None


async def _dispatch_step(text):
    """Run one work-mode step. Nobody is there to answer a question midway, so
    a step that needs confirmation is refused."""
    command = match_command(text)
    if command is None:
        raise CommandError(f"I don't know how to {text}.")
    if command.confirm:
        raise CommandError(f"{text} needs confirmation.")
    try:
        return await command.run()
    except desktop.NeedsConfirm:
        raise CommandError(f"{text} needs confirmation.") from None


async def _run_command(run):
    """Every failure becomes a spoken sentence; the state never sticks."""
    await set_state("thinking")
    try:
        return await run()
    except desktop.NeedsConfirm as ask:
        _set_pending(ask.run)
        return ask.question
    except CommandError as exc:
        return str(exc)
    except Exception:
        traceback.print_exc()
        return "Sorry, that didn't work."


async def _speak_and_finish(reply, speak_aloud):
    await emit("reply", delta=reply)
    if speak_aloud:
        await set_state("speaking")
        await tts.speak(reply, CFG, lambda v: emit("level", rms=v))
    await set_state("idle")
    return reply


async def respond(text, speak_aloud=True):
    """Full text->text (and optionally ->speech) path. Returns the reply."""
    global _PENDING
    tts.stop_speaking()

    if _PENDING is not None:
        (run, deadline), _PENDING = _PENDING, None
        if time.monotonic() < deadline:
            reply = (await _run_command(run) if is_affirmative(text)
                     else "Okay, cancelled.")
            return await _speak_and_finish(reply, speak_aloud)

    if _DICTATING:
        if dictation.is_stop(text):
            _set_dictating(False)
            return await _speak_and_finish("Dictation off.", speak_aloud)
        try:
            await dictation.type_text(text)
        except CommandError as exc:
            _set_dictating(False)
            return await _speak_and_finish(str(exc), speak_aloud)
        await set_state("idle")
        return ""

    cmd = llm.private_command(text)
    if cmd is not None:
        ROUTER.set_private(cmd)
        reply = ("Private mode on. Staying local."
                 if cmd else "Private mode off. Using the cloud again.")
        return await _speak_and_finish(reply, speak_aloud)

    command = match_command(text)
    if command is not None:
        if command.confirm:
            _set_pending(command.run)
            reply = command.confirm
        else:
            reply = await _run_command(command.run)
        return await _speak_and_finish(reply, speak_aloud)

    if briefings.briefing_requested(text):
        cached = briefings.load_cached_briefing()
        if cached:
            reply = cached
        else:
            await set_state("thinking")
            reply = await briefings.generate_briefing(CFG)
        return await _speak_and_finish(reply, speak_aloud)

    if llm.forget_command(text):
        _HISTORY.clear()
        reply = "Alright, starting fresh."
        return await _speak_and_finish(reply, speak_aloud)

    await set_state("thinking")
    messages = ([{"role": "system", "content": CFG.system.prompt}]
                + list(_HISTORY)
                + [{"role": "user", "content": text}])
    try:
        deltas = _stream_with_fallback(messages)
        if speak_aloud:
            reply = await speak_reply(deltas)
        else:
            reply = "".join([d async for d in deltas])
    except Exception:
        await set_state("error")
        return ""
    if reply:
        _HISTORY.append({"role": "user", "content": text})
        _HISTORY.append({"role": "assistant", "content": reply})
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


_RECORD_CANCEL = None
# One conversation at a time. A cancelled task still has cleanup to do, and its
# `finally` re-arms the wake word; without the lock that lands in the middle of
# the next recording.
_LISTEN_LOCK = asyncio.Lock()


async def listen_once():
    """One activation. Keeps the mic open for follow-ups Flames itself asked
    for: the answer to a confirmation, or the next dictated sentence."""
    async with _LISTEN_LOCK:
        wakeword.stop()
        try:
            while await _listen_turn() and (_PENDING is not None or _DICTATING):
                pass
        finally:
            _start_wakeword()


async def _listen_turn():
    """record -> transcribe -> respond -> speak. False if nothing was said."""
    global _RECORD_CANCEL
    tts.stop_speaking()
    await set_state("listening")

    async def on_level(v):
        await emit("level", rms=v)

    cancel = _RECORD_CANCEL = threading.Event()
    try:
        pcm = await audio.record(CFG, on_level, cancel_event=cancel)
    except Exception as exc:
        _clear_followups()
        await emit("error", message=f"no microphone: {exc}")
        await set_state("error")
        return False
    finally:
        cancel.set()   # task.cancel() can't stop the recording thread; this does

    await set_state("thinking")
    text = await asyncio.to_thread(stt.transcribe, pcm, CFG)
    await emit("transcript", text=text, final=True)
    if not text:
        _clear_followups()
        await set_state("idle")   # shrug: never call the LLM on silence
        return False

    if not normalize(text):   # just "hey jarvis" again: still our turn to listen
        return await _listen_turn()
    await respond(text)
    return True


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


_ACTIVE_TASK = None


async def handle_client_message(msg):
    """Dispatch one overlay -> daemon message. Unknown types are ignored."""
    global _ACTIVE_TASK
    kind = msg.get("type")
    if kind == "activate":
        if _ACTIVE_TASK is None or _ACTIVE_TASK.done():
            _ACTIVE_TASK = asyncio.ensure_future(listen_once())
            await asyncio.sleep(0)  # let the task actually start
        return
    if kind == "cancel":
        _clear_followups()
        tts.stop_speaking()
        if _RECORD_CANCEL is not None:
            _RECORD_CANCEL.set()
        if _ACTIVE_TASK is not None and not _ACTIVE_TASK.done():
            _ACTIVE_TASK.cancel()
        await set_state("idle")
        return
    if kind == "move":
        config.save_state({"x": msg.get("x"), "y": msg.get("y")})
        return


async def ws_handler(ws):
    _CLIENTS.add(ws)
    await ws.send(json.dumps({"type": "state", "value": STATE}))
    try:
        async for raw in ws:
            try:
                await handle_client_message(json.loads(raw))
            except json.JSONDecodeError:
                continue
    except websockets.ConnectionClosed:
        pass
    finally:
        _CLIENTS.discard(ws)


WAKE_MODEL = None


def _start_wakeword():
    if not (CFG.wake_word.enabled and WAKE_MODEL is not None):
        return
    loop = asyncio.get_running_loop()

    def fire():
        asyncio.run_coroutine_threadsafe(on_wake(), loop)

    def broken():
        asyncio.run_coroutine_threadsafe(_mic_lost(), loop)

    wakeword.start(WAKE_MODEL, CFG, fire, broken)


async def _popup(message):
    """Desktop notification. True if it was shown."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "notify-send", "--app-name=Flames", "--", "Flames", message)
        return await asyncio.wait_for(proc.wait(), 5) == 0
    except (OSError, asyncio.TimeoutError):
        return False


async def _mic_lost():
    """Going deaf silently looks like Flames ignoring you, so say it."""
    message = "I can't reach the microphone. I'll keep trying."
    await emit("error", message=message)
    await _popup(message)


async def on_wake():
    """Unlike the hotkey, the wake word can only ever start listening. It must
    not cancel or barge in, and anyone in earshot can say it, so it does
    nothing while the screen is locked."""
    if _ACTIVE_TASK is not None and not _ACTIVE_TASK.done():
        return   # that task re-arms the listener when it ends
    if await system.is_locked():
        wakeword.stop()
        _start_wakeword()   # the listener exits after each detection
        return
    await handle_client_message({"type": "activate"})


async def announce(message):
    """Deliver a due reminder: notification at once, speech when free."""
    shown = await _popup(message)

    async def say():
        async with _LISTEN_LOCK:
            wakeword.stop()   # or it would hear Flames talking
            try:
                await _speak_and_finish(message, True)
            finally:
                _start_wakeword()

    global _ACTIVE_TASK
    while _ACTIVE_TASK is not None and not _ACTIVE_TASK.done():
        await asyncio.wait({_ACTIVE_TASK})
    task = _ACTIVE_TASK = asyncio.ensure_future(say())
    await asyncio.wait({task})   # cut short by the hotkey still counts as told
    if not task.cancelled() and task.exception():
        print(f"reminder speech failed: {task.exception()!r}", flush=True)
        if not shown:
            raise task.exception()   # nobody was told: reminders.py will retry


# Binding to loopback alone doesn't stop cross-site WebSocket hijacking — WS
# handshakes aren't subject to CORS, so any web page open in a browser tab
# could otherwise connect and send {"type":"activate"} to silently trigger
# the mic. Restrict to the overlay's real Origin (file://, confirmed
# empirically) plus no-Origin clients (our own test scripts and CLI tools);
# any http(s) page origin is rejected.
ALLOWED_WS_ORIGINS = ["file://", None]


async def serve():
    """Run the WS server alongside the voice loop until interrupted."""
    global WAKE_MODEL
    stt.warmup(CFG)
    await tts.ensure_filler(CFG)
    if CFG.wake_word.enabled:
        WAKE_MODEL = wakeword.load_model(CFG)
    start_hotkey(asyncio.get_running_loop())
    _start_wakeword()
    async with websockets.serve(ws_handler, "127.0.0.1", CFG.ui.ws_port,
                                origins=ALLOWED_WS_ORIGINS):
        print(f"flames listening on ws://127.0.0.1:{CFG.ui.ws_port}", flush=True)
        await set_state("idle")
        await reminders.watch(announce)   # runs forever


async def on_hotkey():
    """One key, four meanings, decided by the current state.

    idle              -> start listening
    listening         -> cancel
    thinking/speaking -> barge in: stop and reopen the mic
    error             -> retry by listening again
    """
    global _ACTIVE_TASK
    if STATE == "listening":
        await handle_client_message({"type": "cancel"})
        return
    if STATE in ("thinking", "speaking"):
        tts.stop_speaking()
        if _ACTIVE_TASK is not None and not _ACTIVE_TASK.done():
            _ACTIVE_TASK.cancel()
        _ACTIVE_TASK = asyncio.ensure_future(listen_once())
        await asyncio.sleep(0)  # let the task actually start
        return
    await handle_client_message({"type": "activate"})


# ponytail: pynput grabs the key on X11 with no desktop configuration. If it
# collides with another app's binding, bind a GNOME custom shortcut to a tiny
# CLI that sends {"type":"activate"} over the WebSocket instead.
def start_hotkey(loop):
    try:
        from pynput import keyboard
    except Exception as exc:
        print(f"hotkey unavailable ({exc}); use the overlay or --text", flush=True)
        return

    def fire():
        asyncio.run_coroutine_threadsafe(on_hotkey(), loop)

    listener = keyboard.GlobalHotKeys({CFG.ui.hotkey: fire})
    listener.daemon = True
    listener.start()
    print(f"hotkey {CFG.ui.hotkey} armed", flush=True)


def drop_credentials():
    """ROUTER has read them by now. Everything Flames launches (apps, terminals,
    project tests) inherits this environment and has no business seeing them."""
    for name in (CFG.cloud.api_key_env, CFG.cloud.base_url_env):
        os.environ.pop(name, None)


def main():
    ap = argparse.ArgumentParser(prog="flames")
    ap.add_argument("--text", action="store_true",
                    help="read stdin instead of the microphone")
    ap.add_argument("--silent", action="store_true",
                    help="skip TTS (fast iteration on the LLM path)")
    args = ap.parse_args()
    drop_credentials()
    if args.text:
        asyncio.run(text_loop(speak_aloud=not args.silent))
    else:
        try:
            asyncio.run(serve())
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
