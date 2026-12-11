import time
from chatbot.gemini_service import clean_reply, stream_gemini
from services.memory_service import describe_memory
from services.piper_service import (
    describe_speaker,
    speak,
    split_sentences,
    wait_until_done,
)
from config import WAKE_ENGINE
from services.whisper_service import (
    describe_mic,
    extract_wake_word_command,
    listen,
    wait_for_wake_word,
)

if WAKE_ENGINE == "openwakeword":
    from services.wake_word_service import wake_phrase
    WAKE_PHRASE = wake_phrase()
else:
    WAKE_PHRASE = "Hey"


def strip_wake_phrase(text):
    """Remove the wake phrase if Whisper also wrote it down
    ("Hey Jarvis, what time is it?" -> "what time is it?")."""
    words = [w for w in WAKE_PHRASE.lower().split()]
    tokens = text.split()
    i = 0
    while i < len(tokens) and tokens[i].lower().strip(",.!?;:") in words:
        i += 1
    return " ".join(tokens[i:]).strip(" ,.!?;:-") if i else text


def stream_response(user_message):

    """
    Receive Gemini response gradually
    and send complete sentences to Piper.
    """
    buffer = ""

    print("\nGemini: ", end="", flush=True)

    # START GEMINI TIMER
    llm_start = time.perf_counter()


    for text in stream_gemini(
        user_message
    ):

        print(
            text,
            end="",
            flush=True
        )


        buffer += text


        # Add new text to existing buffer 
        sentences, buffer = split_sentences( buffer
        )


        # Speak completed sentences immediately

        for sentence in sentences:

            sentence = clean_reply(
                sentence
            )

            if sentence:

                speak(
                    sentence
                )
    # GEMINI TIMER END
    llm_end = time.perf_counter() 
    llm_time = ( llm_end - llm_start )


    # Speak remaining text

    if buffer.strip():

        buffer = clean_reply(
            buffer
        )

        if buffer:

            speak(
                buffer
            )

    print()

    print( "\n========== PERFORMANCE ==========" ) 
    print( f"Gemini response time : " f"{llm_time:.3f} seconds" ) 
    print( "=================================\n" )

# ==============================
# Main loop
# ==============================


# Seconds of silence before the wake word is required again
WAKE_TIMEOUT = 60

try:
    print(f"Microphone: {describe_mic()}")
    print(f"Speaker   : {describe_speaker()}")
    print(f"Memory    : {describe_memory()}")
    print(f'Wake word: "{WAKE_PHRASE}" ({WAKE_ENGINE})')
    print(f'Say "{WAKE_PHRASE}" to start a conversation.')
    awake = False
    last_activity = 0.0

    while True:
        if WAKE_ENGINE == "openwakeword":
            if not awake:
                print(f'Waiting for wake word: {WAKE_PHRASE}.')
                score = wait_for_wake_word()
                print(f"Wake word heard (score {score:.2f}). Listening for your command.")
                awake = True
                last_activity = time.monotonic()
                # Don't flush: keeps a command said straight after the wake word
                user = strip_wake_phrase(listen(flush=False))
            else:
                listen_start = time.monotonic()
                user = strip_wake_phrase(listen())
                if listen_start - last_activity > WAKE_TIMEOUT and not user:
                    awake = False
                    print(f'\nNo speech for a while. Say "{WAKE_PHRASE}" to wake me up.')
                    continue

            if not user:
                continue
            if user.strip().lower() in {"exit", "quit"}:
                break

            stream_response(user)
            wait_until_done()
            last_activity = time.monotonic()
            continue

        listen_start = time.monotonic()
        user = listen()

        # Measured from when recording started, so speech at the very
        # end of the window still counts as being in time
        if awake and listen_start - last_activity > WAKE_TIMEOUT:
            awake = False
            print(f'\nNo speech for a while. Say "{WAKE_PHRASE}" to wake me up.')

        if not user:
            if not awake:
                print(f"Waiting for wake word: {WAKE_PHRASE}.")
            continue

        if user.strip().lower() in {"exit", "quit"}:
            break

        command = extract_wake_word_command(user)

        if not awake:
            if command is None:
                print(f"Wake word not detected. Say: {WAKE_PHRASE}.")
                continue

            awake = True
            last_activity = time.monotonic()

            if not command:
                print("Wake word detected. Listening for your command.")
                continue

        # Strip the wake word if it was said while already awake
        if command is not None:
            if not command:
                last_activity = time.monotonic()
                continue
            user = command

        stream_response(user)
        # Don't record Piper's own voice as the next user turn
        wait_until_done()
        last_activity = time.monotonic()

except KeyboardInterrupt:
    print("\nVoice chat stopped.")
