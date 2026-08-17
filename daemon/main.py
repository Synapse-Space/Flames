"""Flames daemon: state machine, event emission, pipeline orchestration."""
import asyncio
import json

STATE = "idle"
_CLIENTS = set()


async def emit(type_, **kw):
    """Broadcast one event. Task 13 replaces the print with a WS fan-out."""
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


if __name__ == "__main__":
    asyncio.run(emit("state", value="idle"))
