"""Timers and one-off reminders, by voice.

Items are kept in a JSON file as wall-clock due times, so they survive a
daemon restart and a suspend. `watch` delivers them; `match` only recognises.
"""
import asyncio
import json
import os
import re
import tempfile
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from commands import Command, CommandError, normalize

PATH = Path.home() / ".config" / "flames" / "reminders.json"
POLL_S = 1.0
RETRY_S = 30.0          # wait this long before re-announcing a failed item
LATE_S = 60             # later than this counts as missed (e.g. suspend)
MAX_S = 30 * 86400
now = time.time         # tests replace this

NEED_TIME = ("When should I remind you? Say something like in 20 minutes, or at "
             "5 PM tomorrow. I can't do other dates or repeating reminders.")
NEED_LENGTH = "For how long? Say something like set a timer for 5 minutes."


# --- storage -----------------------------------------------------------------

def _valid(item):
    return (isinstance(item, dict)
            and all(isinstance(item.get(k), str) for k in ("id", "kind", "text"))
            and isinstance(item.get("due"), (int, float))
            and 0 <= item["due"] < 1e11)   # also rejects NaN


def load():
    """Pending items, soonest first. A missing or corrupt file is empty."""
    try:
        data = json.loads(PATH.read_text())
    except (OSError, ValueError):
        return []
    items = data if isinstance(data, list) else []
    return sorted(filter(_valid, items), key=lambda i: i["due"])


def _save(items):
    PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=PATH.parent, prefix=".reminders-")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(items, f, indent=2)
        os.replace(tmp, PATH)
    except BaseException:
        os.unlink(tmp)
        raise


def _update(items):
    try:
        _save(items)
    except OSError:
        raise CommandError("I couldn't save that to disk.") from None


# --- parsing spoken numbers, durations and clock times -------------------------

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve "
         "thirteen fourteen fifteen sixteen seventeen eighteen nineteen").split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_NUM_RE = re.compile(
    rf"\b(?:({'|'.join(_TENS)})(?:[ -]({'|'.join(_ONES[1:10])}))?"
    rf"|({'|'.join(_ONES)}))\b", re.I)


def _digits(s):
    """"twenty-five minutes" -> "25 minutes"."""
    def sub(m):
        tens, one, small = (g and g.lower() for g in m.groups())
        if small:
            return str(_ONES.index(small))
        return str(20 + 10 * _TENS.index(tens) + (_ONES.index(one) if one else 0))
    return _NUM_RE.sub(sub, s)


_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
_PART_RE = re.compile(
    r"(?P<neg>-|minus |negative )?"
    r"(?P<n>\d+(?:\.\d+)?|half(?: an?)?|(?:a )?quarter(?: of an)?|a couple(?: of)?|an?)"
    r"(?P<h1> and a half)?[ -]?"
    r"(?P<u>seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?)\b"
    r"(?P<h2> and a half)?")
_SEP_RE = re.compile(r",? and |, ?| ")


def parse_duration(s):
    """Seconds for "an hour and a half", or None. May be zero or negative."""
    s = re.sub(r"^an? (?=\d|half|quarter)", "", _digits(s.lower().strip(" ,.")))
    total, pos = 0.0, 0
    while m := _PART_RE.match(s, pos):
        n = m["n"]
        value = (float(n) if n[0].isdigit() else 0.5 if n.startswith("half")
                 else 0.25 if "quarter" in n else 2 if "couple" in n else 1)
        value += 0.5 * (bool(m["h1"]) + bool(m["h2"]))
        total += (-value if m["neg"] else value) * _UNITS[m["u"][0]]
        pos = m.end()
        if pos == len(s):
            return total
        if not (sep := _SEP_RE.match(s, pos)):
            return None
        pos = sep.end()
    return None


_PAST_RE = re.compile(
    rf"\b(?:a )?(half past|quarter past|quarter to) (\d{{1,2}}|{'|'.join(_ONES[1:13])})\b", re.I)


