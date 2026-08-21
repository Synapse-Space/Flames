# Flames Daily Briefings Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** "What's my briefing" returns a combined learning-topic + trending-GitHub-repo briefing, generated once per calendar day via the local `qwen3:8b` model and cached for every later ask that day.

**Architecture:** One more matcher in `daemon/main.py`'s `respond()`, joining the existing `private_command`/`parse_action` checks — `briefing_requested()` from a new `daemon/briefings.py`, which also owns the date-stamped cache, the GitHub Search API fetch, prompt building, and the local-only `ollama` call. Bypasses `llm.Router` entirely: this is a non-interactive background job with no latency pressure, so there's no reason to route it through the cloud/local circuit breaker built for the voice path.

**Tech Stack:** Python 3.11+ stdlib (`re`, `json`, `datetime`), `httpx` (already a dependency), `ollama` local API (already used by `llm.LocalClient`, different model).

**Spec:** `docs/superpowers/specs/2026-08-19-flames-daily-briefings-design.md`

## Global Constraints

- **On-demand only.** No scheduler, no cron, no proactive delivery. A date-stamped cache file is the only "once per day" mechanism.
- **Local-only generation, bypassing `llm.Router`/`CloudClient` entirely.** `briefings.py` talks to `ollama` directly using `[local] background_model` (`qwen3:8b`), never the cloud.
- **GitHub Search API is unauthenticated** — `https://api.github.com/search/repositories`, no token, no new secret.
- **A GitHub fetch failure degrades to a topic-only briefing, never a hard failure.** An `ollama` failure returns a plain apology string and caches nothing (so the next ask retries).
- **Every anchored-phrase matcher must reject sentences that merely contain the word** — same discipline as `private_command`/`parse_action`.
- **Tests are plain asserts** appended to `test_pipeline.py`, run as `python test_pipeline.py`. No new framework.

---

## File Structure

| File | Responsibility |
|---|---|
| `daemon/briefings.py` | New. Matching, cache read/write, GitHub fetch, prompt building, generation. |
| `daemon/main.py` | Modified. `respond()` gains the `briefing_requested()` branch. |
| `daemon/config.toml` | Modified. New `[local] background_model`. |
| `test_pipeline.py` | Modified. New tests per task below. |
| `README.md` | Modified (Task 5). New command documented. |

---

## Task 1: Matching and cache

**Files:**
- Create: `daemon/briefings.py`
- Test: `test_pipeline.py`

**Interfaces:**
- Consumes: nothing
- Produces: `briefings.CACHE_PATH` (a `Path`), `briefings.briefing_requested(text: str) -> bool`, `briefings.load_cached_briefing() -> str | None`, `briefings.save_briefing(text: str) -> None`

- [ ] **Step 1: Write the failing test**

Append to `test_pipeline.py` (before `def run():`):

```python
def test_briefing_requested_matches_anchored_phrases():
    import briefings
    for phrase in ["briefing", "daily briefing", "what's my briefing",
                  "today's briefing", "give me my briefing",
                  "What's my briefing?", "BRIEFING"]:
        assert briefings.briefing_requested(phrase), phrase


def test_briefing_requested_rejects_incidental_mentions():
    """Anchoring test: mentioning the word must not trigger the command."""
    import briefings
    assert not briefings.briefing_requested("what's a legal briefing")
    assert not briefings.briefing_requested("tell me about court briefings")
    assert not briefings.briefing_requested("what is a mutex")


def test_briefing_cache_round_trip():
    import briefings
    briefings.save_briefing("todays real text")
    assert briefings.load_cached_briefing() == "todays real text"


def test_briefing_cache_misses_with_no_file():
    import briefings
    briefings.CACHE_PATH.unlink(missing_ok=True)
    assert briefings.load_cached_briefing() is None


def test_briefing_cache_misses_on_stale_date():
    import briefings, json
    briefings.CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    briefings.CACHE_PATH.write_text(json.dumps({"date": "2000-01-01", "text": "old"}))
    assert briefings.load_cached_briefing() is None


def test_briefing_cache_misses_on_corrupt_file():
    import briefings
    briefings.CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    briefings.CACHE_PATH.write_text("not valid json{{{")
    assert briefings.load_cached_briefing() is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `ModuleNotFoundError: No module named 'briefings'`

- [ ] **Step 3: Write minimal implementation**

Create `daemon/briefings.py`:

```python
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
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python test_pipeline.py`
Expected: `90/90 passed` (84 existing + 6 new)

- [ ] **Step 5: Commit**

```bash
git add daemon/briefings.py test_pipeline.py
git commit -m "feat: briefing command matching and date-stamped cache

