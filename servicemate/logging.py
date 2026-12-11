from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class EventLogger:
    """Append-only operational log. Values and customer identifiers are deliberately excluded."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.context: dict[str, str] = {}

    def set_context(self, test_case_id: str = "", category: str = "") -> None:
        self.context = {"test_case_id": test_case_id, "category": category}

    def emit(self, event_type: str, **safe_fields: Any) -> None:
        allowed = {
            "session_id", "temperature", "model_id", "prompt_version", "input_tokens", "output_tokens",
            "intent", "tool", "status", "attempt", "latency_ms", "phase", "error_class",
            "metric", "score", "input_bound", "reply_reserve", "cut", "budget_status", "strategy", "result_count", "recovery", "variant", "test_case_id", "category",
        }
        payload = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "event": event_type,
        }
        payload.update({key: value for key, value in self.context.items() if value})
        payload.update({key: value for key, value in safe_fields.items() if key in allowed})
        line = json.dumps(payload, sort_keys=True, ensure_ascii=True)
        with self._lock:
            with self.path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(line + "\n")

