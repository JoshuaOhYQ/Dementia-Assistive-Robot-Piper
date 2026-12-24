import time
import traceback
from chatbot.gemini_service import clean_reply, note_said, stream_gemini
from services import house_service, memory_service, reminder_service
from services.memory_service import describe_memory
from services.piper_service import (
    describe_speaker,
    speak,
    split_sentences,
    wait_until_done,
)
from config import CAREGIVER_PAGE, WAKE_ENGINE
from services.whisper_service import (
    describe_mic,
    extract_wake_word_command,
    listen,
    warm_up,
    wait_for_wake_word,
)

if WAKE_ENGINE == "openwakeword":
    from services.wake_word_service import wake_phrase
    WAKE_PHRASE = wake_phrase()
else:
    WAKE_PHRASE = "Hey Jarvis"


def strip_wake_phrase(text):
    """Remove the wake phrase if Whisper also wrote it down, including
    misspellings ("Hey Jervis, what time is it?" -> "what time is it")."""
    if not text:
        return text
    command = extract_wake_word_command(text)
    return text if command is None else command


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

# Errors in a row (with no pause between) before giving up, so that
# start_piper.bat restarts PIPER from scratch
MAX_ERRORS = 5
ERROR_WAIT = 3          # seconds before listening again after an error
ERROR_RESET = 120       # running this long without an error clears the count


def report_error(error):
    """Log an error in full. "| " keeps the status window from calling it a crash."""
    print(f"\n[PIPER ERROR] {type(error).__name__}: {error}")
    for line in "".join(traceback.format_exception(error)).splitlines():
        print(f"| {line}")


def respond(user):
    """Answer the user. One bad reply must not stop PIPER."""
    try:
        stream_response(user)
    except Exception as e:
        report_error(e)
    # Don't record Piper's own voice as the next user turn
    wait_until_done()


def remind():
    """Speak the reminders that are due. True if there were any."""
    lines = reminder_service.take()
    for line in lines:
        print(f"\nReminder: {line}")
        speak(line)
        note_said(line)
    wait_until_done()
    return bool(lines)


FALL_ANSWER_WAIT = 10       # seconds to start answering "Do you need help?"


def ask_about_fall():
    """After a fall alert: ask, listen without a wake word, pass the answer on."""
    question = house_service.take_fall()
    if question is None:
        return False
    line, again = question["text"], True
    while line:
        print(f"\nFall alert: {line}")
        speak(line)
        note_said(line)
        memory_service.remember_announcement(line)
        wait_until_done()
        if not again:
            break
        try:
            reply = strip_wake_phrase(listen(start_timeout=FALL_ANSWER_WAIT))
        except Exception as e:              # a broken mic counts as "no answer"
            report_error(e)
            reply = ""
        line, again = house_service.answer_fall(reply)
    return True


def conversation():
    """Listen and reply until the user says exit."""
    awake = False
    last_activity = 0.0

    while True:
        # Checked between recordings, so PIPER never records its own reminder.
        # It stays awake afterwards, so "I've taken it" needs no wake word.
        due = reminder_service.due()
        if due and ask_about_fall():        # a fall comes before everything else
            awake = True
            last_activity = time.monotonic()
            continue
        if due and remind():
            awake = True
            last_activity = time.monotonic()

        if WAKE_ENGINE == "openwakeword":
            if not awake:
                print(f'Waiting for wake word: {WAKE_PHRASE}.')
                score = wait_for_wake_word(interrupt=reminder_service.due)
                if score is None:
                    continue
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

            respond(user)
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

        respond(user)
        last_activity = time.monotonic()


try:
    print(f"Microphone: {describe_mic()}")
    print(f"Speaker   : {describe_speaker()}")
    print(f"Memory    : {describe_memory()}")
    try:
        from services import cloud_sync, memory_service
        if memory_service.available():
            print(f"Cloud     : {cloud_sync.start(memory_service.memory)}")
    except Exception as e:                        # the website must never stop PIPER
        print(f"Cloud     : off ({e})")
    if CAREGIVER_PAGE:
        try:
            from caregiver_page import start_in_background
            print(f"Caregiver : {start_in_background()}")
        except Exception as e:                    # the page must never stop PIPER
            print(f"Caregiver : not started ({e})")
    print(f"Reminders : {reminder_service.describe()}")
    from services import house_service
    print(f"House     : {house_service.describe()}")
    print(f'Wake word: "{WAKE_PHRASE}" ({WAKE_ENGINE})')
    print(f'Say "{WAKE_PHRASE}" to start a conversation.')
    warm_up()

    errors = 0
    while True:
        started = time.monotonic()
        try:
            conversation()
            break                       # the user said exit
        except Exception as e:
            report_error(e)
            errors = 1 if time.monotonic() - started > ERROR_RESET else errors + 1
            if errors >= MAX_ERRORS:
                print("Too many errors in a row - stopping.")
                raise
            time.sleep(ERROR_WAIT)

except KeyboardInterrupt:
    print("\nVoice chat stopped.")
