import json
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

import bot


ROOT = Path(__file__).resolve().parents[1]


class ConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = json.loads((ROOT / "meetings.example.json").read_text(encoding="utf-8"))
        cls.meeting = cls.config["meetings"][0]

    def test_example_config_validates(self):
        bot.validate_config(self.config)

    def test_example_config_contains_requested_settings(self):
        self.assertEqual(self.config["timezone"], "Europe/Kyiv")
        self.assertEqual(self.config["defaults"]["display_name"], "Artem Syniaiev")
        self.assertEqual(self.config["defaults"]["duration_min"], 90)
        self.assertEqual(self.meeting["start"], "09:00")
        self.assertEqual(
            self.config["defaults"]["days"],
            ["mon", "tue", "wed", "thu", "fri"],
        )

    def test_invalid_time_is_rejected(self):
        bad = json.loads(json.dumps(self.config))
        bad["meetings"][0]["start"] = "9:00"
        with self.assertRaises(ValueError):
            bot.validate_config(bad)

    def test_invalid_day_is_rejected(self):
        bad = json.loads(json.dumps(self.config))
        bad["defaults"]["days"] = ["Funday"]
        with self.assertRaises(ValueError):
            bot.validate_config(bad)

    def test_base64_secret_is_decoded(self):
        import base64
        raw = base64.b64encode(json.dumps(self.config).encode("utf-8")).decode("ascii")
        self.assertEqual(bot.decode_config(raw), self.config)


class ScheduleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = json.loads((ROOT / "meetings.example.json").read_text(encoding="utf-8"))
        cls.meeting = cls.config["meetings"][0]

    def test_due_at_five_minutes_before_nine_on_monday(self):
        now = datetime(2026, 12, 21, 8, 55, tzinfo=ZoneInfo("Europe/Kyiv"))
        self.assertTrue(bot.meeting_is_due(self.meeting, self.config, now))

    def test_weekend_is_not_due(self):
        now = datetime(2026, 12, 26, 8, 55, tzinfo=ZoneInfo("Europe/Kyiv"))
        self.assertFalse(bot.meeting_is_due(self.meeting, self.config, now))

    def test_weekday_after_grace_is_not_due(self):
        now = datetime(2026, 12, 21, 9, 21, tzinfo=ZoneInfo("Europe/Kyiv"))
        self.assertFalse(bot.meeting_is_due(self.meeting, self.config, now))

    def test_grace_window_is_respected(self):
        inside = datetime(2026, 12, 21, 9, 15, tzinfo=ZoneInfo("Europe/Kyiv"))
        outside = datetime(2026, 12, 21, 9, 21, tzinfo=ZoneInfo("Europe/Kyiv"))
        self.assertTrue(bot.meeting_is_due(self.meeting, self.config, inside))
        self.assertFalse(bot.meeting_is_due(self.meeting, self.config, outside))

    def test_timezone_conversion_is_respected(self):
        # 06:55 UTC is 08:55 in Kyiv during winter time.
        now = datetime(2026, 12, 21, 6, 55, tzinfo=ZoneInfo("UTC"))
        self.assertTrue(bot.meeting_is_due(self.meeting, self.config, now))


class UrlTests(unittest.TestCase):
    def test_invite_url_is_normalized(self):
        meeting = {"zoom_url": "https://zoom.us/j/1234567890?pwd=abcDEF_123"}
        self.assertEqual(
            bot.build_join_url(meeting),
            "https://app.zoom.us/wc/join/1234567890?pwd=abcDEF_123",
        )

    def test_meeting_id_and_passcode_are_supported(self):
        self.assertEqual(
            bot.build_join_url({"meeting_id": "1234567890", "passcode": "123abc"}),
            "https://app.zoom.us/wc/join/1234567890?pwd=123abc",
        )


class WorkflowTests(unittest.TestCase):
    def test_schedule_uses_kyiv_weekdays_and_five_minute_lead(self):
        workflow_path = ROOT / ".github" / "workflows" / "zoom-attendance.yml"
        workflow = yaml.load(workflow_path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        schedule = workflow["on"]["schedule"][0]
        self.assertEqual(schedule["cron"], "55 8 * * 1-5")
        self.assertEqual(schedule["timezone"], "Europe/Kyiv")
        self.assertEqual(workflow["jobs"]["attend"]["timeout-minutes"], "100")


if __name__ == "__main__":
    unittest.main()
