import time
from chatbot.gemini_service import chat
from services.piper_service import text_to_speech


while True:

    user = input("\nYou: ")

    if user.lower() == "exit":
        break


    start = time.time()

    print("\nGemini:")

    buffer = ""
    response = ""

    first_token = True


    for chunk in chat.send_message_stream(user):

        if not chunk.text:
            continue


        if first_token:
            print(
                "\nFirst token:",
                round(time.time() - start,2),
                "seconds"
            )
            first_token = False


        print(chunk.text, end="", flush=True)

        buffer += chunk.text
        response += chunk.text


        # wait until enough text exists
        if len(buffer) > 80 and any(
            x in buffer for x in [".", "?", "!"]
        ):

            sentence = buffer.strip()

            print("\n\nSending to Piper:", sentence)


            text_to_speech(sentence)


            buffer = ""


    # speak remaining text
    if buffer.strip():

        text_to_speech(buffer.strip())


    print(
        "\nTotal:",
        round(time.time()-start,2),
        "seconds"
    )