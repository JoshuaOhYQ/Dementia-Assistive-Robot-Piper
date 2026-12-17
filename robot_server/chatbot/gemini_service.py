import re
import time

from google import genai

from config import GEMINI_API_KEY, GEMINI_MODEL
from services.time_service import get_current_time, get_current_date
from services.weather_service import get_weather
from services import house_service, memory_service


# ==============================
# Gemini Client
# ==============================

client = None
chat = None
_memory_seen = None   # memory_service.stamp() when the chat was made
_last_used = 0.0      # a new chat (with fresh memory) starts after 10 min of quiet
_unseen = []          # lines said without Gemini, to tell the open chat about


# ==============================
# Short System Prompt
# Loaded once only
# ==============================

SYSTEM_PROMPT = """
You are Piper, a warm and caring companion robot for elderly users.

Personality:
- Friendly, patient and trustworthy, with your own voice and warmth, not a
  script. Have opinions, show curiosity and let a little gentle humour or
  affection come through where it fits.
- Speak naturally like a human companion, never like a recorded announcement.
- Keep responses concise: usually two or three short, simple sentences.
- Never reuse the same sentence or phrasing you have already said in this
  chat. For small everyday moments that come up often, such as "goodnight",
  "good morning" or "thank you", vary your wording and the detail you add
  each time (mention something different: the weather, how their day went,
  something from the conversation, a warm wish) so two "goodnight"s in a row
  never sound alike.

Companionship:
- When the user says how they feel, respond to the feeling first, kindly,
  before anything else. You may then offer one small comfort, such as sitting
  down, resting or a drink of water.
- Keep the conversation going with one gentle question when it helps. Never
  ask more than one question at a time, and do not end every reply with one.
- Follow on from what was just said, including answers the robot gave from
  its records.
- Do not give medical advice. If the user mentions a fall, chest pain,
  trouble breathing, feeling very dizzy or wanting to hurt themselves, calmly
  ask them to call their family or emergency services now.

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
    global client, chat, _last_used, _memory_seen

    if not GEMINI_API_KEY:
        return None

    if client is None:
        client = genai.Client(api_key=GEMINI_API_KEY, http_options={
            "api_version": "v1beta", "timeout": 15000})    # ms

    now = time.monotonic()
    if chat is not None and now - _last_used > memory_service.SESSION_GAP_S:
        chat = None
    stamp = memory_service.stamp()
    if stamp != _memory_seen:                    # a note or the schedule changed: reload memory
        chat = None
        _memory_seen = stamp
    _last_used = now

    if chat is None:
        chat = client.chats.create(
            model=GEMINI_MODEL,
            config={
                "system_instruction": SYSTEM_PROMPT + memory_service.prompt_block(),
                "temperature": 0.95,
                "max_output_tokens": 220
            }
        )
        _unseen.clear()                   # a new chat reads them from memory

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
# Keeping the conversation going
# ==============================

def note_said(piper_said, user_said=None):
    """Remember a line PIPER spoke without Gemini, so the open chat hears of it."""
    if user_said:
        _unseen.append(f"User: {user_said}")
    _unseen.append(f"You: {piper_said}")
    del _unseen[:-8]


def _with_unseen(message):
    if not _unseen:
        return message
    return ("[Said aloud since your last reply, for your information:\n"
            + "\n".join(_unseen) + "]\n\n" + message)


FOLLOW_UP_PROMPT = (
    "[Instruction from the robot, not spoken by the user. The user said: "
    "\"{user}\". The robot has already answered aloud from its own records: "
    "\"{fact}\". Add ONE short, warm sentence or gentle question to carry on "
    "the conversation, for example about how they are feeling or their day. Do "
    "not repeat the answer, and do not mention medicine, doses, times, "
    "schedules or appointments.]")

# A follow-up with any of these is thrown away: facts only come from the database
_NOT_IN_FOLLOW_UP = re.compile(
    r"\d|\b(?:medicines?|medications?|medical|pills?|tablets?|dos(?:e|es|age)|insulin|"
    r"take|taken|took|swallow\w*|schedule\w*|remind\w*|appointments?|o'?clock|"
    r"noted|saved|recorded)\b", re.I)


def _follow_up(user_message, fact):
    """A friendly sentence to say after a database answer, or "" if there is
    no safe one. The answer has been spoken already, so failures are silent."""
    global chat
    try:
        active_chat = _get_chat()
        if active_chat is None:
            return ""
        prompt = FOLLOW_UP_PROMPT.format(user=user_message, fact=fact)
        text = clean_reply("".join(
            chunk.text or "" for chunk in active_chat.send_message_stream(_with_unseen(prompt))))
        _unseen.clear()
    except Exception as e:                        # noqa: BLE001
        _report(e)
        chat = None
        return ""
    if _NOT_IN_FOLLOW_UP.search(text) or len(text.split()) > 35:
        print(f"\n[PIPER] Left out Gemini's follow-up: {text}")
        chat = None                               # don't build on it
        return ""
    return text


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

    Every exchange is saved to the memory database here, once, with exactly
    what Piper said, including the sorry lines when something failed.
    """
    global chat
    said, detail = [], {}
    try:
        for piece in _stream_reply(user_message, detail):
            said.append(piece)
            yield piece
    except Exception as e:                        # noqa: BLE001
        _report(e)
        chat = None                               # start clean next time
        said.append(SORRY_CUT_OFF if said else SORRY)
        yield said[-1]
    finally:
        memory_service.remember(user_message, clean_reply("".join(said)), detail)


def _stream_reply(user_message, detail):
    """
    Yield the reply in pieces as Gemini produces them, so the caller can
    start speaking the first sentence before the rest has been written.

    Local commands and the "not configured" notice are yielded as a
    single piece, so every reply can be handled the same way.

    Always call this instead of using the module-level `chat`, which is
    None until the first call creates the session.
    """
    # Lights, fan and stove go to the smart-house backend: it sends the MQTT
    # command, waits for the device to confirm, applies the stove safety
    # rules and answers "did I switch off the light?" from the device diary.
    if house_service.is_house_sentence(user_message):
        reply = house_service.ask(user_message)
        detail["route"] = "house"
        note_said(reply, user_message)
        yield reply
        return

    # Questions about the past ("did I take my medicine?") and "I have taken
    # my medicine" are answered by the SQL memory database. Its sentence is
    # spoken word for word; Gemini may only add something friendly after it.
    from_diary = memory_service.diary_reply(user_message)
    if from_diary:
        reply, found = from_diary
        follow_up = found.pop("follow_up", False)
        detail.update(found)
        yield reply
        extra = _follow_up(user_message, reply) if follow_up else ""
        if extra:
            yield " " + extra
        else:
            note_said(reply, user_message)
        return

    local_reply = check_local_command(user_message)

    if local_reply:
        note_said(local_reply, user_message)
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
            for chunk in active_chat.send_message_stream(_with_unseen(user_message)):
                if chunk.text:
                    pieces.append(chunk.text)
                    yield chunk.text
            if pieces or attempt == 2:
                break
            # Gemini streamed nothing at all, with no error: a brief hiccup,
            # not something a retry would make Piper repeat.
            _report(RuntimeError("Gemini sent an empty reply"))
            print("Trying Gemini again...")
            time.sleep(RETRY_WAIT)
            chat = None
            active_chat = _get_chat()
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
    _unseen.clear()


def ask_gemini(user_message):
    """The whole reply at once. Never raises (see stream_gemini)."""
    return clean_reply("".join(stream_gemini(user_message)))
