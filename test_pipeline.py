"""Flames test suite. Plain asserts, no framework. Run: python test_pipeline.py"""
import sys, traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "daemon"))


def test_config_loads_with_dotted_access():
    import config
    cfg = config.load_config()
    assert cfg.cloud.base_url_env == "FLAMES_CLOUD_BASE_URL"
    assert cfg.local.model == "qwen2.5:1.5b"
    assert cfg.audio.silence_ms == 1200
    assert isinstance(cfg.tts.min_chunk_chars, int)


def test_config_holds_no_secret():
    import config
    cfg = config.load_config()
    assert cfg.cloud.api_key_env == "FLAMES_CLOUD_KEY"
    assert not hasattr(cfg.cloud, "api_key"), "config.toml must never hold a key"
    assert cfg.cloud.base_url_env == "FLAMES_CLOUD_BASE_URL"
    assert not hasattr(cfg.cloud, "base_url"), "config.toml must never hold the raw URL"


def test_state_roundtrip():
    import config
    config.save_state({"x": 42, "y": 7, "private_mode": True})
    assert config.load_state()["x"] == 42
    assert config.load_state()["private_mode"] is True


def test_sse_delta_extracts_content():
    import llm
    line = 'data: {"choices":[{"delta":{"content":"Hello"}}]}'
    assert llm.sse_delta(line) == "Hello"


def test_sse_delta_recognises_done():
    import llm
    assert llm.sse_delta("data: [DONE]") is llm.DONE
    assert llm.sse_delta("data:[DONE]") is llm.DONE


def test_sse_delta_ignores_noise():
    import llm
    assert llm.sse_delta("") is None                      # keepalive blank
    assert llm.sse_delta("   ") is None
    assert llm.sse_delta(": ping") is None                # comment
    assert llm.sse_delta("event: message") is None        # non-data field
    assert llm.sse_delta("data: not json") is None        # malformed
    assert llm.sse_delta('data: {"choices":[]}') is None  # empty choices
    assert llm.sse_delta('data: {}') is None


def test_sse_delta_ignores_role_only_and_empty_deltas():
    import llm
    assert llm.sse_delta('data: {"choices":[{"delta":{"role":"assistant"}}]}') is None
    assert llm.sse_delta('data: {"choices":[{"delta":{"content":""}}]}') is None


def test_sse_delta_preserves_whitespace_content():
    import llm
    # A delta that is a single space is real content, not noise.
    assert llm.sse_delta('data: {"choices":[{"delta":{"content":" "}}]}') == " "


def test_guard_first_token_passes_through():
    import asyncio, llm

    async def gen():
        for c in ["a", "b", "c"]:
            yield c

    async def go():
        return [x async for x in llm.guard_first_token(gen(), 1.0)]

    assert asyncio.run(go()) == ["a", "b", "c"]


def test_guard_first_token_times_out_before_first_chunk():
    import asyncio, llm

    async def slow():
        await asyncio.sleep(5)
        yield "too late"

    async def go():
        return [x async for x in llm.guard_first_token(slow(), 0.05)]

    try:
        asyncio.run(go())
    except asyncio.TimeoutError:
        return
    assert False, "expected TimeoutError"


def test_guard_first_token_does_not_time_out_slow_tail():
    """Only the FIRST token is deadlined; a slow second token must not abort."""
    import asyncio, llm

    async def slow_tail():
        yield "fast"
        await asyncio.sleep(0.2)
        yield "slow"

    async def go():
        return [x async for x in llm.guard_first_token(slow_tail(), 0.05)]

    assert asyncio.run(go()) == ["fast", "slow"]


def test_cloud_client_requires_credential():
    import os, llm, config
    cfg = config.load_config()
    saved = os.environ.pop(cfg.cloud.api_key_env, None)
    try:
        try:
            llm.CloudClient(cfg)
        except llm.CloudAuthError:
            return
        assert False, "expected CloudAuthError when env var is absent"
    finally:
        if saved is not None:
            os.environ[cfg.cloud.api_key_env] = saved


def test_cloud_client_requires_base_url():
    import os, llm, config
    cfg = config.load_config()
    os.environ.setdefault(cfg.cloud.api_key_env, "placeholder-for-this-test")
    saved = os.environ.pop(cfg.cloud.base_url_env, None)
    try:
        try:
            llm.CloudClient(cfg)
        except llm.CloudAuthError:
            return
        assert False, "expected CloudAuthError when base_url env var is absent"
    finally:
        if saved is not None:
            os.environ[cfg.cloud.base_url_env] = saved


def test_local_client_matches_cloud_interface():
    import inspect, llm, config
    cfg = config.load_config()
    local = llm.LocalClient(cfg)
    assert local.name == "local"
    assert inspect.isasyncgenfunction(local.stream)


def test_local_client_streams_from_ollama():
    """Integration: requires `ollama serve` and qwen2.5:1.5b pulled."""
    import asyncio, llm, config

    async def go():
        out = []
        async for d in llm.LocalClient(config.load_config()).stream(
                [{"role": "user", "content": "Say the single word: ready"}]):
            out.append(d)
        return "".join(out)

    text = asyncio.run(go())
    assert text.strip(), "local model produced no text"


def test_router_defaults_to_cloud():
    import llm, config
    r = llm.Router(config.load_config())
    r.set_private(False)
    assert r.choose(now=1000.0) == "cloud"


