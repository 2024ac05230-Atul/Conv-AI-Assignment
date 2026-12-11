import unittest
from unittest.mock import Mock, patch
from servicemate.planner import OpenAICompatiblePlanner


class InvalidBookingDate(unittest.TestCase):
    def setUp(self):
        self.planner = OpenAICompatiblePlanner("mock", "mock", "mock", "servicemate/prompts/system_v3.txt", Mock())

    def test_invalid_calendar_date_skips_provider(self):
        with patch.object(self.planner, "_complete_plan") as provider:
            plan = self.planner.plan("Book Clubhouse facility on 2026-13-55 at 10:00")
        provider.assert_not_called()
        self.assertEqual(plan.actions[0].intent.value, "book")
        self.assertEqual(plan.actions[0].slots, {"facility": "Clubhouse", "time": "10:00"})

    def test_leap_day_and_multiple_requests_keep_normal_routing(self):
        for text in ("Book Hall on 2028-02-29 at 10:00",
                     "Book Hall on 2026-02-30 at 10:00 and check my dues"):
            with self.subTest(text=text), patch.object(self.planner, "_complete_plan") as provider:
                self.planner.plan(text)
                provider.assert_called_once()