def _numeric_clock(s):
    """"quarter to five" -> "4:45"."""
    def sub(m):
        hour, how = int(_digits(m[2])), m[1].lower()
        if how == "quarter to":
            return f"{(hour - 1) or 12}:45"
        return f"{hour}:{'30' if how == 'half past' else '15'}"
    return _PAST_RE.sub(sub, s)


_DAY = r"(?:today|(?:tomorrow|this)(?: (?:morning|afternoon|evening|night))|tomorrow|tonight)"
_CLOCK_RE = re.compile(
    rf"(?:(?P<day1>{_DAY})(?: at)? )?"
    r"(?:(?P<word>noon|midnight)|(?P<h>\d{1,2})(?:[:. ]?(?P<m>\d{2}))?"
    r"(?: ?o['’]?clock)?(?: ?(?P<ap>[ap])\.? ?m\b\.?)?)"
    r"(?: in the (?P<part>morning|afternoon|evening))?"
    rf"(?:,? (?P<day2>{_DAY}))?")


def parse_clock(s):
    """Recognise "5.30 p.m. tomorrow"; resolve_clock turns it into a time."""
    m = _CLOCK_RE.fullmatch(_digits(s.lower().strip(" ,")))
    if not m or (m["day1"] and m["day2"]):
        return None
    day = m["day1"] or m["day2"] or ""
    if m["word"]:
        return (12 if m["word"] == "noon" else 0), 0, None, day
    hour, minute = int(m["h"]), int(m["m"] or 0)
    if hour > 23 or minute > 59 or (m["ap"] and hour == 0):
        return None
    if hour > 12 and m["ap"]:   # "17:30 pm" is harmless, "17:30 am" is not
        return (hour, minute, None, day) if m["ap"] == "p" else None
    if hour > 12 or (m["h"][0] == "0" and not m["ap"]):
        return hour, minute, None, day
    half = m["ap"]
    if not half:
        part = f"{m['part'] or ''} {day}"
        if "morning" in part:
            half = "a"
        elif "night" in part:
            half = "a" if hour == 12 or hour < 5 else "p"
        elif "afternoon" in part or "evening" in part:
            half = "p"
    return hour % 12, minute, half or "?", day


def resolve_clock(clock, at):
    """Epoch seconds for a parsed clock time, relative to the epoch `at`."""
    hour, minute, half, day = clock
    today = datetime.fromtimestamp(at)
    base = today.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if half == "p":
        base += timedelta(hours=12)
    options = [base, base + timedelta(hours=12)] if half == "?" else [base]
    if day.startswith("tomorrow"):
        if len(options) > 1:
            raise CommandError("Is that AM or PM? Please say it again with one of those.")
        # "tomorrow night at 1" is the small hours after tomorrow.
        late = "night" in day and base.hour < 5
        return (base + timedelta(days=2 if late else 1)).timestamp()
    for option in options:
        if option > today:
            return option.timestamp()
    # Past midnight still counts as tonight; other explicit days have gone by.
    if day and not (hour < 5 and half in (None, "a") and day in ("today", "tonight")):
        raise CommandError("That time has already passed today.")
    return (base + timedelta(days=1)).timestamp()


# --- wording -------------------------------------------------------------------

def say_duration(seconds):
    left, out = max(1, round(seconds)), []
    for name, size in (("day", 86400), ("hour", 3600), ("minute", 60), ("second", 1)):
        n, left = divmod(left, size)
        if n:
            out.append(f"{n} {name}{'s' * (n > 1)}")
    return " ".join(out)


def say_time(due, at):
    """"5:30 PM", "5 PM tomorrow" or "5 PM on Monday, January 4"."""
    d = datetime.fromtimestamp(due)
    clock = d.strftime("%-I:%M %p").replace(":00", "")
    days = (d.date() - datetime.fromtimestamp(at).date()).days
    return clock + ("" if days == 0 else " tomorrow" if days == 1
                    else " yesterday" if days == -1 else d.strftime(" on %A, %B %-d"))


