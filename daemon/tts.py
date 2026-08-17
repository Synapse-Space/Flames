"""Sentence chunking and speech synthesis."""
import asyncio
import contextlib
from pathlib import Path

import audio

PIPER_BIN = "piper"
VOICES_DIR = Path(__file__).resolve().parent.parent / "voices"
FILLER_TEXT = "Let me think on that."

_PLAYER = None

ABBREVIATIONS = {
    "dr", "mr", "mrs", "ms", "prof", "sr", "jr", "st",
    "vs", "etc", "eg", "ie", "e.g", "i.e", "approx", "fig", "no",
}
TERMINATORS = ".!?"


class Chunker:
    """Accumulates streamed text and yields speakable sentences.

    A sentence ends at a terminator followed by whitespace, unless the
    terminator belongs to an abbreviation, a decimal, or an ellipsis.
    Chunks shorter than `min_chars` keep accumulating so speech isn't choppy.
    """

    def __init__(self, min_chars=25):
        self.min_chars = min_chars
        self._buf = ""

    def feed(self, text):
        self._buf += text
        while True:
            cut = self._boundary()
            if cut is None:
                return
            chunk = self._buf[:cut].strip()
            self._buf = self._buf[cut:].lstrip()
            if chunk:
                yield chunk

    def flush(self):
        chunk, self._buf = self._buf.strip(), ""
        return chunk

    def _boundary(self):
        """Index to cut at, or None if no complete sentence is buffered yet."""
        for i, ch in enumerate(self._buf):
            if ch not in TERMINATORS:
                continue
            # Without a following character we cannot tell "pi." from "3.14".
            if i + 1 >= len(self._buf):
                return None
            if not self._buf[i + 1].isspace():
                continue          # decimals and mid-word dots land here
            if i + 1 < self.min_chars:
                continue          # too short to speak alone
            if self._is_false_stop(i):
                continue
            return i + 1
        return None

    def _is_false_stop(self, i):
        if self._buf[i] != ".":
            return False
        if self._buf[i - 1:i + 1] == ".." or self._buf[i + 1:i + 2] == ".":
            return True           # ellipsis
        j = i - 1
        while j >= 0 and (self._buf[j].isalnum() or self._buf[j] == "."):
            j -= 1
        word = self._buf[j + 1:i].lower().rstrip(".")
        return word in ABBREVIATIONS


def voice_path(cfg):
    return VOICES_DIR / f"{cfg.tts.voice}.onnx"


def stop_speaking():
    """Barge-in: kill playback immediately. Safe when nothing is playing."""
    global _PLAYER
    if _PLAYER is not None:
        _PLAYER.kill()
        _PLAYER = None


async def _synth_proc(text, cfg):
    """Start a synthesis subprocess, preferring piper, falling back to espeak.

    Returns (process, sample_rate).
    """
    try:
        proc = await asyncio.create_subprocess_exec(
            PIPER_BIN, "-m", str(voice_path(cfg)),
            "--length-scale", str(round(1.0 / max(cfg.tts.speed, 0.1), 3)),
            "--output-raw",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        return proc, audio.PLAYBACK_RATE
    except (FileNotFoundError, OSError):
        # ponytail: espeak-ng ships with the OS, so the fallback costs nothing.
        # It sounds robotic; that is the point of it being a fallback.
        proc = await asyncio.create_subprocess_exec(
            "espeak-ng", "--stdout", "-s", "170",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        return proc, 22050


async def speak(text, cfg, on_level):
    """Synthesize `text` and play it, calling `on_level(rms)` per chunk."""
    global _PLAYER
    if not text.strip():
        return
    proc, rate = await _synth_proc(text, cfg)
    _PLAYER = audio.Player(rate)
    player = _PLAYER
    try:
        proc.stdin.write(text.encode())
        await proc.stdin.drain()
        proc.stdin.close()
        skipped_header = False
        while True:
            chunk = await proc.stdout.read(4096)
            if not chunk:
                break
            if not skipped_header and chunk[:4] == b"RIFF":
                chunk = chunk[44:]   # espeak --stdout emits a WAV header
            skipped_header = True
            await player.feed(chunk)
            await on_level(audio.rms_s16le(chunk, cfg.tts.level_gain))
        await player.close()
        await on_level(0.0)
    finally:
        with contextlib.suppress(ProcessLookupError):
            if proc.returncode is None:
                proc.kill()
        if _PLAYER is player:
            _PLAYER = None


async def ensure_filler(cfg):
    """Pre-render the 'thinking' line once so a slow route starts at 0ms."""
    out = VOICES_DIR / "filler.raw"
    if out.exists() and out.stat().st_size > 0:
        return out
    proc, _ = await _synth_proc(FILLER_TEXT, cfg)
    proc.stdin.write(FILLER_TEXT.encode())
    await proc.stdin.drain()
    proc.stdin.close()
    data = await proc.stdout.read()
    await proc.wait()
    if data[:4] == b"RIFF":
        data = data[44:]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    return out


async def play_filler(cfg):
    global _PLAYER
    path = await ensure_filler(cfg)
    _PLAYER = audio.Player(audio.PLAYBACK_RATE)
    await _PLAYER.feed(path.read_bytes())
    await _PLAYER.close()
    _PLAYER = None
