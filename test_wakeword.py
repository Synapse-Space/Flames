"""Wake-word re-arm regression checks (no mic). Run: python test_wakeword.py"""
import subprocess
import sys
import threading
import types
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent / "daemon"))
import config
import tts
import wakeword

CFG = config.load_config()
SILENCE = np.zeros(wakeword.FRAME * 25, dtype="<i2")


def phrase():
    piper = Path(sys.executable).with_name("piper")
    raw = subprocess.run([str(piper), "-m", str(tts.voice_path(CFG)), "--output-raw"],
                         input=b"Hey Jarvis", capture_output=True, check=True).stdout
    src = np.frombuffer(raw, dtype="<i2").astype(np.float32)
    idx = np.linspace(0, len(src) - 1, int(len(src) * 16000 / 22050))
    return np.concatenate([SILENCE, np.interp(idx, np.arange(len(src)), src).astype("<i2"), SILENCE])


def frames(pcm):
    return [pcm[i:i + wakeword.FRAME] for i in range(0, len(pcm) - wakeword.FRAME + 1, wakeword.FRAME)]


def run_listener(wm, pcm):
    """Drive the real listener loop with a fake mic; returns detection count."""
    hits, stop = [], threading.Event()

    class FakeMic:
        def __init__(self, callback, **kw):
            self.callback = callback

        def __enter__(self):
            for f in frames(pcm):
                self.callback(f.tobytes(), len(f), None, None)

        def __exit__(self, *a):
            pass

    saved = sys.modules.get("sounddevice")
    sys.modules["sounddevice"] = types.SimpleNamespace(RawInputStream=FakeMic)
    t = threading.Thread(target=wakeword._watch_blocking, daemon=True,
                         args=(wm, CFG.wake_word.threshold, lambda: hits.append(1), stop))
    try:
        t.start()
        t.join(timeout=5)
        stop.set()
        t.join(timeout=5)
        assert not t.is_alive()
    finally:
        if saved is None:
            del sys.modules["sounddevice"]
        else:
            sys.modules["sounddevice"] = saved
    return len(hits)


if __name__ == "__main__":
    wm = wakeword.load_model(CFG)
    assert wm is not None
    said = phrase()
    assert run_listener(wm, said) == 1, "one utterance must be exactly one activation"
    assert run_listener(wm, SILENCE) == 0, "re-armed listener fired on silence"
    assert run_listener(wm, said) == 1, "must still detect after re-arming"

    saved = wakeword._watch_blocking
    ran = []
    wakeword._watch_blocking = lambda *a: ran.append(1)
    try:
        for _ in range(2):
            wakeword.start(wm, CFG, lambda: None)
            wakeword._thread.join()
        assert len(ran) == 2, "start() must replace a listener that has exited"
    finally:
        wakeword._watch_blocking = saved
        wakeword.stop()
    # a mic that fails twice, then works: reported once, never fatal
    calls, errors, retry = [], [], wakeword.RETRY_S

    def flaky(*a):
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("no mic")
    once, wakeword._watch_once, wakeword.RETRY_S = wakeword._watch_once, flaky, 0.01
    sys.modules["sounddevice"] = types.SimpleNamespace(
        _terminate=lambda: None, _initialize=lambda: None)
    wakeword._watch_blocking(wm, .5, None, threading.Event(), lambda: errors.append(1))
    wakeword._watch_once, wakeword.RETRY_S = once, retry
    assert (len(calls), len(errors)) == (3, 1)

    # a stream that opens but never delivers must raise, not hang
    class DeadMic:
        def __init__(self, **kw): pass
        def __enter__(self): pass
        def __exit__(self, *a): pass
    sys.modules["sounddevice"].RawInputStream = DeadMic
    import audio
    wakeword.STALL_S = audio.STALL_S = 0.3
    for fn in (lambda: wakeword._watch_once(wm, .5, None, threading.Event()),
               lambda: audio._record_blocking(CFG, lambda v: None, None)):
        try:
            fn()
            assert False, "must raise"
        except RuntimeError:
            pass
    d = audio.SilenceDetector(.045, 1200, 30, start_timeout_s=8)
    assert [d.update(0) for _ in range(80)].index(True) == 79
    print("test_wakeword: ok")
