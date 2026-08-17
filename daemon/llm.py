"""LLM clients, streaming, and routing."""
import json

DONE = object()  # unique sentinel: the stream terminated cleanly


def sse_delta(line):
    """Parse one SSE line.

    Returns the content delta (str), DONE if the stream ended,
    or None if the line carries nothing to emit.
    """
    line = line.strip()
    if not line.startswith("data:"):
        return None
    payload = line[len("data:"):].strip()
    if payload == "[DONE]":
        return DONE
    try:
        obj = json.loads(payload)
    except json.JSONDecodeError:
        return None
    choices = obj.get("choices") or []
    if not choices:
        return None
    content = choices[0].get("delta", {}).get("content")
    # `content` may legitimately be a single space, so test for None,
    # not for falsiness.
    return content if content else None