def test_router_private_mode_forces_local():
    import llm, config
    r = llm.Router(config.load_config())
    r.set_private(True)
    assert r.choose(now=1000.0) == "local"
    r.set_private(False)
    assert r.choose(now=1000.0) == "cloud"


def test_router_open_circuit_forces_local_then_recovers():
    import llm, config
    cfg = config.load_config()
    r = llm.Router(cfg)
    r.set_private(False)
    r.trip(now=1000.0)
    assert r.choose(now=1000.0) == "local"
    assert r.choose(now=1000.0 + cfg.cloud.circuit_open_s - 1) == "local"
    assert r.choose(now=1000.0 + cfg.cloud.circuit_open_s + 1) == "cloud"


def test_router_local_only_when_cloud_unavailable():
    """No credential means the router must never choose cloud."""
    import os, llm, config
    cfg = config.load_config()
    saved = os.environ.pop(cfg.cloud.api_key_env, None)
    try:
        r = llm.Router(cfg)
        r.set_private(False)
        assert r.choose(now=1000.0) == "local"
        assert r.client("local").name == "local"
    finally:
        if saved is not None:
            os.environ[cfg.cloud.api_key_env] = saved


def test_private_command_detection():
    import llm
    assert llm.private_command("go private") is True
    assert llm.private_command("Flames, private mode please") is True
    assert llm.private_command("go public") is False
    assert llm.private_command("public mode") is False
    assert llm.private_command("what is a private method in python") is None
    assert llm.private_command("explain public key crypto") is None


def test_forget_command_detection():
    import llm
    assert llm.forget_command("forget everything") is True
    assert llm.forget_command("Forget everything.") is True
    assert llm.forget_command("start fresh") is True
    assert llm.forget_command("new conversation") is True
    assert llm.forget_command("what did I just say") is False
    assert llm.forget_command("I forgot to forget my keys") is False
    assert llm.forget_command("what's a fresh start in life") is False


def test_respond_returns_text_and_emits_route():
    """Integration: exercises routing, streaming, and the reply accumulator."""
    import asyncio, main
    events = []
    main.emit = lambda type_, **kw: events.append((type_, kw)) or _noop()
    reply = asyncio.run(main.respond("Say the single word: ready", speak_aloud=False))
    assert reply.strip(), "respond() produced no text"
    assert any(t == "route" for t, _ in events), "no route event emitted"


def _noop():
    async def _n():
        return None
    return _n()


def test_respond_handles_private_command_without_llm():
    import asyncio, main
    main.emit = lambda type_, **kw: _noop()
    reply = asyncio.run(main.respond("go private", speak_aloud=False))
    assert "private" in reply.lower()
    assert main.ROUTER.private is True
    asyncio.run(main.respond("go public", speak_aloud=False))
    assert main.ROUTER.private is False


def test_chunker_splits_on_sentence_end():
    import tts
    c = tts.Chunker(min_chars=0)
    out = list(c.feed("One. Two! Three? "))
    assert out == ["One.", "Two!", "Three?"], out


def test_chunker_does_not_split_abbreviations():
    import tts
    c = tts.Chunker(min_chars=0)
    out = list(c.feed("Dr. Smith went home. Next."))
    assert out == ["Dr. Smith went home."], out
    assert c.flush() == "Next."


def test_chunker_does_not_split_decimals():
    import tts
    c = tts.Chunker(min_chars=0)
    assert list(c.feed("3.14 is pi.")) == []
    assert c.flush() == "3.14 is pi."


def test_chunker_does_not_split_ellipsis():
    import tts
    c = tts.Chunker(min_chars=0)
    out = list(c.feed("Wait... let me think. Done."))
    assert out == ["Wait... let me think."], out


def test_chunker_respects_min_chars():
    import tts
    c = tts.Chunker(min_chars=25)
    # "Hi." is far too short to speak on its own; it must accumulate.
    assert list(c.feed("Hi. ")) == []
    out = list(c.feed("That is a long enough sentence now. "))
    assert out == ["Hi. That is a long enough sentence now."], out


def test_chunker_handles_token_by_token_feeding():
    """Deltas arrive one token at a time, sometimes splitting mid-sentence."""
    import tts
    c = tts.Chunker(min_chars=0)
    got = []
    for tok in ["The", " cat", " sat", ".", " The", " end", "."]:
        got.extend(c.feed(tok))
    got.append(c.flush())
    assert got == ["The cat sat.", "The end."], got


def test_chunker_flush_is_idempotent_and_empties():
    import tts
    c = tts.Chunker(min_chars=0)
    list(c.feed("Leftover"))
    assert c.flush() == "Leftover"
    assert c.flush() == ""


def test_rms_of_silence_is_zero():
    import audio
    assert audio.rms_s16le(b"\x00" * 1024) == 0.0


def test_rms_of_full_scale_is_clamped_to_one():
    import audio, struct
    loud = struct.pack("<512h", *([32767, -32767] * 256))
    assert audio.rms_s16le(loud) == 1.0


def test_rms_is_monotonic_in_amplitude():
    import audio, struct
    quiet = struct.pack("<512h", *([1000, -1000] * 256))
    louder = struct.pack("<512h", *([4000, -4000] * 256))
    assert 0.0 < audio.rms_s16le(quiet) < audio.rms_s16le(louder) <= 1.0


