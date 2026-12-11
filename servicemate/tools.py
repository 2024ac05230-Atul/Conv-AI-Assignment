from __future__ import annotations

import random
import time
from dataclasses import dataclass
from typing import Callable, TypeVar

from .logging import EventLogger
from .store import Store, StoreError

T = TypeVar("T")


class TransientBackendError(Exception):
    pass


@dataclass(frozen=True)
class ToolResult:
    ok: bool
    value: str = ""
    error: str = ""


class ServiceTools:
    """Only this module can mutate business records; customer identity comes from the app session."""

    def __init__(self, store: Store, logger: EventLogger, failure_rate: float = 0.0,
                 max_attempts: int = 3, rng: random.Random | None = None):
        self.store, self.logger = store, logger
        self.failure_rate, self.max_attempts = failure_rate, max_attempts
        self.rng = rng or random.Random()
        self.consecutive_failures = 0

    def _call(self, tool: str, call: Callable[[], T]) -> T:
        # Retry budget applies to this logical tool request; a later user request may try again.
        self.consecutive_failures = 0
        for attempt in range(1, self.max_attempts + 1):
            started = time.perf_counter()
            try:
                if self.failure_rate and self.rng.random() < self.failure_rate:
                    raise TransientBackendError("simulated transient backend error")
                result = call()
                self.consecutive_failures = 0
                self.logger.emit("tool_call", tool=tool, status="ok", attempt=attempt,
                                 latency_ms=round((time.perf_counter() - started) * 1000))
                return result
            except TransientBackendError as exc:
                self.consecutive_failures += 1
                self.logger.emit("tool_call", tool=tool, status="retry" if attempt < self.max_attempts else "error",
                                 attempt=attempt, error_class=type(exc).__name__,
                                 latency_ms=round((time.perf_counter() - started) * 1000))
                if attempt == self.max_attempts or self.consecutive_failures >= self.max_attempts:
                    raise
                time.sleep(0.05 * attempt)
            except StoreError as exc:
                self.logger.emit("tool_call", tool=tool, status="error", attempt=attempt,
                                 error_class=type(exc).__name__,
                                 latency_ms=round((time.perf_counter() - started) * 1000))
                raise
        raise TransientBackendError("backend retry limit reached")

    def check_dues(self, customer_id: str):
        return self._call("check_dues", lambda: self.store.check_dues(customer_id))

    def check_availability(self, facility: str, day: str, hour: str) -> tuple[bool, str]:
        return self._call("check_availability", lambda: self.store.check_availability(facility, day, hour))

    def book_facility(self, customer_id: str, facility: str, day: str, hour: str, action_id: str) -> str:
        return self._call("book_facility", lambda: self.store.book(customer_id, facility, day, hour, action_id))

    def can_cancel(self, customer_id: str, booking_id: str) -> bool:
        return self._call("get_booking_for_account", lambda: self.store.owns_booking(customer_id, booking_id))

    def cancel_booking(self, customer_id: str, booking_id: str) -> bool:
        return self._call("cancel_booking", lambda: self.store.cancel(customer_id, booking_id))

    def raise_complaint(self, customer_id: str, facility: str, issue: str, action_id: str) -> str:
        return self._call("create_complaint",
                          lambda: self.store.create_complaint(customer_id, facility, issue, action_id))