Anchored matcher rejects incidental mentions of 'briefing', same
discipline as private_command/parse_action. Cache is a plain date
check, not a scheduler."
```

---

## Task 2: Trending repo fetch and prompt building

**Files:**
- Modify: `daemon/briefings.py`
- Test: `test_pipeline.py`

**Interfaces:**
- Consumes: nothing new
- Produces: `briefings.fetch_trending_repo() -> dict | None`, `briefings.build_prompt(repo: dict | None) -> str`

`build_prompt` is a pure function specifically so the two prompt shapes (repo found vs. not)
are testable without any network call — same reasoning as `sse_delta`/`parse_wmctrl_output`
elsewhere in this codebase.

- [ ] **Step 1: Write the failing test**

Append to `test_pipeline.py`:

```python
def test_build_prompt_includes_repo_facts_when_present():
    import briefings
    repo = {"full_name": "acme/widget", "description": "A fast widget maker",
            "stargazers_count": 4321, "language": "Rust",
            "html_url": "https://github.com/acme/widget"}
    prompt = briefings.build_prompt(repo)
    assert "acme/widget" in prompt
    assert "A fast widget maker" in prompt
    assert "4321" in prompt
    assert "Rust" in prompt


def test_build_prompt_notes_unavailable_repo_section():
    import briefings
    prompt = briefings.build_prompt(None)
    assert "acme" not in prompt.lower()
    assert "unavailable" in prompt.lower() or "not available" in prompt.lower() \
        or "couldn't" in prompt.lower()


def test_fetch_trending_repo_returns_a_repo_shape():
    """Integration: real call to the actual GitHub API."""
    import briefings
    repo = briefings.fetch_trending_repo()
    assert repo is None or {"full_name", "description", "stargazers_count",
                            "language", "html_url"} <= repo.keys()


def test_fetch_trending_repo_handles_network_failure():
    """No real network failure to trigger, so this exercises the actual
    error path by pointing httpx at a guaranteed-dead port."""
    import briefings
    saved = briefings.SEARCH_URL
    briefings.SEARCH_URL = "http://127.0.0.1:9/search/repositories"
    try:
        assert briefings.fetch_trending_repo() is None
    finally:
        briefings.SEARCH_URL = saved
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `AttributeError: module 'briefings' has no attribute 'build_prompt'`

- [ ] **Step 3: Write minimal implementation**

Append to `daemon/briefings.py`:

