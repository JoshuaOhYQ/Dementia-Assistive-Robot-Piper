import time
from chatbot.gemini_service import clean_reply, stream_gemini
from services.memory_service import describe_memory
from services.piper_service import (
    describe_speaker,
    speak,
    split_sentences,
    wait_until_done,
)
from services.whisper_service import (
    describe_mic,
    extract_wake_word_command,
    listen,
)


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
    print('Say "Hey" to start a conversation.')
    awake = False
    last_activity = 0.0

    while True:
        listen_start = time.monotonic()
        user = listen()

        # Measured from when recording started, so speech at the very
        # end of the window still counts as being in time
        if awake and listen_start - last_activity > WAKE_TIMEOUT:
            awake = False
            print('\nNo speech for a while. Say "Hey" to wake me up.')

        if not user:
            if not awake:
                print("Waiting for wake word: Hey.")
            continue

        if user.strip().lower() in {"exit", "quit"}:
            break

        command = extract_wake_word_command(user)

        if not awake:
            if command is None:
                print("Wake word not detected. Say: Hey.")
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
