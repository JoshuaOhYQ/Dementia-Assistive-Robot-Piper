import re
import time

from google import genai

from config import GEMINI_API_KEY, GEMINI_MODEL
from services.time_service import get_current_time, get_current_date
from services.weather_service import get_weather
from services import memory_service, notes_service


# ==============================
# Gemini Client
# ==============================

client = None
chat = None
_notes_seen = 0
_last_used = 0.0      # a new chat (with fresh memory) starts after 10 min of quiet


# ==============================
# Short System Prompt
# Loaded once only
# ==============================

SYSTEM_PROMPT = """
You are Piper, a warm and caring companion robot for elderly users.

Personality:
- Friendly, patient and trustworthy.
- Speak naturally like a human companion.
- Keep responses concise.

Listening:
- The user's words come from speech recognition, so some words may be
  misheard, missing or spelled oddly.
- Work out the most likely meaning from how the words sound and from the
  conversation so far. For example, "what's the whether" means "what's
  the weather", and "did I take my medicine to day" means "today".
- The user may speak Malaysian English, such as "can or not",
  "already or not" or "lah". Reply in simple standard English.
- If you cannot tell what they meant, ask one short, gentle question,
  such as "Sorry, did you ask about your medicine?" Never pretend you
  understood, and never guess about medicine or safety.
- Elderly users may repeat themselves or lose track. Answer patiently
  every time, without saying they already asked.

Rules:
- Output spoken dialogue only.
- No markdown, emojis, bullet points or symbols.
- No stage directions or descriptions.
- Do not mention being an AI unless asked.
- Keep replies under 80 words.
"""


def _get_chat():
    """Create the Gemini chat session lazily so local features still work without credentials.

    The session is started again after SESSION_GAP_S of quiet, so each new
    conversation begins with the latest caregiver facts from the memory
    database instead of an old chat history.
    """
    global client, chat, _last_used, _notes_seen

    if not GEMINI_API_KEY:
        return None

    if client is None:
        client = genai.Client(api_key=GEMINI_API_KEY, http_options={
            "api_version": "v1beta", "timeout": 15000})    # ms

    now = time.monotonic()
    if chat is not None and now - _last_used > memory_service.SESSION_GAP_S:
        chat = None
    if _notes_seen != notes_service.version:     # a note was saved: reload memory
        chat = None
        _notes_seen = notes_service.version
    _last_used = now

    if chat is None:
        chat = client.chats.create(
            model=GEMINI_MODEL,
            config={
                "system_instruction": SYSTEM_PROMPT + memory_service.prompt_block(),
                "temperature": 0.7,
                "max_output_tokens": 120
            }
        )

    return chat


# ==============================
# Text cleanup before Piper
# ==============================

def clean_reply(text):

    # Remove markdown
    text = text.replace("*", "")
    text = text.replace("`", "")

    # Remove brackets
    text = re.sub(
        r"\([^)]*\)",
        "",
        text
    )

    text = re.sub(
        r"\[[^\]]*\]",
        "",
        text
    )

    # Remove emojis
    text = re.sub(
        r"[^\x00-\x7F]+",
        "",
        text
    )

    # Remove extra spaces
    text = re.sub(
        r"\s+",
        " ",
        text
    )

    return text.strip()


# ==============================
# Local commands
# Avoid Gemini delay
# ==============================

# Only clear questions are answered locally. Matching single words
# ("time", "day") also caught everyday sentences such as "how are you
# today?" or "I had a nice time", which then got the date or time
# instead of a conversation.
_TIME_QUESTION = re.compile(
    r"\bwhat(?:'s| is) the time\b"
    r"|\bwhat time is it\b"
    r"|\b(?:tell|give) me the time\b"
    r"|\bcurrent time\b",
    re.IGNORECASE,
)
_DATE_QUESTION = re.compile(
    r"\bwhat(?:'s| is)? (?:the |today'?s )?date\b"
    r"|\bwhat day is (?:it|today)\b"
    r"|\bwhich day is (?:it|today)\b"
    r"|\bwhat(?:'s| is) today\b"
    r"|\btoday'?s date\b",
    re.IGNORECASE,
)
_WEATHER_QUESTION = re.compile(r"\bweather\b", re.IGNORECASE)


