import sys as _sys, pathlib as _pl  # run from the robot_server folder's code
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1]))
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

    def test_everyday_sentences_go_to_gemini(self):
        """Words like "time" or "day" inside normal chat must not trigger
        the clock, the calendar or the weather."""
        for name in ["config", "chatbot.gemini_service"]:
            sys.modules.pop(name, None)

        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=True):
            gemini_service = importlib.import_module("chatbot.gemini_service")
            check = gemini_service.check_local_command

            # Don't call the real weather service from a test
            weather = patch.object(gemini_service, "get_weather",
                                   return_value="It is sunny.")
            weather.start()
            self.addCleanup(weather.stop)

            for question in ["What time is it?", "what's the time",
                             "what day is it today", "what's the date",
                             "how's the weather"]:
                self.assertIsNotNone(check(question), question)

            for sentence in ["How are you today?",
                             "I had a nice time with my daughter",
                             "What a lovely day",
                             "Sometimes I forget my pills",
                             "What time should I take my medicine?",
                             "Did I take my medicine today?"]:
                self.assertIsNone(check(sentence), sentence)


if __name__ == "__main__":
    unittest.main()