def test_rms_ignores_dc_offset():
    """Regression: some mic hardware reports a constant bias even in
    silence (observed: ~3884/32768 on an AMD acp6x codec). A buffer that
    is a constant (zero-variance) signal must read as silent regardless
    of where that constant sits, or a biased mic can never detect
    silence at all."""
    import audio, struct
    biased_silence = struct.pack("<512h", *([3884] * 512))
    assert audio.rms_s16le(biased_silence) == 0.0

    # A small AC wiggle riding on top of a large bias must still read as
    # quiet, not loud — the bias must not swamp real signal detection.
    small_wiggle_on_bias = struct.pack(
        "<512h", *([3884 + (50 if i % 2 == 0 else -50) for i in range(512)]))
    assert audio.rms_s16le(small_wiggle_on_bias) < 0.1


def test_rms_handles_odd_length_and_empty_buffers():
    import audio
    assert audio.rms_s16le(b"") == 0.0
    assert audio.rms_s16le(b"\x01") == 0.0          # half a sample
    assert audio.rms_s16le(b"\x00\x00\x01") == 0.0  # trailing odd byte ignored


def test_voice_path_resolves_to_an_existing_model():
    import tts, config
    p = tts.voice_path(config.load_config())
    assert p.exists(), f"missing voice model at {p} (see Task 9 step 1)"


def test_speak_reports_nonzero_levels():
    """Integration: piper must produce audible PCM and metered levels."""
    import asyncio, tts, config
    levels = []

    async def on_level(v):
        levels.append(v)

    asyncio.run(tts.speak("Flames online.", config.load_config(), on_level))
    assert levels, "no level callbacks fired"
    assert max(levels) > 0.01, f"synthesis produced silence: max={max(levels)}"


def test_stop_speaking_is_safe_when_idle():
    import tts
    tts.stop_speaking()
    tts.stop_speaking()  # idempotent; must not raise


def test_espeak_fallback_produces_levels():
    """If piper is missing at runtime, espeak-ng must still speak."""
    import asyncio, tts, config
    levels = []

    async def on_level(v):
        levels.append(v)

    cfg = config.load_config()
    saved = tts.PIPER_BIN
    tts.PIPER_BIN = "definitely-not-a-real-binary"
    try:
        asyncio.run(tts.speak("Fallback check.", cfg, on_level))
    finally:
        tts.PIPER_BIN = saved
    assert levels and max(levels) > 0.0, "espeak fallback produced nothing"


def test_silence_detector_stops_after_trailing_silence():
    """Pure logic check on the detector, no microphone involved."""
    import audio
    d = audio.SilenceDetector(rms_threshold=0.02, silence_ms=300,
                              max_record_s=30, block_ms=100)
    assert d.update(0.001) is False   # leading silence: not started, keep waiting
    assert d.update(0.001) is False
    assert d.update(0.5) is False     # speech begins
    assert d.update(0.5) is False
    assert d.update(0.001) is False   # 100ms of silence
    assert d.update(0.001) is False   # 200ms
    assert d.update(0.001) is True    # 300ms -> done


def test_silence_detector_resets_on_resumed_speech():
    import audio
    d = audio.SilenceDetector(rms_threshold=0.02, silence_ms=200,
                              max_record_s=30, block_ms=100)
    d.update(0.5)
    d.update(0.001)
    d.update(0.5)                     # pause was a breath, not the end
    assert d.update(0.001) is False
    assert d.update(0.001) is True


def test_silence_detector_honours_max_duration():
    import audio
    d = audio.SilenceDetector(rms_threshold=0.02, silence_ms=10_000,
                              max_record_s=1, block_ms=100)
    results = [d.update(0.5) for _ in range(10)]
    assert results[-1] is True, "must stop at max_record_s even while speaking"


def test_record_captures_from_the_microphone():
    """Integration: speak or make noise for ~2s when this runs."""
    import asyncio, audio, config
    print("\n  >> make some noise for 2 seconds...")
    pcm = asyncio.run(audio.record(config.load_config(), lambda v: _noop()))
    assert len(pcm) > audio.CAPTURE_RATE, "captured under half a second of audio"


def test_record_stops_promptly_when_cancelled():
    """Regression: task.cancel() cannot preempt the blocking mic thread.

    A pre-set threading.Event must stop it within ~1 block (~100ms), not
    wait for silence detection or the 30s max_record_s cap."""
    import asyncio, threading, time, audio, config
    ev = threading.Event()
    ev.set()  # already cancelled before recording even starts
    t0 = time.monotonic()
    pcm = asyncio.run(audio.record(config.load_config(), lambda v: _noop(),
                                   cancel_event=ev))
    elapsed = time.monotonic() - t0
    assert elapsed < 2.0, f"cancel took {elapsed:.1f}s, expected well under 2s"


def test_transcribe_rejects_silence_without_hallucinating():
    import stt, config
    silence = b"\x00" * (16000 * 2)  # 1s of digital silence
    text = stt.transcribe(silence, config.load_config())
    assert text == "", f"silence transcribed as {text!r}"