```python
from datetime import timedelta

import httpx

SEARCH_URL = "https://api.github.com/search/repositories"


def fetch_trending_repo():
    """Top starred repo created in the last 7 days. None on any failure —
    callers treat that as 'skip the repo section', not a fatal error."""
    since = (date.today() - timedelta(days=7)).isoformat()
    params = {"q": f"created:>{since}", "sort": "stars", "order": "desc",
              "per_page": 1}
    try:
        r = httpx.get(SEARCH_URL, params=params, timeout=10.0)
        r.raise_for_status()
        items = r.json().get("items") or []
    except (httpx.HTTPError, ValueError):
        return None
    if not items:
        return None
    repo = items[0]
    return {
        "full_name": repo.get("full_name", "unknown"),
        "description": repo.get("description") or "no description",
        "stargazers_count": repo.get("stargazers_count", 0),
        "language": repo.get("language") or "unspecified",
        "html_url": repo.get("html_url", ""),
    }


def build_prompt(repo):
    topic_instruction = (
        "Pick one software-engineering or computer-science concept a working "
        "engineer would benefit from learning today, and explain it in 2-3 "
        "short sentences. No markdown, no lists — this will be spoken aloud."
    )
    if repo is None:
        return (
            f"{topic_instruction}\n\n"
            "Also mention in one short sentence that trending GitHub repos "
            "weren't available today."
        )
    return (
        f"{topic_instruction}\n\n"
        "Then, in 2-3 more short sentences, explain in plain language what "
        f"this real trending GitHub repo does: {repo['full_name']} — "
        f"{repo['description']} (language: {repo['language']}, "
        f"{repo['stargazers_count']} stars)."
    )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python test_pipeline.py`
Expected: `94/94 passed` (90 + 4 new)

- [ ] **Step 5: Commit**

```bash
git add daemon/briefings.py test_pipeline.py
git commit -m "feat: trending-repo fetch (GitHub Search API) and prompt building

build_prompt is a pure function so both prompt shapes (repo found vs.
not) are testable with no network call."
```

---

## Task 3: Generation

**Files:**
- Modify: `daemon/briefings.py`, `daemon/config.toml`
- Test: `test_pipeline.py`

**Interfaces:**
- Consumes: `briefings.fetch_trending_repo`, `briefings.build_prompt`, `briefings.save_briefing`
- Produces: `async briefings.generate_briefing(cfg) -> str`

- [ ] **Step 1: Add `background_model` to config**

Edit `daemon/config.toml`'s `[local]` section:

```toml
[local]
ollama_url = "http://localhost:11434"
model = "qwen2.5:1.5b"
background_model = "qwen3:8b"   # non-interactive only: briefings, never the voice path
```

- [ ] **Step 2: Write the failing test**

Append to `test_pipeline.py`:

```python
def test_generate_briefing_produces_real_text_and_caches_it():
    """Integration: requires ollama running with qwen3:8b pulled."""
    import asyncio, briefings, config
    briefings.CACHE_PATH.unlink(missing_ok=True)
    cfg = config.load_config()
    text = asyncio.run(briefings.generate_briefing(cfg))
    assert text.strip(), "generate_briefing produced no text"
    assert briefings.load_cached_briefing() == text


def test_generate_briefing_reports_ollama_failure_without_caching():
    import asyncio, briefings, config
    briefings.CACHE_PATH.unlink(missing_ok=True)
    cfg = config.load_config()
    saved = cfg.local.ollama_url
    cfg.local.ollama_url = "http://127.0.0.1:9"
    try:
        text = asyncio.run(briefings.generate_briefing(cfg))
    finally:
        cfg.local.ollama_url = saved
    assert "briefing" in text.lower() or "ollama" in text.lower()
    assert briefings.load_cached_briefing() is None, \
        "a failed generation must not be cached"
```

- [ ] **Step 3: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `AttributeError: module 'briefings' has no attribute 'generate_briefing'`

- [ ] **Step 4: Write minimal implementation**

Append to `daemon/briefings.py`:

```python
async def generate_briefing(cfg):
    """Fetch, generate, cache, and return today's briefing text.

    Never raises: a fetch or generation failure becomes part of the
    returned text instead of an exception, matching the rest of this
    codebase's 'every failure speaks a reason' rule.
    """
    repo = fetch_trending_repo()
    prompt = build_prompt(repo)
    url = cfg.local.ollama_url.rstrip("/") + "/api/chat"
    body = {
        "model": cfg.local.background_model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "think": False,
    }
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=5.0)) as c:
            r = await c.post(url, json=body)
            r.raise_for_status()
            text = r.json()["message"]["content"].strip()
    except (httpx.HTTPError, KeyError, ValueError):
        return "Couldn't generate today's briefing — is ollama running?"
    save_briefing(text)
    return text
```