def check_local_command(message):

    if _TIME_QUESTION.search(message):

        return (
            f"The current time is "
            f"{get_current_time()}."
        )


    if _DATE_QUESTION.search(message):

        return (
            f"Today is "
            f"{get_current_date()}."
        )


    if _WEATHER_QUESTION.search(message):

        return get_weather()


    return None



# ==============================
# Main Gemini function
# ==============================

SORRY = "Sorry, I am having trouble thinking right now. Please ask me again in a moment."
SORRY_CUT_OFF = " Sorry, I lost my train of thought. Please ask me again."
RETRY_WAIT = 1.0      # seconds before trying Gemini a second time


def _report(error):
    """One line for the log; never starts with "Traceback" (= a crash)."""
    detail = (str(error).splitlines() or [""])[0][:200]
    print(f"\n[PIPER ERROR] {type(error).__name__}: {detail}", flush=True)


def _worth_retrying(error):
    """Retry overloads and dropped connections, not a bad key, a wrong model
    name or a used-up limit (4xx): those fail the same way again."""
    code = getattr(error, "code", None)
    return not (isinstance(code, int) and 400 <= code < 500)


def stream_gemini(user_message):
    """
    Yield the reply in pieces. Never raises: if something fails (Gemini
    overloaded, no internet, database locked...), Piper says sorry instead.
    A failed memory lookup is NOT passed on to Gemini, which would guess.
    """
    global chat
    started = False
    try:
        for piece in _stream_reply(user_message):
            started = True
            yield piece
    except Exception as e:                        # noqa: BLE001
        _report(e)
        chat = None                               # start clean next time
        yield SORRY_CUT_OFF if started else SORRY


def _stream_reply(user_message):
    """
    Yield the reply in pieces as Gemini produces them, so the caller can
    start speaking the first sentence before the rest has been written.

    Local commands and the "not configured" notice are yielded as a
    single piece, so every reply can be handled the same way.

    Always call this instead of using the module-level `chat`, which is
    None until the first call creates the session.
    """
    # Questions about the past ("did I take my medicine?") and "I have taken
    # my medicine" go to the SQL memory database, never to Gemini.
    from_diary = memory_service.diary_reply(user_message)
    if from_diary:
        reply, detail = from_diary
        memory_service.remember(user_message, reply, detail)
        yield reply
        return

    local_reply = check_local_command(user_message)

    if local_reply:
        memory_service.remember(user_message, local_reply)
        yield local_reply
        return

    global chat
    active_chat = _get_chat()

    if active_chat is None:
        yield (
            "Gemini is not configured. "
            "Set GEMINI_API_KEY to enable AI replies."
        )
        return

    pieces = []
    for attempt in (1, 2):
        try:
            for chunk in active_chat.send_message_stream(user_message):
                if chunk.text:
                    pieces.append(chunk.text)
                    yield chunk.text
            break
        except Exception as e:                    # noqa: BLE001
            # Once Piper has started speaking, a retry would repeat itself
            if pieces or attempt == 2 or not _worth_retrying(e):
                raise
            _report(e)
            print("Trying Gemini again...")
            time.sleep(RETRY_WAIT)
            chat = None
            active_chat = _get_chat()

    if not pieces:
        raise RuntimeError("Gemini sent an empty reply")

    # Saved once the whole reply has been spoken
    memory_service.remember(user_message, clean_reply("".join(pieces)))


def ask_gemini(user_message):
    """The whole reply at once. Never raises (see stream_gemini)."""
    global chat
    try:
        return _ask(user_message)
    except Exception as e:                        # noqa: BLE001
        _report(e)
        chat = None
        return SORRY


def _ask(user_message):
    from_diary = memory_service.diary_reply(user_message)
    if from_diary:
        reply, detail = from_diary
        memory_service.remember(user_message, reply, detail)
        return reply

    # Handle simple requests locally

    local_reply = check_local_command(
        user_message
    )

    if local_reply:
        memory_service.remember(user_message, local_reply)
        return local_reply

    active_chat = _get_chat()
    if active_chat is None:
        return "Gemini is not configured. Set GEMINI_API_KEY to enable AI replies."

    # Send only user message
    # No huge prompt rebuilding

    response = active_chat.send_message(
        user_message
    )

    reply = clean_reply(
        response.text
    )
    memory_service.remember(user_message, reply)
    return reply