def test_stt_round_trip_through_piper():
    """Synthesize speech, resample to 16k, transcribe it back."""
    import asyncio, subprocess, numpy as np, stt, tts, config
    cfg = config.load_config()
    raw = subprocess.run(
        [tts.PIPER_BIN, "-m", str(tts.voice_path(cfg)), "--output-raw"],
        input=b"hello world", capture_output=True, check=True).stdout
    # piper emits 22050Hz; faster-whisper needs 16000Hz.
    src = np.frombuffer(raw, dtype="<i2").astype(np.float32)
    idx = np.linspace(0, len(src) - 1, int(len(src) * 16000 / 22050))
    dst = np.interp(idx, np.arange(len(src)), src).astype("<i2").tobytes()
    text = stt.transcribe(dst, cfg).lower()
    assert "hello" in text, f"round trip failed: {text!r}"


def test_listen_once_ignores_empty_transcript():
    """Silence must never reach the LLM."""
    import asyncio, main, audio, stt

    called = []

    async def fake_record(cfg, on_level, cancel_event=None):
        return b"\x00" * (16000 * 2)

    async def fake_respond(text, speak_aloud=True):
        called.append(text)
        return "should not happen"

    saved = (audio.record, main.respond)
    audio.record, main.respond = fake_record, fake_respond
    try:
        asyncio.run(main.listen_once())
    finally:
        audio.record, main.respond = saved
    assert called == [], f"LLM was called with {called!r}"
    assert main.STATE == "idle"


def test_ws_client_messages_are_dispatched():
    import asyncio, main
    activated = []
    saved = main.listen_once

    async def fake_listen():
        activated.append(True)

    main.listen_once = fake_listen
    try:
        asyncio.run(main.handle_client_message({"type": "activate"}))
        asyncio.run(main.handle_client_message({"type": "move", "x": 11, "y": 22}))
        asyncio.run(main.handle_client_message({"type": "bogus"}))  # must not raise
    finally:
        main.listen_once = saved
    assert activated == [True]
    import config
    assert config.load_state()["x"] == 11


def test_ws_server_rejects_cross_origin_connections():
    """Regression: WS handshakes aren't subject to CORS, so a malicious web
    page open in the user's browser could otherwise connect and silently
    trigger the mic. Only file:// (the real overlay) and no-Origin clients
    (our own tooling) may connect; any http(s) page origin must be rejected."""
    import asyncio, websockets, main

    async def go():
        async with websockets.serve(main.ws_handler, "127.0.0.1", 0,
                                    origins=main.ALLOWED_WS_ORIGINS) as server:
            port = server.sockets[0].getsockname()[1]

            async with websockets.connect(f"ws://127.0.0.1:{port}") as ws:
                await ws.recv()  # legitimate no-origin client connects fine

            async with websockets.connect(
                    f"ws://127.0.0.1:{port}",
                    additional_headers={"Origin": "file://"}) as ws:
                await ws.recv()  # the real overlay's origin connects fine

            try:
                async with websockets.connect(
                        f"ws://127.0.0.1:{port}",
                        additional_headers={"Origin": "https://evil.example.com"}):
                    assert False, "malicious web-page origin must be rejected"
            except websockets.InvalidStatus as exc:
                assert exc.response.status_code == 403

    asyncio.run(go())


def test_cancel_stops_speech_and_returns_to_idle():
    import asyncio, main
    asyncio.run(main.set_state("speaking"))
    asyncio.run(main.handle_client_message({"type": "cancel"}))
    assert main.STATE == "idle"


def test_hotkey_from_idle_starts_listening():
    import asyncio, main
    calls = []
    saved = main.listen_once

    async def fake_listen():
        calls.append("listen")

    main.listen_once = fake_listen
    try:
        asyncio.run(main.set_state("idle"))
        asyncio.run(main.on_hotkey())
        asyncio.run(asyncio.sleep(0))       # let the task start
    finally:
        main.listen_once = saved
    assert calls == ["listen"], calls


def test_hotkey_while_listening_cancels():
    import asyncio, main
    asyncio.run(main.set_state("listening"))
    asyncio.run(main.on_hotkey())
    assert main.STATE == "idle"


def test_hotkey_while_speaking_barges_in():
    """Barge-in: stop the audio and immediately reopen the microphone."""
    import asyncio, main
    calls = []
    saved = main.listen_once

    async def fake_listen():
        calls.append("listen")

    main.listen_once = fake_listen
    try:
        asyncio.run(main.set_state("speaking"))
        asyncio.run(main.on_hotkey())
        asyncio.run(asyncio.sleep(0))
    finally:
        main.listen_once = saved
    assert calls == ["listen"], "barge-in must reopen the mic, not just stop audio"


def test_parse_action_open():
    import actions
    a = actions.parse_action("open firefox")
    assert a == actions.Action(kind="open", target="firefox")


def test_parse_action_close():
    import actions
    a = actions.parse_action("close spotify")
    assert a == actions.Action(kind="close", target="spotify")


def test_parse_action_lock():
    import actions
    assert actions.parse_action("lock the screen") == actions.Action(kind="lock")
    assert actions.parse_action("lock screen") == actions.Action(kind="lock")
    assert actions.parse_action("lock") == actions.Action(kind="lock")


def test_parse_action_is_case_insensitive():
    import actions
    assert actions.parse_action("OPEN Firefox") == actions.Action(kind="open", target="Firefox")


