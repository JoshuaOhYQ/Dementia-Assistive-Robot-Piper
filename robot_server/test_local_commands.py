import importlib
import os
import sys
import unittest
from unittest.mock import patch


class LocalCommandTests(unittest.TestCase):
    def test_ask_gemini_handles_time_without_api_key(self):
        for name in ["config", "chatbot.gemini_service"]:
            sys.modules.pop(name, None)

        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=True):
            config = importlib.import_module("config")
            self.assertEqual(config.GEMINI_API_KEY, "")

            gemini_service = importlib.import_module("chatbot.gemini_service")
            reply = gemini_service.ask_gemini("What time is it?")
            self.assertIn("The current time is", reply)


if __name__ == "__main__":
    unittest.main()
