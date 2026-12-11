"""Contending requests use independent SQLite connections."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from servicemate.store import Store, StoreError


class ConcurrentBookings(unittest.TestCase):
    def race(self, same_request):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "test.sqlite"
            Store(path).close()
            ready = Barrier(2, timeout=10)

            def reserve(index):
                store = Store(path)
                try:
                    ready.wait()
                    resident = "same" if same_request else str(index)
                    hour = "10:00" if same_request or index == 0 else "10:30"
                    try:
                        return store.book(resident, "Hall", "2026-12-22", hour, resident)
                    except StoreError as error:
                        self.assertIn("no longer available", str(error))
                        return None
                finally:
                    store.close()

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(reserve, (0, 1)))
            store = Store(path)
            try:
                self.assertEqual(store.db.execute("SELECT COUNT(*) FROM bookings").fetchone()[0], 1)
                self.assertEqual(store.db.execute("SELECT COUNT(*) FROM episodic_memories").fetchone()[0], 1)
            finally:
                store.close()
            return results

    def test_overlapping_half_hour_starts(self):
        self.assertEqual(self.race(False).count(None), 1)

    def test_concurrent_replay_returns_same_identifier(self):
        first, second = self.race(True)
        self.assertIsNotNone(first)
        self.assertEqual(first, second)
