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
    """
    usable = len(b) // 2 * 2
    if usable == 0:
        return 0.0
    samples = np.frombuffer(b[:usable], dtype="<i2").astype(np.float32)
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
