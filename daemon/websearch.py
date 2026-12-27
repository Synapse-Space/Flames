"""Open a web search in the default browser."""
import asyncio
import re
from urllib.parse import quote_plus

from commands import Command, CommandError, normalize

_ENGINE = r"(?:google|the web|the internet|online)"
_EXPLICIT_RE = re.compile(
    rf"search (?:on )?{_ENGINE} for (?P<a>.+)"
    rf"|(?:search|look up)(?: for)? (?P<b>.+) on (?:google|the web|the internet)"
    rf"|(?:search|look up)(?: for)? (?P<c>.+) online"
    rf"|look (?P<d>.+) up (?:online|on (?:google|the web|the internet))", re.I)
_SEARCH_RE = re.compile(r"search for (.+)", re.I)
_GOOGLE_RE = re.compile(r"google (.+)", re.I)

# "search for my keys", "search for the config file", "search for meaning is hard"
_NOT_SEARCH_RE = re.compile(
    r"(?:my|our|your|his|her|their)\b.*"
    r"|.*\b(?:in|on|through|inside) (?:my|our|this|that|these|the) .*"
    r"|(?:the|a|an|this|that|all) .*\b(?:files?|folders?|director(?:y|ies)|functions?)"
    r"|(?!(?:what|who|how|why|where|when|which|is|are)\b).* (?:is|was|are|were) .*", re.I)
# "google is a company", "google chrome"
_NOT_GOOGLE_RE = re.compile(
    r"(?:is|was|are|were|has|had|have|can|could|will|would|should|does|did|just"
    r"|says?|said|announced|released|made|makes|owns|bought|and|or)\b.*"
    r"|(?:chrome|maps|drive|docs|sheets|slides|calendar|meet|photos|translate|earth)", re.I)
_PRONOUN_RE = re.compile(r"(?:it|this|that|them|these|those|something|stuff)", re.I)

_OPENING = set()   # keeps the reaping tasks alive


async def _open(query, cfg):
    url = cfg.search.url.replace("{query}", quote_plus(query))
    devnull = asyncio.subprocess.DEVNULL
    try:
        proc = await asyncio.create_subprocess_exec(
            "xdg-open", url, stdin=devnull, stdout=devnull, stderr=devnull,
            start_new_session=True)
    except OSError:
        raise CommandError("I couldn't open the browser.") from None
    # xdg-open may live as long as the browser, so reap it in the background
    # and only wait long enough to catch an immediate failure.
    task = asyncio.ensure_future(proc.wait())
    _OPENING.add(task)
    task.add_done_callback(_OPENING.discard)
    await asyncio.wait({task}, timeout=0.5)
    if task.done() and task.result() != 0:
        raise CommandError("I couldn't open the browser.")
    return f"Searching for {query}."


def match(text, cfg):
    text = normalize(text)
    if m := _EXPLICIT_RE.fullmatch(text):
        query = next(filter(None, m.groups()))
    elif (m := _SEARCH_RE.fullmatch(text)) and not _NOT_SEARCH_RE.fullmatch(m[1]):
        query = m[1]
    elif (m := _GOOGLE_RE.fullmatch(text)) and not _NOT_GOOGLE_RE.fullmatch(m[1]):
        query = m[1]
    else:
        return None
    query = query.strip(" .,!?\"'")
    if not query or _PRONOUN_RE.fullmatch(query):
        return None
    return Command(lambda: _open(query, cfg))
