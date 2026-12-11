"""Crash after booking commit and before pending-action settlement."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from servicemate.agent import ServiceMate
from servicemate.logging import EventLogger
from servicemate.planner import RuleBasedPlanner
from servicemate.store import Store
from servicemate.tools import ServiceTools


class InterruptedBooking(unittest.TestCase):
    def test_confirmation_replays_committed_booking(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            logger = EventLogger(root / "events.jsonl")
            for session in ("original", "restarted"):
                store = Store(root / "resident.sqlite")
                try:
                    store.open_session("resident", session, "2026-12-09")
                    agent = ServiceMate(store, ServiceTools(store, logger), RuleBasedPlanner(), logger)
                    if session == "original":
                        agent.handle_turn("resident", session, "Book Hall on 2026-12-22 at 10:00")
                        with patch.object(store, "settle_pending", side_effect=InterruptedError):
                            with self.assertRaises(InterruptedError):
                                agent.handle_turn("resident", session, "yes")
                        booking_id = store.db.execute("SELECT booking_id FROM bookings").fetchone()[0]
                    else:
                        reply = agent.handle_turn("resident", session, "yes")
                        self.assertIn(booking_id, reply)
                        self.assertEqual(store.counts("resident")["bookings"], 1)
                        self.assertIsNone(store.pending_for_session("resident", session))
                finally:
                    store.close()
