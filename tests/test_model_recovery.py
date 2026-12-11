import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from servicemate.agent import ServiceMate
from servicemate.logging import EventLogger
from servicemate.planner import OpenAICompatiblePlanner
from servicemate.store import Store
from servicemate.tools import ServiceTools

PROMPT = Path(__file__).resolve().parents[1] / "servicemate/prompts/system_v3.txt"


def result(intent, slots):
    return {"usage": {"prompt_tokens": 330, "completion_tokens": 24}, "choices": [
        {"finish_reason": "stop", "message": {"content": json.dumps({"actions": [
            {"intent": intent, "slots": slots}
        ]})}}
    ]}


class ModelRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.logger = EventLogger(self.root / "events.jsonl")
        self.planner = OpenAICompatiblePlanner("fake", "https://api.groq.com/openai/v1",
                                               "openai/gpt-oss-20b", PROMPT, self.logger)

    def test_observed_conflict_changes_second_model_prompt(self):
        day = "2026-12-22"
        plan = result("book", {"facility": "Hall", "date": day, "time": "10:00"})
        with closing(Store(self.root / "state.sqlite")) as store:
            store.open_session("resident", "session", day)
            store.book("fixture", "Hall", day, "10:00", "fixture-booking")
            agent = ServiceMate(store, ServiceTools(store, self.logger), self.planner, self.logger)
            with patch("servicemate.planner._groq_completion", side_effect=[
                plan, result("check_availability", {"time": "10:30"}),
                result("check_availability", {"time": "11:00"}),
            ]) as provider:
                reply = agent.handle_turn("resident", "session", f"Book Hall on {day} at 10:00")
            last_request = provider.call_args_list[2].args[1]["messages"][1]["content"]
            self.assertIn('"observed_occupied": ["10:00", "10:30"]', last_request)
            self.assertIn('"remaining_times": ["11:00", "11:30"]', last_request)
            self.assertIn("available at 11:00", reply)
            self.assertEqual(store.counts("resident")["bookings"], 0)
            self.assertIsNone(store.pending_for_session("resident", "session"))

    def test_write_or_out_of_bounds_model_choices_use_safe_fallback(self):
        for reply in (result("book", {"time": "11:00"}),
                      result("check_availability", {"time": "09:00"}),
                      result("check_availability", {"time": "11:00", "facility": "unknown"})):
            with self.subTest(reply=reply), patch("servicemate.planner._groq_completion", return_value=reply):
                self.assertEqual(self.planner.choose_recovery_slot(["10:30", "11:00"], ["10:00"]), "10:30")

    def test_stop_failure_and_model_disabled(self):
        with patch("servicemate.planner._groq_completion", return_value=result("clarify", {})):
            self.assertIsNone(self.planner.choose_recovery_slot(["11:00"], ["10:00"]))
        with patch("servicemate.planner._groq_completion", side_effect=OSError):
            self.assertEqual(self.planner.choose_recovery_slot(["11:00"], ["10:00"]), "11:00")
        self.planner.model_recovery = False
        with patch("servicemate.planner._groq_completion") as provider:
            self.assertEqual(self.planner.choose_recovery_slot(["11:00"], ["10:00"]), "11:00")
            provider.assert_not_called()
