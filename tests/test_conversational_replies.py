"""Offline checks for the words heard in everyday conversations."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

import brain
import config
import everyday
import persona


class ConversationalReplies(unittest.TestCase):
    def test_how_are_you_does_not_always_ask_for_an_answer(self):
        with patch.object(persona, "_weather_is_rainy", return_value=False), \
                patch.object(config, "PERSONA_REMARKS", False):
            replies = [persona.speak(everyday.small_talk("how")) for _ in range(12)]
        self.assertTrue(any("?" in reply for reply in replies))
        self.assertGreaterEqual(len({persona.strip_title(r) for r in replies if "?" not in r}), 3)
        for reply in replies:
            self.assertRegex(reply.lower(), r"baik|santai|segar")  # not a command acknowledgment

    def test_companion_answers_the_activity_mentioned(self):
        for request, topic in (("temenin aku ngoding dulu", r"kode|fungsi|bug"),
                               ("temani saya belajar", r"bab|materi|belajar"),
                               ("temani saya nugas", r"tugas|nugas"),
                               ("temani saya kerja sebentar", r"kerja|pekerjaan")):
            with self.subTest(request=request), patch.object(config, "PERSONA_REMARKS", False):
                tool, args = brain._route(request)
                self.assertEqual(tool, "small_talk")
                replies = set()
                for _ in range(4):
                    reply = persona.speak(everyday.small_talk(**args))
                    self.assertRegex(reply.lower(), topic)
                    replies.add(persona.strip_title(reply))
                self.assertEqual(len(replies), 4)
        self.assertEqual(brain._route("temani saya begadang"), ("small_talk", {"kind": "accompany"}))

    def test_cached_preface_is_not_a_new_reply(self):
        original = "Firefox sudah terbuka."
        different = "Ini Firefox-nya."
        for filler in ("Oke, ", "Siap, ", "Baik, "):
            prefaced = filler + original
            with self.subTest(filler=filler), patch.dict(persona._state, recent=[original], last=original), \
                    patch.object(persona, "is_cached", lambda text: text == prefaced):
                said, _ = persona._choose([prefaced, different], False, False)
                self.assertEqual(said, different)
        self.assertNotEqual(persona._said_key("Siap membantu."), persona._said_key("Membantu."))


if __name__ == "__main__":
    result = unittest.main(exit=False).result
    if not result.wasSuccessful():
        sys.exit(1)
    print("semua lulus")
