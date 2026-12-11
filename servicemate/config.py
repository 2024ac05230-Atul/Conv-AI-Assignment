from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

def load_local_env(path=Path(".env")):
    """Load simple KEY=value settings, without executing shell code; shell wins."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        key, sep, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not sep or not (key.startswith("SERVICEMATE_") or key == "GROQ_API_KEY"):
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in (chr(34), chr(39)):
            value = value[1:-1]
        os.environ.setdefault(key, value)



@dataclass(frozen=True)
class Settings:
    variant: str = "V11"
    domain: str = "apartment_society"
    failure_rate: float = 0.0
    api_key: str = ""
    base_url: str = "https://api.openai.com/v1"
    model: str = ""
    seed: int = 521

    @classmethod
    def from_env(cls) -> "Settings":
        load_local_env()
        variant = os.getenv("SERVICEMATE_VARIANT", "V11").strip() or "V11"
        if variant.isdigit():
            group_number = int(variant)
            if 108 <= group_number <= 136:
                variant = f"V{group_number - 107:02d}"
            elif 138 <= group_number <= 142:
                variant = f"V{group_number - 108:02d}"
        raw_failure_rate = os.getenv("SERVICEMATE_FAILURE_RATE")
        if raw_failure_rate in (None, "") and variant.upper().startswith("V"):
            try:
                challenge_number = (int(variant[1:]) - 1) % 5 + 1
            except ValueError:
                challenge_number = 0
            failure_rate = 0.2 if challenge_number == 4 else 0.0
        else:
            try:
                failure_rate = float(raw_failure_rate or "0")
            except ValueError as exc:
                raise ValueError("SERVICEMATE_FAILURE_RATE must be a number from 0 to 1") from exc
        if not 0 <= failure_rate <= 1:
            raise ValueError("SERVICEMATE_FAILURE_RATE must be between 0 and 1")
        return cls(
            variant=variant,
            domain=os.getenv("SERVICEMATE_DOMAIN", "apartment_society").strip(),
            failure_rate=failure_rate,
            api_key=os.getenv("SERVICEMATE_API_KEY", "").strip() or os.getenv("GROQ_API_KEY", "").strip(),
            base_url=os.getenv("SERVICEMATE_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/"),
            model=os.getenv("SERVICEMATE_MODEL", "openai/gpt-oss-20b"),
            seed=int(os.getenv("SERVICEMATE_SEED", "521")),
        )