def test_parse_action_rejects_sentences_that_merely_contain_the_words():
    """Anchoring test: these must NOT be parsed as commands."""
    import actions
    assert actions.parse_action("tell me about open source software") is None
    assert actions.parse_action("what's the plan for closing this deal") is None
    assert actions.parse_action("i locked my keys in the car") is None


def test_parse_action_returns_none_for_ordinary_chat():
    import actions
    assert actions.parse_action("what is a mutex") is None
    assert actions.parse_action("") is None


def test_looks_unsaved_detects_common_markers():
    import actions
    assert actions.looks_unsaved("*Untitled Document 1")
    assert actions.looks_unsaved("script.py — VS Code •")
    assert actions.looks_unsaved("report.odt (Modified) - LibreOffice")
    assert actions.looks_unsaved("unsaved-notes.txt")


def test_looks_unsaved_is_false_for_plain_titles():
    import actions
    assert not actions.looks_unsaved("Mozilla Firefox")
    assert not actions.looks_unsaved("bash — 80x24")


def test_should_confirm_close_when_marker_present_regardless_of_app():
    import actions
    assert actions.should_confirm_close("gedit", ["*notes.txt - gedit"]) is True


def test_should_confirm_close_skips_for_known_reliable_app_with_no_marker():
    import actions
    assert actions.should_confirm_close("gedit", ["notes.txt - gedit"]) is False


def test_should_confirm_close_defaults_to_confirm_for_unknown_app():
    import actions
    assert actions.should_confirm_close("firefox", ["Mozilla Firefox"]) is True


def test_should_confirm_close_checks_every_matched_window():
    """One window with a marker is enough to confirm, even if others look clean."""
    import actions
    assert actions.should_confirm_close(
        "code", ["main.py - Code", "*unsaved.py - Code"]) is True


def test_parse_wmctrl_output():
    import actions
    raw = (
        "0x02a00007  0 myhost Mozilla Firefox\n"
        "0x04c00003 -1 myhost bash — 80x24\n"
        "0x05000001  0 myhost *notes.txt - gedit\n"
    )
    windows = actions.parse_wmctrl_output(raw)
    assert windows == [
        ("0x02a00007", "Mozilla Firefox"),
        ("0x04c00003", "bash — 80x24"),
        ("0x05000001", "*notes.txt - gedit"),
    ]


def test_parse_wmctrl_output_skips_malformed_lines():
    import actions
    assert actions.parse_wmctrl_output("\n\ngarbage\n") == []


def test_match_windows_is_case_insensitive_substring():
    import actions
    windows = [("0x1", "Mozilla Firefox"), ("0x2", "bash — 80x24")]
    assert actions.match_windows("firefox", windows) == [("0x1", "Mozilla Firefox")]
    assert actions.match_windows("FIREFOX", windows) == [("0x1", "Mozilla Firefox")]
    assert actions.match_windows("nonexistent", windows) == []


def test_resolve_open_known_app():
    import actions, config
    cfg = config.load_config()
    assert actions.resolve_open(cfg, "firefox") == "firefox"
    assert actions.resolve_open(cfg, "Firefox") == "firefox"


def test_resolve_open_unknown_app_raises():
    import actions, config
    cfg = config.load_config()
    try:
        actions.resolve_open(cfg, "some-app-that-does-not-exist")
    except actions.ActionError as e:
        assert "some-app-that-does-not-exist" in str(e)
        return
    assert False, "expected ActionError"


def test_resolve_close_uses_run_wmctrl_list():
    """run_wmctrl_list is monkeypatched, matching the codebase's existing
    pattern for faking module-level dependencies (see audio.record fakes)."""
    import actions
    saved = actions.run_wmctrl_list
    actions.run_wmctrl_list = lambda: [
        ("0x1", "Mozilla Firefox"), ("0x2", "bash — 80x24")]
    try:
        assert actions.resolve_close("firefox") == [("0x1", "Mozilla Firefox")]
    finally:
        actions.run_wmctrl_list = saved


def test_resolve_close_raises_when_not_found():
    import actions
    saved = actions.run_wmctrl_list
    actions.run_wmctrl_list = lambda: [("0x1", "Mozilla Firefox")]
    try:
        try:
            actions.resolve_close("spotify")
        except actions.ActionError as e:
            assert "spotify" in str(e)
            return
        assert False, "expected ActionError"
    finally:
        actions.run_wmctrl_list = saved


def test_resolve_close_returns_all_matches():
    """Multiple windows for the same app all come back — close-all, not
    guess-one."""
    import actions
    saved = actions.run_wmctrl_list
    actions.run_wmctrl_list = lambda: [
        ("0x1", "GitHub - Mozilla Firefox"), ("0x2", "Inbox - Mozilla Firefox")]
    try:
        assert len(actions.resolve_close("firefox")) == 2
    finally:
        actions.run_wmctrl_list = saved


def test_is_affirmative():
    import actions
    for phrase in ["yes", "Yeah", "yep.", "sure", "do it", "confirm", "go ahead"]:
        assert actions.is_affirmative(phrase), phrase
    for phrase in ["no", "wait", "yes but actually no", "what time is it"]:
        assert not actions.is_affirmative(phrase), phrase


