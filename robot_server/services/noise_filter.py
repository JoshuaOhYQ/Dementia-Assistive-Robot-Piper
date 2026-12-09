"""
PIPER - noise handling for the microphone (used by whisper_service).

  1. High-pass filter (default 100 Hz): removes mains hum, fan rumble and the
     INMP441's DC offset before speech detection and Whisper.
  1b. Speech detector with memory (StreamingVAD): the same Silero model as
     before, but it keeps its memory between 32 ms blocks, which makes it far
     more reliable in noise.
  2. Room-noise tracker: keeps measuring how loud the room is while nobody is
     talking (20th percentile of the last ~5 s), so it adapts when a fan or TV
     is switched on.
  3. Phrase check: after a phrase is recorded, it is only passed to Whisper if
       - it is at least MIN_SNR_DB louder than the room,
       - enough of it is really speech (MIN_SPEECH_RATIO), and
       - optionally, it is loud enough to come from someone near the robot
         (MIN_LEVEL_DBFS; measure it with mic_range_test.py).

Levels are in dBFS: 0 is the loudest possible, quiet rooms are around -70.
No torch needed; scipy is already in requirements.txt.
"""

from collections import deque
import math

import numpy as np
from scipy.signal import lfilter

SAMPLE_RATE = 16000


def level_db(block):
    """Loudness of one block of float32 audio, in dBFS."""
    power = float(np.mean(np.square(block, dtype=np.float64)))
    return 10 * math.log10(power + 1e-12)


class HighPass:
    """2nd-order Butterworth high-pass that keeps its state between blocks."""

    def __init__(self, hz):
        self.on = hz > 0
        if not self.on:
            return
        w0 = 2 * math.pi * hz / SAMPLE_RATE
        alpha = math.sin(w0) / (2 * math.sqrt(0.5))
        c = math.cos(w0)
        b = np.array([(1 + c) / 2, -(1 + c), (1 + c) / 2])
        a = np.array([1 + alpha, -2 * c, 1 - alpha])
        self.b, self.a = b / a[0], a / a[0]
        self.zi = np.zeros(2)

    def __call__(self, block):
        if not self.on:
            return block
        out, self.zi = lfilter(self.b, self.a, block, zi=self.zi)
        return out.astype(np.float32)


class StreamingVAD:
    """
    Silero speech probability for one 512-sample block at a time, using the
    model bundled with faster-whisper, WITH its memory carried from block to
    block.

    Calling get_vad_model() on each block separately (the old way) starts the
    model from zero every time, so it only ever hears 64 ms of audio. That
    works in a quiet room but collapses in noise: with a fan running and the
    speaker 1 m away, only 7% of speech blocks reached 0.5, against 63% with
    the memory kept. Carrying the memory gives exactly the same result as
    running the model over the whole recording at once.
    """

    def __init__(self):
        from faster_whisper.vad import get_vad_model
        self.session = get_vad_model().session
        self.reset()

    def reset(self):
        """Call when the audio stream is interrupted (e.g. after a flush)."""
        self.h = np.zeros((1, 1, 128), dtype="float32")
        self.c = np.zeros((1, 1, 128), dtype="float32")
        self.context = np.zeros(64, dtype="float32")

    def __call__(self, block):
        block = np.asarray(block, dtype="float32")
        frame = np.concatenate([self.context, block])[None, :]
        out, self.h, self.c = self.session.run(
            None, {"input": frame, "h": self.h, "c": self.c})
        self.context = block[-64:]
        return float(np.asarray(out).reshape(-1)[-1])


class NoiseFloor:
    """How loud the room is when nobody is talking."""

    def __init__(self, seconds=5.0, block_size=512):
        self.levels = deque(maxlen=int(seconds * SAMPLE_RATE / block_size))

    def add(self, level):
        self.levels.append(level)

    @property
    def known(self):
        return len(self.levels) >= 30          # about 1 s of listening

    @property
    def dbfs(self):
        """Room noise in dBFS, or None until about 1 s has been heard."""
        if not self.known:
            return None
        return float(np.percentile(self.levels, 20))


def judge(levels, probs, noise_dbfs, speech_prob, min_snr_db,
          min_speech_ratio, min_level_dbfs):
    """
    Decide whether a recorded phrase is worth sending to Whisper.

    levels / probs: per-block loudness (dBFS) and speech probability of the
    phrase, without the pre-roll. Returns a dict with the measurements,
    "accepted" (True/False) and "reason" (why it was ignored).
    """
    levels = np.asarray(levels, dtype=float)
    probs = np.asarray(probs, dtype=float)

    # Speech loudness = average power of the louder half of the blocks,
    # so pauses inside the sentence don't drag it down
    loud = np.sort(levels)[len(levels) // 2:]
    level = 10 * math.log10(float(np.mean(10 ** (loud / 10))) + 1e-12)
    snr = None if noise_dbfs is None else level - noise_dbfs
    ratio = float(np.mean(probs >= speech_prob)) if len(probs) else 0.0

    result = {
        "level_dbfs": round(level, 1),
        "noise_dbfs": None if noise_dbfs is None else round(noise_dbfs, 1),
        "snr_db": None if snr is None else round(snr, 1),
        "speech_ratio": round(ratio, 2),
        "accepted": True,
        "reason": "",
    }

    if min_speech_ratio and ratio < min_speech_ratio:
        result.update(accepted=False, reason=f"mostly not speech ({ratio:.0%})")
    elif min_snr_db and snr is not None and snr < min_snr_db:
        result.update(accepted=False,
                      reason=f"not louder than the room ({snr:.1f} dB above noise)")
    elif min_level_dbfs is not None and level < min_level_dbfs:
        result.update(accepted=False,
                      reason=f"too far away or too quiet ({level:.1f} dBFS)")
    return result
