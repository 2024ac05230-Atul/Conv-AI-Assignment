import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from servicemate.agent import ServiceMate
from servicemate.logging import EventLogger
from servicemate.planner import RuleBasedPlanner
from servicemate.store import Store
from servicemate.tools import ServiceTools


class RefusalsNameANextStep(unittest.TestCase):
    """A refusal must never leave the resident without something to do next (reply-quality fix)."""

    def reply(self, text, seed=None):
        with tempfile.TemporaryDirectory() as tmp, closing(Store(Path(tmp) / "t.sqlite")) as store:
            logger = EventLogger(Path(tmp) / "t.jsonl")
            store.open_session("resident", "s", "2026-12-03")
            if seed:
                store.book("fixture", *seed, "fixture")
            agent = ServiceMate(store, ServiceTools(store, logger), RuleBasedPlanner(), logger)
            reply = agent.handle_turn("resident", "s", text)
            self.assertEqual(store.counts("resident")["bookings"], 0)
            return reply

    def test_closing_time_conflict_suggests_earlier_time_or_date(self):
        reply = self.reply("Book Hall on 2026-12-22 at 17:00", seed=("Hall", "2026-12-22", "17:00"))
        self.assertIn("not available", reply)
        self.assertIn("earlier time or another date", reply)

    def test_out_of_hours_request_asks_to_adjust(self):
        reply = self.reply("Book Hall on 2026-12-22 at 18:00")
        self.assertIn("No change was made", reply)
        self.assertIn("adjust the request", reply)


if __name__ == "__main__":
    unittest.main()
