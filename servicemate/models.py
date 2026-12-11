from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class Intent(StrEnum):
    CHECK_AVAILABILITY = "check_availability"
    CHECK_DUES = "check_dues"
    BOOK = "book"
    CANCEL = "cancel"
    RAISE_TICKET = "raise_complaint"
    MEMORY_READ = "memory_read"
    MEMORY_SAVE = "memory_save"
    MEMORY_FORGET = "memory_forget"
    OUT_OF_SCOPE = "out_of_scope"
    CLARIFY = "clarify"


ALLOWED_SLOTS = {"facility", "date", "time", "booking_id", "issue", "fact_key", "fact_value"}


@dataclass(frozen=True)
class Action:
    intent: Intent
    slots: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "Action":
        if not isinstance(value, dict) or set(value) != {"intent", "slots"}:
            raise ValueError("Expected action with intent and slots")
        intent = Intent(value["intent"])
        slots = value["slots"]
        if not isinstance(slots, dict) or set(slots) - ALLOWED_SLOTS:
            raise ValueError("Invalid action slots")
        if any(not isinstance(v, str) for v in slots.values()):
            raise ValueError("Slot values must be strings")
        if any(len(v) > 160 for v in slots.values()):
            raise ValueError("Slot value is too long")
        return cls(intent=intent, slots=slots)


@dataclass(frozen=True)
class TurnPlan:
    actions: tuple[Action, ...]
    input_tokens: int = 0
    output_tokens: int = 0
    model_id: str = "rule-based-v1"
    prompt_version: str = "offline"

    def __post_init__(self) -> None:
        if not 1 <= len(self.actions) <= 3:
            raise ValueError("A plan must contain one to three actions")

