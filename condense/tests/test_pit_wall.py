import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from condense.text_storage import TextStorage
from condense.day_actions import PitWall, load_sample_day, read_day_transcript

SAMPLE = Path(__file__).resolve().parents[1] / "demo" / "sample_day.txt"


class TestPitWall(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.storage = TextStorage(base_dir=str(self.tmp / "notes"))
        (self.tmp / "contacts.json").write_text(json.dumps({"Sam": "sam@example.com"}))
        self.pw = PitWall(self.storage, self.tmp)
        self.env = mock.patch.dict(os.environ, {"DISCORD_WEBHOOK_URL": "", "SMTP_HOST": "", "SMTP_USER": "", "SMTP_PASSWORD": ""})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_sample_day_loads_into_transcript(self):
        lines = load_sample_day(self.storage, SAMPLE)
        self.assertGreaterEqual(len(lines), 5)
        text = read_day_transcript(self.storage)
        self.assertIn("[10:45:00] Yeah Sam", text)
        # Reloading replaces rather than duplicates
        load_sample_day(self.storage, SAMPLE)
        self.assertEqual(read_day_transcript(self.storage).count("Yeah Sam"), 1)

    def test_email_resolves_contact_and_simulates(self):
        r = self.pw.run("send_email", {"action_id": "a1", "to": "Sam", "subject": "Slides", "body": "Here you go"})
        self.assertTrue(r.ok)
        self.assertTrue(r.simulated)
        self.assertIn("sam@example.com", r.message)
        r2 = self.pw.run("send_email", {"to": "Nobody", "subject": "x", "body": "y"})
        self.assertFalse(r2.ok)

    def test_calendar_writes_ics(self):
        r = self.pw.run("create_calendar_event", {"title": "Brake service", "start_iso": "2026-12-03T15:00:00-06:00", "duration_minutes": 90})
        self.assertTrue(r.ok, r.message)
        ics = self.pw.ics_dir / Path(r.link).name
        body = ics.read_text()
        self.assertIn("DTSTART:20261203T210000Z", body)
        self.assertIn("DTEND:20261203T223000Z", body)
        self.assertFalse(self.pw.run("create_calendar_event", {"title": "x", "start_iso": "next thursday"}).ok)

    def test_task_discord_report_and_unknown(self):
        self.assertTrue(self.pw.run("add_task", {"text": "Get gas", "due": "tomorrow morning"}).ok)
        self.assertIn("Get gas", self.storage.get_active_tasks()[0])
        self.assertTrue(self.pw.run("send_discord_message", {"message": "Watch party Sunday"}).simulated)
        r = self.pw.run("save_race_report", {"headline": "P3 on a tough day", "mood": "tired"})
        self.assertTrue(r.ok)
        self.assertEqual(len(list(self.pw.journal_dir.glob("*.json"))), 1)
        self.assertFalse(self.pw.run("rm_rf", {}).ok)
        self.assertFalse(self.pw.run("add_task", {"bogus": 1}).ok)


if __name__ == "__main__":
    unittest.main(verbosity=2)
