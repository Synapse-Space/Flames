"""PCM capture, playback, and level metering.

Formats are fixed by the pipeline and must not be resampled:
capture is 16 kHz mono int16, piper output is 22050 Hz mono s16le.
"""
import asyncio
import contextlib

import numpy as np

CAPTURE_RATE = 16000
PLAYBACK_RATE = 22050


def rms_s16le(b, gain=4.0):
    """Normalised 0.0-1.0 loudness of a little-endian int16 buffer.

    `gain` is a calibration knob: raw speech RMS sits well below full scale,
    so the animation needs it scaled up to be visible.

    Subtracts the block's DC offset before measuring: some mic hardware
    (observed on an AMD acp6x codec) reports a constant bias of several
    thousand out of 32768 even in silence, which would otherwise dominate
    the RMS and make silence read as loud as speech.
    """
    usable = len(b) // 2 * 2
    if usable == 0:
        return 0.0
    samples = np.frombuffer(b[:usable], dtype="<i2").astype(np.float32)
    samples = samples - samples.mean()
    level = float(np.sqrt(np.mean(samples * samples)) / 32768.0 * gain)
    return min(1.0, max(0.0, level))


class Player:
    """Streams raw PCM to paplay. Killable mid-sentence for barge-in."""

    def __init__(self, rate=PLAYBACK_RATE):
        self._rate = rate
        self._proc = None

    async def _ensure(self):
        if self._proc is None:
            self._proc = await asyncio.create_subprocess_exec(
                "paplay", "--raw", f"--rate={self._rate}",
                "--channels=1", "--format=s16le",
                stdin=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        return self._proc

    async def feed(self, b):
        proc = await self._ensure()
        if proc.returncode is not None:
            return
        try:
            proc.stdin.write(b)
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass  # killed mid-sentence by barge-in; not an error

    async def close(self):
        if self._proc is None:
            return
        with contextlib.suppress(Exception):
            self._proc.stdin.close()
            await self._proc.wait()
        self._proc = None

    def kill(self):
        """Immediate stop. Safe to call when nothing is playing."""
        if self._proc is not None and self._proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self._proc.kill()
        self._proc = None


import queue
import time

BLOCK_MS = 100
STALL_S = 3   # a stream that delivers nothing for this long is dead


class SilenceDetector:
    """Decides when the user has stopped speaking.

    Ignores leading silence entirely (the user may take a moment to start),
    then ends the recording after `silence_ms` of continuous quiet.
    Gives up after `start_timeout_s` if nobody speaks at all.
    Hard-stops at `max_record_s` so a stuck gate cannot record forever.
    """

    def __init__(self, rms_threshold, silence_ms, max_record_s, block_ms=BLOCK_MS,
                 start_timeout_s=None):
        self._threshold = rms_threshold
        self._silence_ms = silence_ms
        self._max_ms = max_record_s * 1000
        self._block_ms = block_ms
        self._start_ms = (start_timeout_s or max_record_s) * 1000
        self._started = False
        self._silent_ms = 0
        self._elapsed_ms = 0

    def update(self, level):
        """Feed one block's level. Returns True when recording should stop."""
        self._elapsed_ms += self._block_ms
        if level > self._threshold:
            self._started = True
            self._silent_ms = 0
        elif self._started:
            self._silent_ms += self._block_ms
        if self._elapsed_ms >= self._max_ms:
            return True
        if not self._started:
            return self._elapsed_ms >= self._start_ms
        return self._silent_ms >= self._silence_ms


def _record_blocking(cfg, on_level_threadsafe, cancel_event):
    import sounddevice as sd

    blocksize = int(CAPTURE_RATE * BLOCK_MS / 1000)
    q = queue.Queue()
    detector = SilenceDetector(cfg.audio.rms_threshold, cfg.audio.silence_ms,
                              cfg.audio.max_record_s,
                              start_timeout_s=cfg.audio.start_timeout_s)
    frames = []

    def callback(indata, frames_count, time_info, status):
        q.put(bytes(indata))

    with sd.RawInputStream(samplerate=CAPTURE_RATE, channels=1, dtype="int16",
                           blocksize=blocksize, callback=callback):
        heard_at = time.monotonic()
        while True:
            # asyncio task.cancel() cannot preempt a running OS thread, so
            # cancellation is a plain threading.Event checked every block
            # (~100ms) instead — otherwise a "cancel" hotkey press while
            # listening would keep recording silently in the background.
            if cancel_event is not None and cancel_event.is_set():
                break
            try:
                block = q.get(timeout=0.1)
            except queue.Empty:
                if time.monotonic() - heard_at > STALL_S:
                    raise RuntimeError("it stopped sending audio")
                continue
            heard_at = time.monotonic()
            frames.append(block)
            level = rms_s16le(block, cfg.tts.level_gain)
            on_level_threadsafe(level)
            if detector.update(level):
                break
    return b"".join(frames)


async def record(cfg, on_level, cancel_event=None):
    """Capture until the user stops speaking. Returns 16kHz mono int16 PCM."""
    loop = asyncio.get_running_loop()

    def on_level_threadsafe(level):
        asyncio.run_coroutine_threadsafe(on_level(level), loop)

    return await asyncio.to_thread(
        _record_blocking, cfg, on_level_threadsafe, cancel_event)
