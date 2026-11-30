
import sounddevice as sd
import numpy as np
import torch
from faster_whisper import WhisperModel

# Audio settings
SAMPLE_RATE = 16000
CHANNELS = 1
CHUNK_SIZE = 512
CHUNK_DURATION = CHUNK_SIZE / SAMPLE_RATE

# VAD settings
SILENCE_LIMIT = 3.0   # Stop after 3 seconds of silence
MIN_SPEECH_DURATION = 0.5

print("Loading Whisper...")
whisper_model = WhisperModel(
    "base",
    device="cpu",
    compute_type="int8"
)

print("Loading Silero VAD...")
vad_model, utils = torch.hub.load(
    repo_or_dir="snakers4/silero-vad",
    model="silero_vad",
    trust_repo=True
)

(get_speech_timestamps, _, _, _, _) = utils

print("\nPIPER is listening. Press Ctrl+C to stop.")

chunk_size = CHUNK_SIZE
audio_buffer = []
speech_started = False
silence_duration = 0

try:
    with sd.InputStream(
        samplerate=SAMPLE_RATE,
        channels=CHANNELS,
        dtype="float32",
        blocksize=chunk_size
    ) as stream:

        while True:
            audio_chunk, overflowed = stream.read(chunk_size)
            audio_chunk = audio_chunk.flatten()

            audio_tensor = torch.from_numpy(audio_chunk)

            # Detect speech in this audio chunk
            speech_probability = vad_model(
                audio_tensor,
                SAMPLE_RATE
            ).item()

            if speech_probability > 0.5:
                if not speech_started:
                    print("\nSpeech detected!")
                    speech_started = True

                audio_buffer.append(audio_chunk)
                silence_duration = 0

            elif speech_started:
                audio_buffer.append(audio_chunk)
                silence_duration += CHUNK_DURATION

                if silence_duration >= SILENCE_LIMIT:
                    print("Speech ended. Transcribing...")

                    audio = np.concatenate(audio_buffer)

                    if len(audio) >= SAMPLE_RATE * MIN_SPEECH_DURATION:
                        segments, info = whisper_model.transcribe(
                            audio,
                            language="en",
                            beam_size=5
                        )

                        result = " ".join(
                            segment.text.strip()
                            for segment in segments
                        )

                        print("\nPIPER HEARD:", result)

                    audio_buffer = []
                    speech_started = False
                    silence_duration = 0

except KeyboardInterrupt:
    print("\nPIPER listening stopped.")

except Exception as e:
    print("Error:", e)
