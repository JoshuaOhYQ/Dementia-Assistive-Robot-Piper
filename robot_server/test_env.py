import os
from dotenv import load_dotenv

load_dotenv()

print("Folder:")
print(os.getcwd())

print("API key found:")
print(os.getenv("OPENAI_API_KEY"))