def test_is_affirmative_accepts_natural_multiword_replies():
    """Regression: real speech to a yes/no question is rarely a bare
    one-word answer. A leading yes-word with trailing words must still
    count, unless a negation shows up later in the same reply."""
    import actions
    for phrase in ["yeah close it", "yes go ahead", "yeah, close it please",
                  "sure thing", "yes do it now", "go ahead and close it"]:
        assert actions.is_affirmative(phrase), phrase
    for phrase in ["yes wait actually don't", "yeah never mind"]:
        assert not actions.is_affirmative(phrase), phrase


def test_execute_open_launches_the_configured_command():
    """Integration: actually launches a real process (gnome-calculator, per
    Task 3's config.toml), then confirms it started and is reachable via
    wmctrl. Skipped gracefully if wmctrl still isn't installed."""
    import asyncio, subprocess, time, actions, config
    cfg = config.load_config()
    try:
        subprocess.run(["wmctrl", "-l"], capture_output=True, check=True)
    except (FileNotFoundError, subprocess.CalledProcessError):
        print("  (skipping: wmctrl not installed)")
        return
    asyncio.run(actions.execute(actions.Action(kind="open", target="calculator"), cfg))
    time.sleep(1.5)
    windows = actions.run_wmctrl_list()
    assert any("calc" in t.lower() for _, t in windows), \
        f"calculator window not found among: {windows}"
    # cleanup
    for wid, title in windows:
        if "calc" in title.lower():
            actions.run_wmctrl_close(wid)


def test_execute_lock_calls_loginctl():
    """Does not actually lock the session (that's Task 6's manual pass) —
    just proves the wrapper shells out correctly by faking subprocess.run."""
    import asyncio, actions
    calls = []
    saved = actions.subprocess.run

    def fake_run(cmd, **kw):
        calls.append(cmd)
        class R:
            returncode = 0
        return R()

    actions.subprocess.run = fake_run
    try:
        asyncio.run(actions.execute(actions.Action(kind="lock"), None))
    finally:
        actions.subprocess.run = saved
    assert calls == [["loginctl", "lock-session"]]


def test_handle_open_executes_immediately_no_confirmation():
    import asyncio, actions, config
    cfg = config.load_config()
    saved = actions.run_open

    async def fake_run_open(command):
        pass

    actions.run_open = fake_run_open
    try:
        message, pending = asyncio.run(
            actions.handle(actions.Action(kind="open", target="firefox"), cfg))
    finally:
        actions.run_open = saved
    assert pending is None
    assert "firefox" in message.lower()


def test_handle_close_defers_when_confirmation_needed():
    import asyncio, actions, config
    cfg = config.load_config()
    saved = actions.run_wmctrl_list
    actions.run_wmctrl_list = lambda: [("0x1", "Mozilla Firefox")]
    try:
        message, pending = asyncio.run(
            actions.handle(actions.Action(kind="close", target="firefox"), cfg))
    finally:
        actions.run_wmctrl_list = saved
    assert pending is not None
    assert pending.kind == "close"
    assert pending.window_ids == ["0x1"]
    assert "firefox" in message.lower()


def test_handle_close_executes_directly_for_reliable_app_with_no_marker():
    import asyncio, actions, config
    cfg = config.load_config()
    saved_list, saved_close = actions.run_wmctrl_list, actions.run_wmctrl_close
    closed = []
    actions.run_wmctrl_list = lambda: [("0x1", "notes.txt - gedit")]
    actions.run_wmctrl_close = lambda wid: closed.append(wid)
    try:
        message, pending = asyncio.run(
            actions.handle(actions.Action(kind="close", target="gedit"), cfg))
    finally:
        actions.run_wmctrl_list = saved_list
        actions.run_wmctrl_close = saved_close
    assert pending is None
    assert closed == ["0x1"]


def test_handle_lock_executes_immediately():
    import asyncio, actions
    saved = actions.run_lock
    called = []
    actions.run_lock = lambda: called.append(True)
    try:
        message, pending = asyncio.run(actions.handle(actions.Action(kind="lock"), None))
    finally:
        actions.run_lock = saved
    assert pending is None
    assert called == [True]
    assert "lock" in message.lower()


def test_handle_propagates_action_error_for_unknown_open_target():
    import asyncio, actions, config
    cfg = config.load_config()
    try:
        asyncio.run(actions.handle(
            actions.Action(kind="open", target="not-configured-app"), cfg))
    except actions.ActionError:
        return
    assert False, "expected ActionError to propagate"


def test_respond_executes_lock_action_directly():
    import asyncio, main, actions
    main.emit = lambda type_, **kw: _noop()
    called = []
    saved = actions.run_lock
    actions.run_lock = lambda: called.append(True)
    try:
        reply = asyncio.run(main.respond("lock the screen", speak_aloud=False))
    finally:
        actions.run_lock = saved
    assert called == [True]
    assert "lock" in reply.lower()
    assert main._PENDING_ACTION is None


def test_respond_defers_close_then_confirms_on_yes():
    import asyncio, main, actions
    main.emit = lambda type_, **kw: _noop()
    saved_list, saved_close = actions.run_wmctrl_list, actions.run_wmctrl_close
    closed = []
    actions.run_wmctrl_list = lambda: [("0x1", "Mozilla Firefox")]
    actions.run_wmctrl_close = lambda wid: closed.append(wid)
    try:
        first = asyncio.run(main.respond("close firefox", speak_aloud=False))
        assert main._PENDING_ACTION is not None
        assert "firefox" in first.lower()

        second = asyncio.run(main.respond("yes", speak_aloud=False))
        assert closed == ["0x1"]
        assert main._PENDING_ACTION is None
        assert "closed" in second.lower() or "firefox" in second.lower()
    finally:
        actions.run_wmctrl_list = saved_list
        actions.run_wmctrl_close = saved_close


