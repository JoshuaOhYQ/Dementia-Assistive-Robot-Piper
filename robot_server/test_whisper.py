
import sounddevice as sd
from faster_whisper import WhisperModel

# ==================================
# 1. AUDIO CONFIGURATION
# ==================================

SAMPLE_RATE = 16000
DURATION = 10
CHANNELS = 1

# ==================================
# 2. LOAD WHISPER MODEL
# ==================================

print("Loading Whisper model...")

model = WhisperModel(
    "base",
    device="cpu",
    compute_type="int8"
)

print("Whisper model ready!")

# ==================================
# 3. RECORD FROM MICROPHONE
# ==================================

print("\nSpeak after the recording starts.")
print(f"Recording for {DURATION} seconds...")

try:
    audio = sd.rec(
        int(DURATION * SAMPLE_RATE),
        samplerate=SAMPLE_RATE,
        channels=CHANNELS,
        dtype="float32"
    )

    sd.wait()

    print("Recording finished!")

except Exception as e:
    print(f"Microphone error: {e}")
    raise

# ==================================
# 4. TRANSCRIBE AUDIO
# ==================================

print("\nTranscribing your speech...")

segments, info = model.transcribe(
    audio.flatten(),
    language="en",
    beam_size=5,
    vad_filter=True
)

# ==================================
# 5. DISPLAY TRANSCRIPTION
# ==================================

print("\n========== PIPER HEARD ==========")

transcription = []

for segment in segments:
    transcription.append(segment.text.strip())

result = " ".join(transcription)

if result:
    print(result)
else:
    print("No speech detected.")

print("=================================")