def _timer_name(item):
    return re.sub(r"s\b", "", item["text"]) + " timer"   # "5 minute timer"


def _label(item):
    when = say_time(item["due"], now())
    if item["kind"] == "timer":
        return f"the {_timer_name(item)} ending at {when}"
    return f"{item['text']} at {when}"


def _plural(n, kind):
    return f"{n} {kind}{'s' * (n != 1)}"


# --- commands --------------------------------------------------------------------

def _add(kind, text, due):
    _update(load() + [{"id": uuid.uuid4().hex, "kind": kind, "text": text, "due": due}])


def _check(seconds):
    if seconds < 1:
        raise CommandError("That has to be at least one second from now.")
    if seconds > MAX_S:
        raise CommandError("That's too long. The most I can do is 30 days.")


def _timer(seconds):
    async def run():
        _check(seconds)
        length = say_duration(seconds)
        _add("timer", length, now() + seconds)
        return f"Timer set for {length}."
    return Command(run)


def _remind(link, message, when):
    """`when` is seconds from now, or a tuple from parse_clock."""
    async def run():
        at = now()
        if isinstance(when, tuple):
            due, lead = resolve_clock(when, at), ""
        else:
            _check(when)
            due, lead = at + when, f"in {say_duration(when)}, "
        _add("reminder", message, due)
        return f"Okay, I'll remind you {link} {message}, {lead}at {say_time(due, at)}."
    return Command(run)


def _fail(message):
    async def run():
        raise CommandError(message)
    return Command(run)


def _kinds(spoken):
    return [k for k in ("timer", "reminder") if k in spoken.lower()]


def _none(kinds):
    return f"You have no {' or '.join(k + 's' for k in kinds)}."


def _list(kinds):
    async def run():
        items = [i for i in load() if i["kind"] in kinds]
        if not items:
            return _none(kinds)
        parts = [f"a {_timer_name(i)} with {say_duration(i['due'] - now())} left"
                 if i["kind"] == "timer" else _label(i) for i in items]
        counts = [(sum(i["kind"] == k for i in items), k) for k in kinds]
        total = " and ".join(_plural(n, k) for n, k in counts if n)
        return f"You have {total}: {'; '.join(parts)}."
    return Command(run)


def _cancel_all(kinds):
    async def run():
        items = load()
        keep = [i for i in items if i["kind"] not in kinds]
        if len(keep) == len(items):
            return _none(kinds)
        _update(keep)
        counts = [(sum(i["kind"] == k for i in items), k) for k in kinds]
        return f"Cancelled {' and '.join(_plural(n, k) for n, k in counts if n)}."
    return Command(run)


_STOP = set("a an the my to about for at me that of in ending on".split())


def _words(s):
    """Comparable words; a clock time is one word ("5.30 p.m." -> "5:30pm")."""
    s = _digits(s.lower())
    s = re.sub(r"\b(\d{1,2})[:.](\d{2})\b", r"\1:\2", s)
    s = re.sub(r"(\d) ?([ap])\.? ?m\b\.?", r"\1\2m", s).replace(":00", "")
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w
            for w in re.findall(r"[\w:]+", s.replace("'", ""))} - _STOP


def _cancel_one(kind, query):
    async def run():
        items = load()
        found = [i for i in items if i["kind"] == kind]
        if not found:
            return _none([kind])
        if query:
            length = parse_duration(re.sub(r"^for ", "", query, flags=re.I))
            want = _words(say_duration(length) if kind == "timer" and length else query)
            exact = [i for i in found if _words(i["text"]) == want]
            found = exact or [
                i for i in found
                if want <= (have := _words(_label(i))) | {re.sub("[ap]m$", "", w) for w in have}]
        if not found:
            raise CommandError(f"I couldn't find that {kind}.")
        labels = list(dict.fromkeys(map(_label, found)))
        if len(labels) > 1:
            raise CommandError(f"Which {kind} should I cancel: {', or '.join(labels)}?")
        _update([i for i in items if i["id"] != found[0]["id"]])
        return f"Cancelled {labels[0]}."
    return Command(run)