def test_respond_cancels_pending_action_on_non_affirmative():
    import asyncio, main, actions
    main.emit = lambda type_, **kw: _noop()
    saved_list, saved_close = actions.run_wmctrl_list, actions.run_wmctrl_close
    closed = []
    actions.run_wmctrl_list = lambda: [("0x1", "Mozilla Firefox")]
    actions.run_wmctrl_close = lambda wid: closed.append(wid)
    try:
        asyncio.run(main.respond("close firefox", speak_aloud=False))
        assert main._PENDING_ACTION is not None

        reply = asyncio.run(main.respond("what time is it", speak_aloud=False))
        assert closed == [], "must not close on a non-affirmative reply"
        assert main._PENDING_ACTION is None
        assert "cancel" in reply.lower()
    finally:
        actions.run_wmctrl_list = saved_list
        actions.run_wmctrl_close = saved_close


def test_respond_speaks_action_error_without_crashing():
    import asyncio, main
    main.emit = lambda type_, **kw: _noop()
    reply = asyncio.run(main.respond("open not-a-configured-app", speak_aloud=False))
    assert "don't have" in reply.lower() or "not-a-configured-app" in reply.lower()
    assert main.STATE == "idle"


def test_respond_includes_prior_history_in_next_prompt():
    import asyncio, main
    main.emit = lambda type_, **kw: _noop()
    main._HISTORY.clear()
    captured = []
    saved = main._stream_with_fallback

    async def fake_stream(messages):
        captured.append(messages)
        yield "ok"

    main._stream_with_fallback = fake_stream
    try:
        asyncio.run(main.respond("my favorite color is blue", speak_aloud=False))
        asyncio.run(main.respond("what did I just tell you", speak_aloud=False))
    finally:
        main._stream_with_fallback = saved
        main._HISTORY.clear()
    assert len(captured) == 2
    assert len(captured[0]) == 2, "first call has no history yet"
    second = captured[1]
    assert len(second) == 4, "second call includes the prior exchange"
    assert second[1] == {"role": "user", "content": "my favorite color is blue"}
    assert second[2] == {"role": "assistant", "content": "ok"}
    assert second[3] == {"role": "user", "content": "what did I just tell you"}


def test_history_trims_to_configured_turn_limit():
    import asyncio, main, config
    main.emit = lambda type_, **kw: _noop()
    main._HISTORY.clear()
    saved = main._stream_with_fallback

    async def fake_stream(messages):
        yield "reply"

    main._stream_with_fallback = fake_stream
    try:
        limit = config.load_config().system.history_turns
        for i in range(limit + 2):
            asyncio.run(main.respond(f"message {i}", speak_aloud=False))
        assert len(main._HISTORY) == limit * 2
        assert main._HISTORY[0]["content"] == "message 2", \
            "the two oldest exchanges should have been evicted"
    finally:
        main._stream_with_fallback = saved
        main._HISTORY.clear()


def test_failed_generation_not_added_to_history():
    import asyncio, main
    main.emit = lambda type_, **kw: _noop()
    main._HISTORY.clear()
    saved = main._stream_with_fallback

    async def fake_stream_raises(messages):
        raise RuntimeError("boom")
        yield  # pragma: no cover — unreachable, keeps this an async generator

    main._stream_with_fallback = fake_stream_raises
    try:
        reply = asyncio.run(main.respond("this will fail", speak_aloud=False))
    finally:
        main._stream_with_fallback = saved
    assert reply == ""
    assert len(main._HISTORY) == 0
    main._HISTORY.clear()


def test_forget_command_clears_history():
    import asyncio, main
    main.emit = lambda type_, **kw: _noop()
    main._HISTORY.clear()
    saved = main._stream_with_fallback

    async def fake_stream(messages):
        yield "ok"

    main._stream_with_fallback = fake_stream
    try:
        asyncio.run(main.respond("remember this", speak_aloud=False))
        assert len(main._HISTORY) == 2
        reply = asyncio.run(main.respond("forget everything", speak_aloud=False))
        assert "fresh" in reply.lower() or "forget" in reply.lower()
        assert len(main._HISTORY) == 0
    finally:
        main._stream_with_fallback = saved
        main._HISTORY.clear()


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


def test_load_model_returns_a_working_model_for_the_configured_name():
    import wakeword, config
    cfg = config.load_config()
    wm = wakeword.load_model(cfg)
    assert wm is not None
    assert wm.key  # non-empty string
    assert hasattr(wm.model, "predict")


def test_load_model_returns_none_for_an_unknown_name():
    import wakeword, config
    cfg = config.load_config()
    saved = cfg.wake_word.model
    cfg.wake_word.model = "not-a-real-wake-word-name"
    try:
        assert wakeword.load_model(cfg) is None
    finally:
        cfg.wake_word.model = saved


