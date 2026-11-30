from google import genai
from config import GEMINI_API_KEY

client = genai.Client(
    api_key=GEMINI_API_KEY
)

models_to_test = [
    "gemini-flash-latest",
    "gemini-flash-lite-latest",
    "gemini-pro-latest",
    "gemini-2.0-flash-001"
]


for model in models_to_test:
    print("\nTesting:", model)

    try:
        response = client.models.generate_content(
            model=model,
            contents="Say hello in one sentence."
        )

        print("SUCCESS:")
        print(response.text)

    except Exception as e:
        print("FAILED:")
        print(str(e)[:200])