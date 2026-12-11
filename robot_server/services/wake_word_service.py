"""
PIPER - wake-word detection with openWakeWord.

A small neural network that listens to every 80 ms of audio and scores
(0-1) how likely it is that the wake phrase was just said. It runs on this
laptop, on the audio the ESP32 already streams, and is much cheaper than
transcribing everything with Whisper to look for a word.

How it works:
  1. A shared model turns the audio into a mel spectrogram, then into a
     compact "speech embedding" (a model Google trained on lots of speech).
  2. A tiny classifier per wake phrase looks at the last ~1.5 s of those
     embeddings and gives the score.

Settings (config.py / .env):
  WAKE_MODEL      a pre-trained phrase (hey_jarvis, hey_mycroft, alexa,
                  hey_rhasspy) or the path to your own trained .onnx file
  WAKE_THRESHOLD  score needed to wake (default 0.5)

The first run downloads the model files from GitHub (needs internet once).
"""

import os
import re

import numpy as np

from config import WAKE_MODEL, WAKE_THRESHOLD

PRETRAINED = {"alexa", "hey_mycroft", "hey_jarvis", "hey_rhasspy"}


def wake_phrase():
    """The wake phrase as words, e.g. 'Hey Jarvis', for messages."""
    name = os.path.splitext(os.path.basename(WAKE_MODEL))[0]
    name = re.sub(r"_v\d+(\.\d+)*$", "", name)        # drop "_v0.1"
    return " ".join(w.capitalize() for w in name.split("_"))


class WakeWord:
    def __init__(self, model=WAKE_MODEL, threshold=WAKE_THRESHOLD):
        from openwakeword.model import Model
        from openwakeword.utils import download_models

        self.threshold = threshold
        if model in PRETRAINED:
            download_models(model_names=[model])          # skipped if already there
            self.model = Model(wakeword_models=[model], inference_framework="onnx")
        else:
            if not os.path.exists(model):
                raise FileNotFoundError(
                    f"WAKE_MODEL '{model}' is neither a pre-trained name "
                    f"({', '.join(sorted(PRETRAINED))}) nor an existing .onnx file.")
            download_models(model_names=["__feature_models_only__"])
            self.model = Model(wakeword_models=[model], inference_framework="onnx")
        self.last_score = 0.0

    def reset(self):
        """Forget recent audio (after a detection, or when the stream restarts)."""
        self.model.reset()
        self.last_score = 0.0

    def __call__(self, block):
        """
        Feed one block of 16 kHz audio (float32 -1..1 or int16, any length).
        Returns True when the wake phrase was just heard.
        """
        x = np.asarray(block)
        if x.dtype != np.int16:
            x = (np.clip(x, -1.0, 1.0) * 32767).astype(np.int16)
        scores = self.model.predict(x)
        self.last_score = float(max(scores.values())) if scores else 0.0
        return self.last_score >= self.threshold
