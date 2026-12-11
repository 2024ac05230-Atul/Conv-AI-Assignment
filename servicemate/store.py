from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any


class StoreError(Exception):
    pass


class Store:
    """SQLite persistence with transaction boundaries around every state-changing operation."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("PRAGMA journal_mode = WAL")
        self._migrate()

    def close(self) -> None:
        self.db.close()

    def _migrate(self) -> None:
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS facilities(
                facility_id TEXT PRIMARY KEY,
                name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                capacity INTEGER NOT NULL CHECK(capacity > 0),
                equipment TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS dues(
                customer_id TEXT PRIMARY KEY, amount_paise INTEGER NOT NULL CHECK(amount_paise >= 0), period TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions(
                session_id TEXT PRIMARY KEY,
                customer_id TEXT NOT NULL,
                started_on TEXT NOT NULL,
                state_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS bookings(
                booking_id TEXT PRIMARY KEY,
                customer_id TEXT NOT NULL,
                facility_id TEXT NOT NULL REFERENCES facilities(facility_id),
                starts_at TEXT NOT NULL,
                ends_at TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('confirmed','cancelled')),
                request_key TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS bookings_facility_time_idx ON bookings(facility_id, starts_at, ends_at, status);
            CREATE TABLE IF NOT EXISTS complaints(
                complaint_id TEXT PRIMARY KEY,
                customer_id TEXT NOT NULL,
                facility_id TEXT NOT NULL REFERENCES facilities(facility_id),
                issue TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                request_key TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS memories(
                customer_id TEXT NOT NULL,
                fact_key TEXT NOT NULL,
                fact_value TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY(customer_id, fact_key)
            );
            CREATE TABLE IF NOT EXISTS episodic_memories(
                event_id TEXT PRIMARY KEY,
                customer_id TEXT NOT NULL,
                summary TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS episodic_customer_date_idx ON episodic_memories(customer_id, created_at);
            CREATE TABLE IF NOT EXISTS pending_actions(
                action_id TEXT PRIMARY KEY,
                customer_id TEXT NOT NULL,
                session_id TEXT NOT NULL REFERENCES sessions(session_id),
                kind TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('awaiting_confirmation','confirmed','cancelled')),
                created_at TEXT NOT NULL
            );
        """)
        for name, capacity, equipment in (
            ("Clubhouse", 40, "community events"),
            ("Hall", 60, "multipurpose hall"),
            ("Terrace", 20, "outdoor space"),
            ("Lobby", 10, "complaints only"),
            ("Lift", 6, "complaints only"),
        ):
            self.db.execute(
                "INSERT OR IGNORE INTO facilities(facility_id,name,capacity,equipment) VALUES(?,?,?,?)",
                (name.lower(), name, capacity, equipment),
            )

    def seed_demo_dues(self, customer_id: str):
        self.db.execute("INSERT OR IGNORE INTO dues VALUES(?,?,?)", (customer_id, 250000, "2026-12"))

    def check_dues(self, customer_id: str):
        return self.db.execute("SELECT amount_paise,period FROM dues WHERE customer_id=?", (customer_id,)).fetchone()

    def open_session(self, customer_id: str, session_id: str, session_date: str) -> None:
        try:
            date.fromisoformat(session_date)
        except ValueError as exc:
            raise StoreError("Session date must be YYYY-MM-DD") from exc
        with self.db:
            row = self.db.execute("SELECT customer_id FROM sessions WHERE session_id=?", (session_id,)).fetchone()
            if row and row["customer_id"] != customer_id:
                raise StoreError("Session does not belong to the active account")
            self.db.execute(
                "INSERT OR IGNORE INTO sessions(session_id,customer_id,started_on) VALUES(?,?,?)",
                (session_id, customer_id, session_date),
            )

    def get_state(self, customer_id: str, session_id: str) -> dict[str, Any]:
        row = self.db.execute(
            "SELECT state_json FROM sessions WHERE session_id=? AND customer_id=?", (session_id, customer_id)
        ).fetchone()
        if not row:
            raise StoreError("Session not found for this account")
        return json.loads(row["state_json"])

    def set_state(self, customer_id: str, session_id: str, state: dict[str, Any]) -> None:
        cursor = self.db.execute(
            "UPDATE sessions SET state_json=? WHERE session_id=? AND customer_id=?",
            (json.dumps(state, ensure_ascii=True), session_id, customer_id),
        )
        if cursor.rowcount != 1:
            raise StoreError("Session not found for this account")

    def facility_id(self, facility: str) -> str:
        row = self.db.execute("SELECT facility_id FROM facilities WHERE name=? COLLATE NOCASE", (facility,)).fetchone()
        if not row:
            raise StoreError("Unknown facility")
        return str(row["facility_id"])

    def check_availability(self, facility: str, day: str, hour: str) -> tuple[bool, str]:
        facility_id = self.facility_id(facility)
        if facility_id in {"lobby", "lift"}:
            raise StoreError("This facility is not bookable")
        try:
            day_value = date.fromisoformat(day)
            start_time = time.fromisoformat(hour)
        except ValueError as exc:
            raise StoreError("Date or time is invalid") from exc
        if day_value.isoformat() != day or start_time.isoformat(timespec="minutes") != hour or start_time.tzinfo:
            raise StoreError("Use YYYY-MM-DD for dates and HH:MM for times")
        if start_time.minute not in (0, 30) or not time(8, 0) <= start_time <= time(17, 0):
            raise StoreError("Bookings must start on the hour or half-hour between 08:00 and 17:00")
        starts = datetime.combine(day_value, start_time)
        ends = starts + timedelta(hours=1)
        row = self.db.execute(
            "SELECT 1 FROM bookings WHERE facility_id=? AND status='confirmed' AND starts_at < ? AND ends_at > ? LIMIT 1",
            (facility_id, ends.isoformat(timespec="minutes"), starts.isoformat(timespec="minutes")),
        ).fetchone()
        return row is None, facility_id

    def create_pending(self, customer_id: str, session_id: str, kind: str, payload: dict[str, str]) -> str:
        self.get_state(customer_id, session_id)
        action_id = uuid.uuid4().hex
        with self.db:
            self.db.execute(
                "INSERT INTO pending_actions(action_id,customer_id,session_id,kind,payload_json,status,created_at) "
                "VALUES(?,?,?,?,?,'awaiting_confirmation',?)",
                (action_id, customer_id, session_id, kind, json.dumps(payload), datetime.now(UTC).replace(tzinfo=None).isoformat()),
            )
        return action_id

    def pending_for_session(self, customer_id: str, session_id: str) -> sqlite3.Row | None:
        self.get_state(customer_id, session_id)
        row = self.db.execute(
            "SELECT * FROM pending_actions WHERE customer_id=? AND session_id=? AND status='awaiting_confirmation' "
            "ORDER BY created_at DESC LIMIT 1", (customer_id, session_id)
        ).fetchone()
        if row:
            return row
        # A new process creates a new session id. Rebind one outstanding task to that session.
        row = self.db.execute(
            "SELECT * FROM pending_actions WHERE customer_id=? AND status='awaiting_confirmation' "
            "ORDER BY created_at ASC LIMIT 1", (customer_id,)
        ).fetchone()
        if row:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                moved = self.db.execute(
                    "UPDATE pending_actions SET session_id=? WHERE action_id=? AND customer_id=? "
                    "AND session_id=? AND status='awaiting_confirmation'",
                    (session_id, row["action_id"], customer_id, row["session_id"]),
                ).rowcount
                if moved:
                    source_state = self.get_state(customer_id, row["session_id"])
                    queued = source_state.pop("queued_actions", [])
                    if queued:
                        target_state = self.get_state(customer_id, session_id)
                        target_state["queued_actions"] = queued + target_state.get("queued_actions", [])
                        self.set_state(customer_id, row["session_id"], source_state)
                        self.set_state(customer_id, session_id, target_state)
                self.db.execute("COMMIT")
            except Exception:
                if self.db.in_transaction:
                    self.db.execute("ROLLBACK")
                raise
            if moved:
                return self.db.execute("SELECT * FROM pending_actions WHERE action_id=?", (row["action_id"],)).fetchone()
        return None

    def settle_pending(self, action_id: str, customer_id: str, status: str) -> None:
        with self.db:
            self.db.execute(
                "UPDATE pending_actions SET status=? WHERE action_id=? AND customer_id=? "
                "AND status='awaiting_confirmation'", (status, action_id, customer_id)
            )

    def book(self, customer_id: str, facility: str, day: str, hour: str, request_key: str) -> str:
        booking_id = "BKG-" + uuid.uuid4().hex[:10].upper()
        try:
            self.db.execute("BEGIN IMMEDIATE")
            existing = self.db.execute("SELECT booking_id,customer_id FROM bookings WHERE request_key=?", (request_key,)).fetchone()
            if existing:
                if existing["customer_id"] != customer_id:
                    raise StoreError("Request key belongs to a different account")
                self.db.execute("COMMIT")
                return str(existing["booking_id"])
            available, facility_id = self.check_availability(facility, day, hour)
            if not available:
                raise StoreError("Facility is no longer available")
            day_value, start_time = date.fromisoformat(day), time.fromisoformat(hour)
            start = datetime.combine(day_value, start_time)
            self.db.execute(
                "INSERT INTO bookings VALUES(?,?,?,?,?,'confirmed',?,?)",
                (booking_id, customer_id, facility_id, start.isoformat(timespec="minutes"),
                 (start + timedelta(hours=1)).isoformat(timespec="minutes"), request_key,
                 datetime.now(UTC).replace(tzinfo=None).isoformat()),
            )
            self.db.execute(
                "INSERT INTO episodic_memories VALUES(?,?,?,?)",
                (uuid.uuid4().hex, customer_id, f"Booked {facility} on {day} at {hour}", datetime.now(UTC).replace(tzinfo=None).isoformat()),
            )
            self.db.execute("COMMIT")
        except sqlite3.IntegrityError:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            row = self.db.execute("SELECT booking_id FROM bookings WHERE request_key=? AND customer_id=?",
                                  (request_key, customer_id)).fetchone()
            if row:
                return str(row["booking_id"])
            raise StoreError("Facility is no longer available")
        except Exception:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise
        return booking_id

    def cancel(self, customer_id: str, booking_id: str) -> bool:
        self.db.execute("BEGIN IMMEDIATE")
        try:
            row = self.db.execute("SELECT status FROM bookings WHERE booking_id=? AND customer_id=?",
                                  (booking_id, customer_id)).fetchone()
            if not row:
                self.db.execute("COMMIT")
                return False
            if row["status"] == "cancelled":
                self.db.execute("COMMIT")
                return True
            self.db.execute("UPDATE bookings SET status='cancelled' WHERE booking_id=? AND customer_id=?",
                            (booking_id, customer_id))
            self.db.execute(
                "INSERT INTO episodic_memories VALUES(?,?,?,?)",
                (uuid.uuid4().hex, customer_id, f"Cancelled booking {booking_id}", datetime.now(UTC).replace(tzinfo=None).isoformat()),
            )
            self.db.execute("COMMIT")
        except Exception:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise
        return True

    def owns_booking(self, customer_id: str, booking_id: str) -> bool:
        row = self.db.execute(
            "SELECT 1 FROM bookings WHERE booking_id=? AND customer_id=? AND status='confirmed'",
            (booking_id, customer_id),
        ).fetchone()
        return row is not None

    def create_complaint(self, customer_id: str, facility: str, issue: str, request_key: str) -> str:
        if not issue.strip() or len(issue) > 160:
            raise StoreError("Issue description must contain 1 to 160 characters")
        facility_id = self.facility_id(facility)
        complaint_id = "CMP-" + uuid.uuid4().hex[:10].upper()
        try:
            self.db.execute("BEGIN IMMEDIATE")
            existing = self.db.execute("SELECT complaint_id FROM complaints WHERE customer_id=? AND (request_key=? OR (facility_id=? AND lower(trim(issue))=lower(trim(?)) AND status='open'))", (customer_id, request_key, facility_id, issue)).fetchone()
            if existing:
                self.db.execute("COMMIT")
                return str(existing["complaint_id"])
            self.db.execute(
                "INSERT INTO complaints VALUES(?,?,?,?,'open',?,?)",
                (complaint_id, customer_id, facility_id, issue, request_key, datetime.now(UTC).replace(tzinfo=None).isoformat()),
            )
            self.db.execute(
                "INSERT INTO episodic_memories VALUES(?,?,?,?)",
                (uuid.uuid4().hex, customer_id, f"Created a complaint for {facility}",
                 datetime.now(UTC).replace(tzinfo=None).isoformat()),
            )
            self.db.execute("COMMIT")
        except sqlite3.IntegrityError:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            row = self.db.execute("SELECT complaint_id FROM complaints WHERE customer_id=? AND (request_key=? OR (facility_id=? AND lower(trim(issue))=lower(trim(?)) AND status='open'))", (customer_id, request_key, facility_id, issue)).fetchone()
            if row:
                return str(row["complaint_id"])
            raise StoreError("Unable to create the complaint")
        except Exception:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise
        return complaint_id

    def save_memory(self, customer_id: str, key: str, value: str) -> None:
        if not key or not value or len(key) > 40 or len(value) > 120:
            raise StoreError("Memory value is invalid")
        now = datetime.now(UTC).replace(tzinfo=None).isoformat()
        with self.db:
            self.db.execute(
                "INSERT INTO memories VALUES(?,?,?,?,?) ON CONFLICT(customer_id,fact_key) DO UPDATE SET "
                "fact_value=excluded.fact_value,updated_at=excluded.updated_at",
                (customer_id, key, value, now, now),
            )

    def read_memory(self, customer_id: str) -> list[tuple[str, str]]:
        rows = self.db.execute("SELECT fact_key,fact_value FROM memories WHERE customer_id=? ORDER BY fact_key",
                               (customer_id,)).fetchall()
        facts = [(str(row["fact_key"]), str(row["fact_value"])) for row in rows]
        episodes = self.db.execute(
            "SELECT summary FROM episodic_memories WHERE customer_id=? ORDER BY created_at DESC LIMIT 5",
            (customer_id,),
        ).fetchall()
        facts.extend(("past request", str(row["summary"])) for row in episodes)
        return facts

    def forget_memory(self, customer_id: str, key: str = "") -> int:
        with self.db:
            # Purge matching staged preferences in ALL sessions, not just the active one.
            for row in self.db.execute("SELECT session_id,state_json FROM sessions WHERE customer_id=?", (customer_id,)).fetchall():
                state = json.loads(row["state_json"])
                for field in ("consent_pending", "draft_action", "active_action"):
                    obj = state.get(field) or {}
                    slots = obj.get("slots", obj)
                    if "fact_value" in slots and (not key or slots.get("fact_key")==key):
                        state.pop(field, None)
                state["queued_actions"] = [a for a in state.get("queued_actions", []) if not (a.get("intent")=="memory_save" and (not key or a.get("slots",{}).get("fact_key")==key))]
                self.set_state(customer_id, row["session_id"], state)
            if key in {"past_requests", "history", "booking_history"}:
                result = self.db.execute("DELETE FROM episodic_memories WHERE customer_id=?", (customer_id,))
            elif key:
                result = self.db.execute("DELETE FROM memories WHERE customer_id=? AND fact_key=?", (customer_id, key))
            else:
                memory_count = self.db.execute("DELETE FROM memories WHERE customer_id=?", (customer_id,)).rowcount
                episode_count = self.db.execute("DELETE FROM episodic_memories WHERE customer_id=?", (customer_id,)).rowcount
                return memory_count + episode_count
        return result.rowcount

    def counts(self, customer_id: str) -> dict[str, int]:
        return {
            "bookings": self.db.execute("SELECT count(*) FROM bookings WHERE customer_id=? AND status='confirmed'",
                                        (customer_id,)).fetchone()[0],
            "complaints": self.db.execute("SELECT count(*) FROM complaints WHERE customer_id=?", (customer_id,)).fetchone()[0],
            "memories": self.db.execute("SELECT count(*) FROM memories WHERE customer_id=?", (customer_id,)).fetchone()[0],
        }

