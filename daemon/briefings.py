"""Daily briefings: learning topic + trending GitHub repo, on demand.

No scheduler anywhere in this file. "Once per day" is purely a date-stamped
cache check — the first ask each day regenerates, every later ask that same
day returns the cached text instantly.
"""
import json
import re
from datetime import date
from pathlib import Path

CACHE_PATH = Path.home() / ".config" / "flames" / "briefing.json"

_BRIEFING_RE = re.compile(
    r"^\s*(what'?s\s+my\s+briefing|today'?s\s+briefing|give\s+me\s+my\s+briefing"
    r"|daily\s+briefing|briefing)\s*\??\s*$", re.I)


def briefing_requested(text):
    return bool(_BRIEFING_RE.match(text))


def load_cached_briefing():
    try:
        data = json.loads(CACHE_PATH.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    if data.get("date") != date.today().isoformat():
        return None
    return data.get("text")


def save_briefing(text):
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(json.dumps({"date": date.today().isoformat(), "text": text}))
