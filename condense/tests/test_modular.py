import shutil
import tempfile
import unittest
from pathlib import Path

from condense.text_storage import TextStorage
from condense.elevenlabs_voice import ElevenLabsVoice
from condense.proactive_agent import ProactiveAgent


class TestTextStorage(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.storage = TextStorage(base_dir=str(self.tmp))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_daily_log_and_tasks(self):
        log_path = self.storage.append_daily_log("Quick voice test")
        self.assertTrue(log_path.exists())
        self.assertIn("Quick voice test", log_path.read_text(encoding="utf-8"))

        self.storage.append_action_item("Buy coffee", due_date="tomorrow 9 am")
        tasks = self.storage.get_active_tasks()
        self.assertEqual(len(tasks), 1)
        self.assertIn("Buy coffee", tasks[0])

    def test_commitments_and_lectures(self):
        self.storage.append_commitment("Send slides to team", deadline="tomorrow 2 pm")
        coms = self.storage.get_recent_commitments()
        self.assertEqual(len(coms), 1)
        self.assertIn("Send slides to team", coms[0])

        lec = self.storage.save_lecture_notes(
            subject="CS 420 Raft",
            summary="Leader election uses randomized timeouts.",
            key_points=["Term numbers", "Split vote prevention"]
        )
        self.assertTrue(lec.exists())
        self.assertIn("Leader election", lec.read_text(encoding="utf-8"))


class TestElevenLabsVoice(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.voice = ElevenLabsVoice(api_key="", cache_dir=self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_mock_synthesis_and_empty(self):
        self.assertEqual(self.voice.synthesize("   "), b"")
        stub = self.voice.synthesize("Desk briefing ready.")
        self.assertGreater(len(stub), 0)


class TestProactiveAgent(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.storage = TextStorage(base_dir=str(self.tmp / "notes"))
        self.voice = ElevenLabsVoice(api_key="", cache_dir=self.tmp / "cache")
        self.agent = ProactiveAgent(storage=self.storage, voice=self.voice)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_commitment_and_clash_detection(self):
        r1 = self.agent.process("I will email the slides tomorrow at 2 pm.")
        self.assertEqual(r1.intent, "commitment")
        self.assertIsNone(r1.clash_detected)
        self.assertTrue(len(r1.spoken_response) > 0)

        r2 = self.agent.process("I will meet Alex tomorrow at 2 pm.")
        self.assertEqual(r2.intent, "commitment")
        self.assertIsNotNone(r2.clash_detected)
        self.assertIn("clash_flagged", r2.actions_taken)
        self.assertIn("clash", r2.spoken_response.lower())

    def test_lecture_silent_mode(self):
        r = self.agent.process(
            "In today's distributed systems lecture we covered the Raft consensus algorithm "
            "where randomized election timeouts prevent split votes across replicated state machines."
        )
        self.assertEqual(r.intent, "lecture")
        self.assertEqual(r.spoken_response, "")
        self.assertEqual(r.audio_bytes, b"")
        self.assertTrue(any(a.startswith("lecture_saved:") for a in r.actions_taken))

    def test_racing_copilot_concise(self):
        r = self.agent.process("Heavy traffic on the highway, need a pit stop.")
        self.assertEqual(r.intent, "racing_copilot")
        self.assertEqual(r.spoken_response, "Co-pilot logged.")

    def test_arrival_briefing(self):
        self.agent.process("Remember to push the firmware branch.")
        b = self.agent.generate_arrival_briefing()
        self.assertEqual(b.intent, "briefing_query")
        self.assertIn("Desk briefing ready", b.spoken_response)
        self.assertGreater(len(b.audio_bytes), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
