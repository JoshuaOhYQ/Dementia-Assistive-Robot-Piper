from pathlib import Path
from tempfile import TemporaryDirectory

from flask import Blueprint, request, jsonify

from chatbot.gemini_service import ask_gemini

from services.piper_service import text_to_speech
from services.whisper_service import transcribe_audio


chat_bp = Blueprint("chat", __name__)


@chat_bp.route("/chat", methods=["POST"])

def chat():

    data = request.get_json()

    message = data["message"]

    reply = ask_gemini(message)

    text_to_speech(reply)

    return jsonify({

        "reply": reply

    })


@chat_bp.route("/voice", methods=["POST"])
def voice_chat():
    """Transcribe uploaded audio and reply through Gemini and Piper."""
    audio = request.files.get("audio")

    if audio is None:
        return jsonify({
            "error": "Upload an audio file in the 'audio' field."
        }), 400

    suffix = Path(audio.filename or "").suffix.lower()

    with TemporaryDirectory() as temp_dir:
        audio_path = Path(temp_dir) / f"input{suffix}"
        audio.save(audio_path)

        if audio_path.stat().st_size == 0:
            return jsonify({"error": "The uploaded audio file is empty."}), 400

        transcription = transcribe_audio(str(audio_path))

    if not transcription:
        return jsonify({"error": "No speech was detected in the audio."}), 422

    reply = ask_gemini(transcription)
    text_to_speech(reply)

    return jsonify({
        "transcription": transcription,
        "reply": reply
    })