def test_wake_model_detects_the_real_wake_phrase():
    """Integration: synthesizes real speech with piper and feeds it through
    the actual model — the same technique used to validate this design."""
    import subprocess, numpy as np, wakeword, tts, config
    cfg = config.load_config()
    wm = wakeword.load_model(cfg)
    assert wm is not None

    raw = subprocess.run([tts.PIPER_BIN, "-m", str(tts.voice_path(cfg)),
                          "--output-raw"],
                         input=b"hey jarvis", capture_output=True, check=True).stdout
    src = np.frombuffer(raw, dtype="<i2").astype(np.float32)
    idx = np.linspace(0, len(src) - 1, int(len(src) * 16000 / 22050))
    pcm16k = np.interp(idx, np.arange(len(src)), src).astype("<i2")

    scores = []
    for i in range(0, len(pcm16k) - 1280, 1280):
        pred = wm.model.predict(pcm16k[i:i + 1280])
        scores.append(pred[wm.key])
    assert max(scores) > cfg.wake_word.threshold, \
        f"max score {max(scores)} did not clear threshold {cfg.wake_word.threshold}"


def test_wake_model_ignores_unrelated_speech():
    import subprocess, numpy as np, wakeword, tts, config
    cfg = config.load_config()
    wm = wakeword.load_model(cfg)
    assert wm is not None

    raw = subprocess.run([tts.PIPER_BIN, "-m", str(tts.voice_path(cfg)),
                          "--output-raw"],
                         input=b"what is a mutex and why does it matter",
                         capture_output=True, check=True).stdout
    src = np.frombuffer(raw, dtype="<i2").astype(np.float32)
    idx = np.linspace(0, len(src) - 1, int(len(src) * 16000 / 22050))
    pcm16k = np.interp(idx, np.arange(len(src)), src).astype("<i2")

    scores = []
    for i in range(0, len(pcm16k) - 1280, 1280):
        pred = wm.model.predict(pcm16k[i:i + 1280])
        scores.append(pred[wm.key])
    assert max(scores) < cfg.wake_word.threshold, \
        f"unrelated speech scored {max(scores)}, above threshold {cfg.wake_word.threshold}"


def test_wakeword_start_stop_lifecycle_leaves_no_lingering_thread():
    import time, threading, wakeword, config

    def fake_detected():
        pass

    class FakeModel:
        def predict(self, frame):
            return {"fake": 0.0}

    before = threading.active_count()
    wakeword.start(wakeword.WakeModel(model=FakeModel(), key="fake"),
                   config.load_config(), fake_detected)
    time.sleep(0.2)
    assert threading.active_count() == before + 1
    wakeword.stop()
    time.sleep(0.2)
    assert threading.active_count() == before


def test_wakeword_start_and_stop_are_idempotent():
    import wakeword, config

    class FakeModel:
        def predict(self, frame):
            return {"fake": 0.0}

    wm = wakeword.WakeModel(model=FakeModel(), key="fake")
    cfg = config.load_config()
    wakeword.start(wm, cfg, lambda: None)
    wakeword.start(wm, cfg, lambda: None)  # must not raise or spawn a second thread
    wakeword.stop()
    wakeword.stop()  # must not raise


def test_listen_once_pauses_and_resumes_wakeword_around_its_body():
    """Monkeypatched, no real hardware — proves the coupling logic, not the
    listener itself (that's Task 1/2's job)."""
    import asyncio, main, wakeword
    calls = []
    saved_start, saved_stop = wakeword.start, wakeword.stop
    saved_record = main.audio.record
    wakeword.start = lambda *a, **kw: calls.append("start")
    wakeword.stop = lambda: calls.append("stop")
    main.WAKE_MODEL = object()  # any non-None sentinel

    async def fake_record(cfg, on_level, cancel_event=None):
        calls.append("record")
        return b"\x00" * (16000 * 2)  # silence -> empty transcript -> early return

    main.audio.record = fake_record
    try:
        asyncio.run(main.listen_once())
    finally:
        wakeword.start, wakeword.stop = saved_start, saved_stop
        main.audio.record = saved_record
        main.WAKE_MODEL = None
    assert calls == ["stop", "record", "start"], calls


def test_listen_once_resumes_wakeword_even_on_recording_error():
    import asyncio, main, wakeword
    calls = []
    saved_start, saved_stop = wakeword.start, wakeword.stop
    saved_record = main.audio.record
    wakeword.start = lambda *a, **kw: calls.append("start")
    wakeword.stop = lambda: calls.append("stop")
    main.WAKE_MODEL = object()

    async def failing_record(cfg, on_level, cancel_event=None):
        raise RuntimeError("no mic")

    main.audio.record = failing_record
    try:
        asyncio.run(main.listen_once())
    finally:
        wakeword.start, wakeword.stop = saved_start, saved_stop
        main.audio.record = saved_record
        main.WAKE_MODEL = None
    assert calls == ["stop", "start"], \
        "wakeword must resume even when the mic recording itself fails"


def run():
    tests = [(n, f) for n, f in sorted(globals().items())
             if n.startswith("test_") and callable(f)]
    failed = []
    for name, fn in tests:
        try:
            fn()
            print(f"  ok   {name}")
        except Exception:
            failed.append(name)
            print(f"  FAIL {name}")
            traceback.print_exc()
    print(f"\n{len(tests) - len(failed)}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(run())
