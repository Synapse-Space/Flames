"""Speech to text via faster-whisper, CPU int8."""
import numpy as np

_MODEL = None


def _model(cfg):
    global _MODEL
    if _MODEL is None:
        from faster_whisper import WhisperModel
        _MODEL = WhisperModel(cfg.stt.model, device="cpu",
                              compute_type=cfg.stt.compute_type)
    return _MODEL


def warmup(cfg):
    """Load the model up front so the first real utterance is not slow."""
    _model(cfg)


def transcribe(pcm16, cfg):
    """16kHz mono int16 PCM -> text. Returns "" for silence or noise."""
    if len(pcm16) < 2:
        return ""
    samples = np.frombuffer(pcm16[:len(pcm16) // 2 * 2],
                            dtype="<i2").astype(np.float32) / 32768.0
    segments, _info = _model(cfg).transcribe(
        samples, language="en", vad_filter=True,
        condition_on_previous_text=False,
    )
    return " ".join(s.text.strip() for s in segments).strip()