def _rx(pattern):
    return re.compile(pattern, re.I)


_TIMER_RE = _rx(r"(?:(set|start)|create|make|give me|add)?\s*(?:me )?(?:an? |the |another )?"
                r"timer(?: (for|of))? (.+)")
_NAMED_TIMER_RE = _rx(r"(?:(?:set|start|create|make|add|give me)(?: me)? )?(.+?)[ -]timer")
_BARE_TIMER_RE = _rx(r"(?:set|start) (?:an? |another )?timer")

_P = r"(?:remind me|(?:set|create|add|make)(?: me)? a reminder),?"
_HEAD_RE = _rx(rf"{_P} (?:({_DAY}),? )?(in|at|for) (.+?),? (to|about|that) (.+)")
_BODY_RE = _rx(rf"{_P} (?:({_DAY}),? )?(to|about|that) (.+)")
_PREP_RE = _rx(r",? (in|at)(?= )")
_NO_MESSAGE_RE = _rx(rf"{_P} (?:({_DAY}),? )?(in|at|for) (.+)")
_TRAILING_DAY_RE = _rx(rf"(.+?),? ({_DAY}|in the (?:morning|afternoon|evening))")
_WEEKDAY = r"(?:mon|tues|wednes|thurs|fri|satur|sun)days?"
_MONTH = (r"(?:january|february|march|april|may|june|july|august|september"
          r"|october|november|december)")
_DATE = (rf"(?:(?:the )?day after tomorrow|(?:on|next|every|each) (?:the |other )?"
         rf"(?:{_WEEKDAY}|weekdays?|weekends?|week|month|year|day|hour|minute|morning"
         rf"|afternoon|evening|night|{_MONTH}\b.*|\d.*)|(?<!for )(?<!about )(?<!by ){_WEEKDAY})")
_OTHER_DATE_RE = _rx(rf".* {_DATE}")
# A reminder request whose time we can't use: say so, rather than let the LLM
# promise a reminder that will never fire.
_NO_TIME_RE = _rx(rf"{_P} to .+|remind me|(?:set|create|add|make)(?: me)? a reminder"
                  rf"|{_P} (?:{_DATE}|{_DAY}|later|soon|in a (?:bit|while|few \w+))\b.*")

_KIND = r"(?:timers?|reminders?)(?: (?:and|or) (?:timers?|reminders?))?"
_LIST_RE = _rx(
    rf"(?:(?:list|show|read|tell)(?: me)?(?: all)?(?: of)?(?: my| the)?(?: \w+ing)? ({_KIND})"
    rf"|(?:what|which) ({_KIND}) (?:are (?:running|active|set|pending|left)|do i have.*|have i set)"
    rf"|what are my ({_KIND})|(?:do i have|are there) any ({_KIND})(?: \w+ing| set)?"
    r"|how (?:much time|long) is left(?: on (?:the|my) (timers?))?)")
_VERB = r"(?:cancel|delete|remove|stop|clear|turn off)"
_CANCEL_ALL_RE = _rx(
    rf"{_VERB} (?:(?:all|both)(?: of)? )?(?:(?:the|my) )?"
    r"((?:timers|reminders)(?: and (?:timers|reminders))?)")
_CANCEL_ONE_RE = _rx(rf"{_VERB} (?:(?:the|my|that|a) )?(?:(.+?)[ -])?(timer|reminder)"
                     r"(?: ((?:to|about|for|at|that) .+))?")


def _match_timer(text):
    if m := _TIMER_RE.fullmatch(text):
        seconds = parse_duration(m[3])
        if seconds is not None:
            return _timer(seconds)
        return _fail(NEED_LENGTH) if m[1] and m[2] else None
    if m := _NAMED_TIMER_RE.fullmatch(text):
        seconds = parse_duration(m[1])
        if seconds is not None:
            return _timer(seconds)
    return _fail(NEED_LENGTH) if _BARE_TIMER_RE.fullmatch(text) else None


