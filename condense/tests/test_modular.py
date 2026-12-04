import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from condense.text_storage import TextStorage
from condense.elevenlabs_voice import ElevenLabsVoice
from condense.elevenlabs_stt import ElevenLabsSTT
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

        recent = self.storage.get_recent_logs(limit=5)
        self.assertEqual(len(recent), 1)
        self.assertEqual(recent[0]["transcript"], "Quick voice test")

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

    def test_sdk_synthesis_and_cache(self):
        mock_client = MagicMock()
        mock_client.text_to_speech.convert.return_value = iter([b"ID3", b"audio"])
        voice = ElevenLabsVoice(api_key="test_key_valid_length", cache_dir=self.tmp, client=mock_client)

        first = voice.synthesize("Schedule check ready.")
        second = voice.synthesize("Schedule check ready.")

        self.assertEqual(first, b"ID3audio")
        self.assertEqual(second, b"ID3audio")
        mock_client.text_to_speech.convert.assert_called_once()


class TestElevenLabsSTT(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.wav = self.tmp / "sample.wav"
        self.wav.write_bytes(b"RIFFdemo")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_unconfigured_returns_empty(self):
        stt = ElevenLabsSTT(api_key="")
        self.assertFalse(stt.is_configured())
        self.assertEqual(stt.transcribe(self.wav), "")

    def test_sdk_transcription(self):
        mock_client = MagicMock()
        mock_client.speech_to_text.convert.return_value = SimpleNamespace(text="I will email Alex tomorrow at 2 pm.")
        stt = ElevenLabsSTT(api_key="test_key_valid_length", client=mock_client)
        self.assertEqual(stt.transcribe(self.wav), "I will email Alex tomorrow at 2 pm.")
        mock_client.speech_to_text.convert.assert_called_once()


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

    def test_ambient_note_is_silent(self):
        r = self.agent.process("Just testing the microphone right now.")
        self.assertEqual(r.intent, "note")
        self.assertEqual(r.spoken_response, "")
        self.assertEqual(r.audio_bytes, b"")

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

    def test_lecture_quiz_and_eod_briefing(self):
        self.agent.process(
            "In today's lecture we studied Raft leader election. "
            "Randomized election timeouts prevent split votes across nodes."
        )
        lectures = self.storage.get_recent_lectures(limit=5)
        self.assertEqual(len(lectures), 1)

        quiz = self.agent.generate_lecture_quiz()
        self.assertEqual(quiz.intent, "lecture_quiz")
        self.assertIn("Quick recall quiz", quiz.spoken_response)
        self.assertGreater(len(quiz.audio_bytes), 0)

        eod = self.agent.generate_end_of_day_briefing()
        self.assertEqual(eod.intent, "eod_briefing")
        self.assertIn("End-of-day brief", eod.spoken_response)
        self.assertGreater(len(eod.audio_bytes), 0)

    def test_schedule_conflict_notification(self):
        alert = self.agent.notify_schedule_conflict("Team sync", "CS 425 Lecture")
        self.assertEqual(alert.intent, "schedule_conflict")
        self.assertEqual(alert.clash_detected, "CS 425 Lecture")
        self.assertIn("overlaps with", alert.spoken_response)
        self.assertGreater(len(alert.audio_bytes), 0)

    def test_summarize_and_post_to_calendar(self):
        self.storage.append_daily_log("Raft uses randomized timeouts to prevent split votes.")
        self.storage.append_daily_log("Remind me to go to class tomorrow at 11:00 a.m.")
        self.storage.append_daily_log("I have a meeting from 12:00.")
        self.storage.append_daily_log("To 2:00 PM tomorrow.")
        self.storage.append_daily_log("[laughs]")

        summary = self.agent.summarize_recent_transcripts(limit=10)
        self.assertEqual(summary["count"], 4)
        self.assertEqual(len(summary["key_points"]), 1)
        self.assertEqual(len(summary["schedule_items"]), 2)
        self.assertIn("11:00:00", summary["schedule_items"][0]["start"])
        self.assertIn("12:00:00", summary["schedule_items"][1]["start"])
        self.assertIn("14:00:00", summary["schedule_items"][1]["end"])
        self.assertIn("Schedule Items:", summary["summary"])

        mock_cal = MagicMock()
        mock_cal.check_conflicts.return_value = []
        mock_cal.create_event.return_value = {"htmlLink": "https://calendar.google.com/event/1"}

        cal_res = self.agent.post_summary_to_calendar(cal_sync=mock_cal)
        self.assertEqual(len(cal_res["created_events"]), 2)
        self.assertEqual(cal_res["conflicts"], [])
        self.assertEqual(mock_cal.create_event.call_count, 2)

        self.storage.clear_all_logs()
        self.assertEqual(self.storage.get_recent_logs(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