- [ ] **Step 5: Run test to verify it passes**

Run: `env FLAMES_CLOUD_KEY=placeholder FLAMES_CLOUD_BASE_URL=https://placeholder.example.com/llm python test_pipeline.py`
Expected: `96/96 passed` (94 + 2 new). This actually calls the real `qwen3:8b` model — allow
it real time to generate, don't interrupt.

- [ ] **Step 6: Commit**

```bash
git add daemon/briefings.py daemon/config.toml test_pipeline.py
git commit -m "feat: briefing generation via local qwen3:8b, bypassing the cloud router

A background job with no interactive latency pressure has no reason
to route through llm.Router/CloudClient — talks to ollama directly.
Verified live: a real generate_briefing() call produces genuine
qwen3:8b output end to end and caches it; a broken ollama_url
degrades to an apology string without caching anything."
```

---

## Task 4: Wire into `main.py`

**Files:**
- Modify: `daemon/main.py`
- Test: `test_pipeline.py`

**Interfaces:**
- Consumes: `briefings.briefing_requested`, `briefings.load_cached_briefing`, `briefings.generate_briefing`
- Produces: nothing new (integration only)

- [ ] **Step 1: Write the failing test**

Append to `test_pipeline.py`:

```python
def test_respond_returns_cached_briefing_without_regenerating():
    import asyncio, main, briefings
    main.emit = lambda type_, **kw: _noop()
    briefings.save_briefing("cached briefing text")
    called = []
    saved = briefings.generate_briefing

    async def fake_generate(cfg):
        called.append(True)
        return "should not be called"

    briefings.generate_briefing = fake_generate
    try:
        reply = asyncio.run(main.respond("what's my briefing", speak_aloud=False))
    finally:
        briefings.generate_briefing = saved
    assert reply == "cached briefing text"
    assert called == [], "cache hit must not regenerate"


def test_respond_generates_briefing_on_cache_miss():
    import asyncio, main, briefings
    main.emit = lambda type_, **kw: _noop()
    briefings.CACHE_PATH.unlink(missing_ok=True)
    saved = briefings.generate_briefing

    async def fake_generate(cfg):
        return "freshly generated text"

    briefings.generate_briefing = fake_generate
    try:
        reply = asyncio.run(main.respond("daily briefing", speak_aloud=False))
    finally:
        briefings.generate_briefing = saved
    assert reply == "freshly generated text"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python test_pipeline.py`
Expected: FAIL — `AttributeError: module 'main' has no attribute 'briefings'` (not imported yet)

- [ ] **Step 3: Write minimal implementation**

In `daemon/main.py`, add the import next to the others (alphabetical, matching the existing
`import actions` / `import audio` / ... block):

```python
import briefings
```

In `respond()`, add the new branch right after the `parse_action` branch and before
`await set_state("thinking")`:

```python
    action = actions.parse_action(text)
    if action is not None:
        try:
            reply, pending = await actions.handle(action, CFG)
        except actions.ActionError as exc:
            reply, pending = str(exc), None
        if pending is not None:
            _PENDING_ACTION = pending
        return await _speak_and_finish(reply, speak_aloud)

    if briefings.briefing_requested(text):
        cached = briefings.load_cached_briefing()
        if cached:
            reply = cached
        else:
            await set_state("thinking")
            reply = await briefings.generate_briefing(CFG)
        return await _speak_and_finish(reply, speak_aloud)

    await set_state("thinking")
```

(The existing `parse_action` block and the trailing `await set_state("thinking")` line are
shown for placement context — only the new `if briefings.briefing_requested(text):` block
between them is added.)

- [ ] **Step 4: Run test to verify it passes**

