# Flames — Daily Briefings

**Date:** 2026-08-19
**Scope:** Slice C from the original v1 design's deferred list — "learning topic of the day"
and "trending GitHub repo explainer," delivered as one combined, on-demand briefing.
**Out of scope:** any scheduler, cron job, or proactive/unprompted delivery; multiple topics
per day; per-topic history; authenticated GitHub access.

## Goal

"What's my briefing" (or a close variant) returns one combined answer: a software-
engineering/CS concept worth learning today, and a real trending GitHub repo with a plain-
language explanation of what it does. Generated once per calendar day and cached; every
later ask that same day returns instantly with no network or LLM call.

Success criteria:

1. First ask of the day: fetches a real trending repo, generates the full briefing via the
   local `qwen3:8b` model, caches it, speaks/returns it.
2. Every subsequent ask that same day: returns the cached text immediately.
3. A GitHub API failure degrades to a topic-only briefing rather than failing outright.
4. None of this touches the cloud router — background generation is local-only by design,
   since there is no interactive latency pressure on a once-a-day job.
5. A new calendar day invalidates the cache; the next ask regenerates.

## Why on-demand, not scheduled

No scheduler or day-boundary concept exists anywhere in Flames today (the daemon's state
machine only knows idle/listening/thinking/speaking/error). Adding one for a single feature
would be new always-on infrastructure for a feature that doesn't need to be ambient — you ask,
you get it, same as every other command. The date-stamped cache gives the "once per day"
property without any timer existing anywhere.

## Why local-only, bypassing the cloud router

The original v1 design's whole rationale for having a local fallback model at all was
"physics forces a two-tier split" — `qwen3:8b` measured at 4.6 tok/s is unusable on the
interactive voice path (~7s to first sentence) but that constraint only exists because a human
is waiting in real time. A once-a-day background generation has no one waiting; the 8B model's
better quality is free to use here with no latency trade-off. Routing it through
`llm.Router`/`CloudClient` would add cloud dependency and cost to a job that has no reason to
need it, so `briefings.py` talks to `ollama` directly.

## Architecture

One more matcher ahead of the LLM chat fallback, joining the two already there:

```
transcript
  -> pending confirmation? (actions.py)
  -> private_command()?    (llm.py)
  -> parse_action()?       (actions.py)
  -> briefing_requested()? (briefings.py)   <-- new
  -> LLM chat (unchanged)
```

`daemon/briefings.py` owns matching, fetching, generating, and caching — one file, mirroring
how `actions.py` owns its whole vertical slice.

## Components

**Matching** — `briefing_requested(text) -> bool`, anchored phrases: "briefing",
"daily briefing", "what's my briefing", "today's briefing", "give me my briefing". Same
anchoring discipline as `private_command`/`parse_action` — a sentence that merely contains
the word "briefing" incidentally must not match.

**Cache** — `~/.config/flames/briefing.json`: `{"date": "YYYY-MM-DD", "text": "..."}`.
`load_cached_briefing() -> str | None` returns the text only if `date` equals today;
`save_briefing(text)` writes today's date and the text. Plain `date.today()` comparison, no
scheduler, no timer.

**Trending repo** — `fetch_trending_repo() -> dict | None`:
`GET https://api.github.com/search/repositories?q=created:>{7 days ago}&sort=stars&order=desc`,
unauthenticated. Returns the top result's `{name, full_name, description, stargazers_count,
language, html_url}`, or `None` on any failure (network error, non-200, empty results) —
callers treat `None` as "skip the repo section," not as a fatal error.

**Generation** — `generate_briefing(cfg) -> str`:
1. Calls `fetch_trending_repo()`.
2. Builds one prompt: the real repo facts (if fetched) plus an instruction to pick one
   software-engineering/CS concept and explain it in 2-3 sentences, and to explain the given
   repo in plain language in 2-3 more — both in one response, spoken-aloud style (no
   markdown/lists, matching the daemon's existing system prompt convention). If no repo was
   fetched, the prompt asks for the topic section only, plus one line noting trending repos
   weren't available today.
3. One non-streaming `ollama` call (`stream: false`) against `cfg.local.background_model`
   (`qwen3:8b`) — no chunking needed, since the daemon speaks the complete cached text through
   the existing TTS pipeline exactly like any other reply, not word-by-word during generation.
4. Caches the result via `save_briefing`, returns the text.

**`config.toml` addition:**

```toml
[local]
model = "qwen2.5:1.5b"
background_model = "qwen3:8b"   # non-interactive only: briefings, never the voice path
```

## Wiring into `main.py`

`respond()` gains one more branch, in the same position/style as the existing
`private_command`/`parse_action` branches. Checked in this order: `private_command`, then
`parse_action`, then `briefing_requested`, then the LLM chat fallback — matching the
Architecture diagram above:

```python
if briefings.briefing_requested(text):
    cached = briefings.load_cached_briefing()
    if cached:
        reply = cached
    else:
        await set_state("thinking")
        reply = await briefings.generate_briefing(CFG)
    return await _speak_and_finish(reply, speak_aloud)
```

`generate_briefing` never raises — internal failures degrade the content, per the Error
Handling table below, so there is no `except` needed at this call site (consistent: only
`actions.ActionError` needs catching in `respond()` today, because only actions has a
raise-on-failure contract; briefings' contract is "always returns a string").

## Error handling

| Failure | Behaviour |
|---|---|
| GitHub API unreachable / rate-limited / empty results | `fetch_trending_repo()` returns `None`; briefing generates topic-only, with one line noting the repo section was unavailable |
| `ollama` unreachable | `generate_briefing` catches the transport error and returns a plain "couldn't generate today's briefing — is ollama running?" string; nothing is cached, so the next ask retries fresh |
| Cache file missing or corrupt JSON | `load_cached_briefing` returns `None` (treated identically to "no cache yet"), never raises |
| A new calendar day | `load_cached_briefing`'s date check naturally misses; regenerates on next ask |

## Testing

Extends `test_pipeline.py`, no new framework:

1. **Matcher**: the five anchored phrases match; a sentence merely containing "briefing" does
   not (mirrors the existing false-positive discipline for `private_command`/`parse_action`).
2. **Cache**: `load_cached_briefing` returns `None` with no file, `None` with a stale date,
   the text with today's date; `save_briefing` round-trips correctly.
3. **Prompt building**: given a repo dict vs. `None`, the constructed prompt contains the
   repo facts in the first case and the "unavailable" framing in the second — a pure function,
   no network.
4. **Live verification** (manual, same as every other external-dependency piece so far):
   one real `fetch_trending_repo()` call against the actual GitHub API, and one real
   `generate_briefing()` call producing genuine `qwen3:8b` output end to end.

## File changes

| File | Change |
|---|---|
| `daemon/briefings.py` | New. Matching, cache, GitHub fetch, prompt building, generation. |
| `daemon/main.py` | `respond()` gains the `briefing_requested()` branch. |
| `daemon/config.toml` | New `[local] background_model`. |
| `test_pipeline.py` | New tests per the Testing section above. |

## Deliberate omissions

| Omitted | Add when |
|---|---|
| Scheduled/proactive delivery (cron, "greets you on first activation") | Explicitly rejected in brainstorming — no scheduler concept exists in Flames and this feature doesn't need one |
| Multiple topics or repos per briefing | If one combined briefing feels too thin in daily use |
| Authenticated GitHub access | If the unauthenticated 60/hr rate limit ever actually binds (it won't, at once a day) |
| Per-day briefing history/archive | If you want to look back at past briefings later |