def _when(day, prep, spoken):
    prep = prep.lower()
    if prep != "at" and not day:
        seconds = parse_duration(spoken)
        if seconds is not None:
            return seconds
    return parse_clock(f"{day or ''} {spoken}") if prep != "in" else None


def _match_reminder(text):
    text = _numeric_clock(text)
    if m := _HEAD_RE.fullmatch(text):
        day, prep, spoken, link, message = m.groups()
        when = _when(day, prep, spoken)
        if when is not None:
            return _remind(link.lower(), message, when)
        if _digits(spoken)[0].isdigit():
            return _fail(NEED_TIME)
    if m := _BODY_RE.fullmatch(text):
        head_day, link, body = m.groups()
        question = re.match(r"(?:what|how|why|who|when|where)\b", body, re.I)
        # "arrive at 5 in 20 minutes": the time is the first tail that parses.
        for split in _PREP_RE.finditer(body):
            message, prep, spoken, day = (
                body[:split.start()], split[1], body[split.end() + 1:], head_day)
            if _when(day, prep, spoken) is None or (question and link.lower() != "to"):
                continue
            if _OTHER_DATE_RE.fullmatch(message):
                return _fail(NEED_TIME)
            # "... tomorrow in the morning at 9"
            while prep.lower() == "at" and (t := _TRAILING_DAY_RE.fullmatch(message)):
                message = t[1]
                if t[2].lower().startswith("in the"):
                    spoken += " " + t[2]
                else:
                    day = t[2]
            when = _when(day, prep, spoken)
            return _fail(NEED_TIME) if when is None else _remind(link.lower(), message, when)
    if (m := _NO_MESSAGE_RE.fullmatch(text)) and _when(*m.groups()) is not None:
        return _fail("What should I remind you about?")
    return _fail(NEED_TIME) if _NO_TIME_RE.fullmatch(text) else None


def match(text, cfg):
    text = normalize(text)
    if len(text) > 400:   # not a spoken command, and slow to scan
        return None
    if m := _LIST_RE.fullmatch(text):
        return _list(_kinds(next(filter(None, m.groups()), "timer")))
    if m := _CANCEL_ALL_RE.fullmatch(text):
        return _cancel_all(_kinds(m[1]))
    if m := _CANCEL_ONE_RE.fullmatch(text):
        return _cancel_one(m[2].lower(), " ".join(filter(None, (m[1], m[3]))))
    return _match_timer(text) or _match_reminder(text)


# --- delivery ----------------------------------------------------------------------

def _announcement(item, started):
    at, due, text = now(), item["due"], item["text"]
    timer = item["kind"] == "timer"
    if due < started or at - due > LATE_S:
        what = f"your {_timer_name(item)} ended" if timer else f"{text}, due"
        return f"You missed this while I was away: {what} at {say_time(due, at)}."
    return f"Your {_timer_name(item)} is done." if timer else f"Reminder: {text}."


async def watch(notify):
    """Run forever, awaiting notify(message) once for each item as it comes due.

    An item leaves storage only after notify returns. If notify raises, that
    item is retried every RETRY_S and the others carry on.
    """
    started, delivered, retry_at = now(), set(), {}
    while True:
        for item in load():
            key = item["id"]
            if item["due"] > now() or retry_at.get(key, 0) > time.monotonic():
                continue
            if all(i["id"] != key for i in load()):
                continue   # cancelled while an earlier item was being announced
            try:
                if key not in delivered:
                    await notify(_announcement(item, started))
                    delivered.add(key)
                _save([i for i in load() if i["id"] != key])
            except (Exception, asyncio.CancelledError) as exc:
                # Interrupted speech can surface here as CancelledError; only
                # stop when it is this task that is being cancelled.
                if (isinstance(exc, asyncio.CancelledError)
                        and asyncio.current_task().cancelling()):
                    raise
                retry_at[key] = time.monotonic() + RETRY_S
                print(f"reminder not delivered: {type(exc).__name__}: {exc}", flush=True)
        await asyncio.sleep(POLL_S)