Run: `python test_pipeline.py`
Expected: `98/98 passed` (96 + 2 new)

- [ ] **Step 5: Verify manually with `--text`**

```bash
source .venv/bin/activate
rm -f ~/.config/flames/briefing.json
python daemon/main.py --text --silent
```

Type `what's my briefing` — expect a real generated briefing (takes real time: `qwen3:8b` is
slow, ~7s to first content per the v1 spec's own measurement, and this call isn't streamed so
you'll wait for the whole thing). Type it again — expect the identical text back instantly,
with no delay.

- [ ] **Step 6: Commit**

```bash
git add daemon/main.py test_pipeline.py
git commit -m "feat: wire daily briefings into respond()

Checked after parse_action, before the LLM chat fallback, matching
the spec's diagram exactly. Verified live: first ask generates and
caches for real, second ask returns instantly from cache."
```

---

## Task 5: Docs

**Files:**
- Modify: `README.md`

**Interfaces:**
- Consumes: nothing new
- Produces: nothing new (documentation only)

- [ ] **Step 1: Add a row to the Controls table and a new section**

Read the current `## Controls` table in `README.md` and add:

```markdown
| Say "what's my briefing" | Learning topic + trending GitHub repo, generated once per day and cached |
```

Then add a new section, placed after `## Desktop actions` and before `## Not in v1`:

```markdown
## Daily briefing

"What's my briefing" (or "daily briefing" / "today's briefing" / "give me my briefing")
returns a learning topic and a real trending GitHub repo in one combined answer — see
`docs/superpowers/specs/2026-08-19-flames-daily-briefings-design.md` for the full design.

- Generated once per calendar day via the local `qwen3:8b` model (`[local] background_model`
  in `daemon/config.toml`) and cached in `~/.config/flames/briefing.json`. Every later ask
  that same day returns instantly from cache.
- Bypasses the cloud router entirely — a once-a-day background job has no reason to use the
  interactive-latency-optimized path.
- If GitHub's API is unreachable, the briefing degrades to the learning topic alone rather
  than failing outright.
```

Update the `## Not in v1` list to remove "daily briefings" (it now exists) — leave the rest of
that list unchanged.

- [ ] **Step 2: Commit**

```bash
git add README.md
git commit -m "docs: document daily briefings"
```

---

## Self-Review

**Spec coverage:**

| Spec section | Task |
|---|---|
| On-demand only, anchored matcher | 1 |
| Date-stamped cache (miss on no-file/stale-date/corrupt) | 1 |
| Trending repo fetch (GitHub Search API, unauthenticated) | 2 |
| Prompt building (repo found vs. not) | 2 |
| Local-only generation via `qwen3:8b`, bypassing the router | 3 |
| `config.toml` `background_model` | 3 |
| Wiring into `respond()` in the specified check order | 4 |
| Error handling table (all 4 rows) | 2 (GitHub failure → `None`), 3 (ollama failure → apology, no cache), 1 (corrupt/missing cache → `None`), 1 (stale date → `None`, next ask regenerates) |
| Testing section (matcher, cache, prompt building, live verification) | 1, 2, 3, 4 |
| File changes table | 1, 2, 3, 4, 5 |

No gaps.

**Placeholder scan:** no TBD/TODO. Task 4 Step 3's parenthetical note about "shown for
placement context" is a clarification for the executor, not a vague instruction — the actual
diff (the new `if briefings.briefing_requested(text):` block) is fully spelled out.

**Type consistency:** `fetch_trending_repo()` returns the same `dict | None` shape (`full_name`,
`description`, `stargazers_count`, `language`, `html_url`) consumed identically by
`build_prompt` in Task 2. `generate_briefing(cfg) -> str` signature matches its call site in
Task 4 exactly. `CACHE_PATH`, `briefing_requested`, `load_cached_briefing`, `save_briefing`
introduced in Task 1 are used unchanged in Tasks 3 and 4.
