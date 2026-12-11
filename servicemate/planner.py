from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Protocol

from .logging import EventLogger
from .budget import build_context, units, FRAMING, INPUT, RESERVE
from .models import Action, Intent, TurnPlan


class Planner(Protocol):
    def plan(self, message: str) -> TurnPlan: ...
    def extract_followup_slots(self, message: str) -> dict[str, str]: ...


def extract_slots(message: str) -> dict[str, str]:
    text = message.strip()
    slots: dict[str, str] = {}
    date_match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", text)
    if not date_match:
        date_match = re.search(r"\b(\d{1,2}/\d{1,2}/20\d{2})\b", text)
    if date_match:
        value = date_match.group(1)
        try:
            if "/" in value:
                month, day, year = value.split("/")
                value = f"{year}-{int(month):02d}-{int(day):02d}"
            from datetime import date
            date.fromisoformat(value)
            slots["date"] = value
        except ValueError:
            pass

    time_match = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", text)
    if time_match:
        slots["time"] = f"{int(time_match.group(1)):02d}:{time_match.group(2)}"

    facility_match = re.search(r"\b(?!(?:a|the)\s)([A-Za-z][A-Za-z0-9_-]{0,29})\s+facility\b", text, re.I)
    if not facility_match:
        facility_match = re.search(r"\b(?:conference\s+)?facility\s+(?!on\b|at\b|for\b|in\b|and\b)([A-Za-z][A-Za-z0-9_-]{0,29})\b", text, re.I)
    if not facility_match:
        facility_match = re.search(r"\b(?:in|for)\s+(?:the\s+)?([A-Za-z][A-Za-z0-9_-]{0,29})\s+facility\b", text, re.I)
    for known in ("clubhouse", "hall", "terrace", "lobby", "lift"):
        if re.search(rf"\b{known}\b", text, re.I):
            slots["facility"] = known.title()
            break
    else:
        if facility_match:
            slots["facility"] = facility_match.group(1).title()

    booking_match = re.search(r"\b(BKG-[A-Z0-9-]{4,32})\b", text, re.I)
    if booking_match:
        slots["booking_id"] = booking_match.group(1).upper()

    if re.search(r"\b(?:water|garbage|noise|projector|air ?conditioning|ac|light|door|desk|chair|leak|heating)\b", text, re.I):
        slots["issue"] = text[:160]

    pref = re.search(r"\b(?:remember|save)(?:\s+that)?\s+(?:i\s+)?prefer(?:\s+that)?\s+(.+?)[.!?]*$", text, re.I)
    if pref:
        slots["fact_key"] = "preference"
        slots["fact_value"] = pref.group(1).strip()[:120]
    else:
        pref = re.search(r"\b(?:remember|save)(?:\s+that)?\s+my\s+preferred\s+([a-z_ ]{2,32})\s+is\s+(.+?)[.!?]*$", text, re.I)
        if pref:
            slots["fact_key"] = "preferred_" + re.sub(r"\s+", "_", pref.group(1).strip().lower())
            slots["fact_value"] = pref.group(2).strip()[:120]
    return slots


class RuleBasedPlanner:
    model_id = "rule-based-v1"
    prompt_version = "offline"

    def plan(self, message: str) -> TurnPlan:
        # Split only when the next clause starts with an independent supported request.
        parts = re.split(r"\s+(?:and|then)\s+(?=(?:check|book|reserve|cancel|raise|create|report|show|remember)\b)", message, flags=re.I)
        if 1 < len(parts) <= 3 and not re.search(r"\band book it\b", message, re.I):
            return TurnPlan(tuple(self._single(part).actions[0] for part in parts), model_id=self.model_id)
        return self._single(message)

    def _single(self, message: str) -> TurnPlan:
        text = message.strip()
        lower = text.lower()
        slots = extract_slots(text)
        if re.search(r"\bwhat\s+do\s+you\s+remember|what\s+have\s+you\s+saved|show\s+my\s+memory\b", lower):
            intent = Intent.MEMORY_READ
        elif re.match(r"^(?:please\s+)?forget\b", lower):
            intent = Intent.MEMORY_FORGET
            if re.search(r"\b(all|everything)\b", lower):
                slots["fact_key"] = ""
            elif re.search(r"\b(history|past\s+requests?|booking\s+history)\b", lower):
                slots["fact_key"] = "past_requests"
            elif "preference" in lower:
                slots["fact_key"] = "preference"
            else:
                fact = re.search(r"\bforget\s+(?:my\s+)?([a-z_]{2,32})", lower)
                if fact:
                    slots["fact_key"] = fact.group(1)
        elif slots.get("fact_key") and re.search(r"\b(?:remember|save)\b", lower):
            intent = Intent.MEMORY_SAVE
        elif re.search(r"\b(dues|outstanding balance|maintenance bill)\b", lower):
            intent = Intent.CHECK_DUES
        elif re.search(r"\b(cancel|cancell?ation)\b", lower):
            intent = Intent.CANCEL
        elif re.search(r"\b(complaints?|repair\s+(?:request|complaint)|report\s+(?:a\s+)?(?:broken|faulty|damaged))\b", lower):
            intent = Intent.RAISE_TICKET
        elif re.search(r"\b(book|reserve|schedule)\b", lower):
            intent = Intent.BOOK
        elif re.search(r"\b(available|availability|free\s+facility|check\s+(?:(?:the|a)\s+)?[a-z]+\s+facility|show\s+(?:(?:the|a)\s+)?[a-z]+\s+facility)\b", lower):
            intent = Intent.CHECK_AVAILABILITY
        elif re.search(r"\b(hello|hi|hey|help)\b", lower):
            intent = Intent.CLARIFY
        else:
            intent = Intent.OUT_OF_SCOPE
        return TurnPlan((Action(intent, slots),), model_id=self.model_id)

    def extract_followup_slots(self, message: str) -> dict[str, str]:
        return extract_slots(message)


class ReferencePlanner:
    """Resolve exact references only when the dialogue has a verified recent offer."""

    @staticmethod
    def resolve(message: str, offer: dict[str, str] | None) -> TurnPlan | None:
        if not re.fullmatch(r"(?:please )?(?:book|reserve) (?:it|that slot|that time)[.!]?", message, re.I):
            return None
        action = Action(Intent.BOOK, dict(offer or {}))
        return TurnPlan((action,), model_id="verified-offer-reference")


class SingleActionPlanner(RuleBasedPlanner):
    """Comparison baseline with one action per user turn."""

    model_id = "single-action-baseline"

    def plan(self, message: str) -> TurnPlan:
        plan = super().plan(message)
        return TurnPlan(plan.actions[:1], model_id=self.model_id)


DIRECT_DUES = re.compile(
    r"(?:please )?(?:check|show|tell me) (?:my )?(?:maintenance )?dues[.!?]?", re.I
)


class GroqRequestError(OSError):
    """Redacted SDK error; never contains a key or a user message."""


def _groq_completion(api_key: str, body: dict) -> dict:
    try:
        from groq import Groq, APIError
    except ImportError:
        raise GroqRequestError("Groq SDK missing: install groq") from None
    try:
        with Groq(api_key=api_key, timeout=45.0, max_retries=0) as client:
            return client.chat.completions.create(**body).model_dump()
    except APIError as exc:
        status = getattr(exc, "status_code", None)
        code = getattr(exc, "code", None)
        payload = getattr(exc, "body", None)
        if isinstance(payload, dict):
            error = payload.get("error", payload)
            if isinstance(error, dict):
                code = error.get("code") or code
        response = getattr(exc, "response", None)
        raw = getattr(response, "text", "") if response is not None else ""
        if isinstance(raw, str) and re.search(r"error code:\s*1010\b", raw, re.I):
            code = "cloudflare_1010"
        # Only log recognized machine-readable codes, never provider error text.
        allowed = {"cloudflare_1010", "model_permission_blocked_org", "model_permission_blocked_project",
                   "model_terms_required", "model_not_found", "model_decommissioned", "invalid_api_key",
                   "rate_limit_exceeded", "invalid_request_error", "permissions_error", "json_validate_failed"}
        label = f"HTTP {status}" if isinstance(status, int) else type(exc).__name__
        if isinstance(code, str) and code in allowed:
            label += f" ({code})"
        raise GroqRequestError(label) from None


class OpenAICompatiblePlanner:
    """Optional JSON planner using the Chat Completions-compatible HTTP interface."""

    def __init__(self, api_key: str, base_url: str, model: str, prompt_path: str | Path, logger: EventLogger, temperature: float = 0.1, route_dues: bool = False, model_recovery: bool = True):
        if not api_key or not model:
            raise ValueError("A model name and API key are required for live model mode")
        self.api_key, self.base_url, self.model = api_key, base_url.rstrip("/"), model
        self.prompt_path, self.logger = Path(prompt_path), logger
        self.fallback = RuleBasedPlanner()
        self.prompt_version = self.prompt_path.stem
        self.context = None
        self.temperature = temperature
        self.route_dues = route_dues
        self.model_recovery = model_recovery

    def plan(self, message: str) -> TurnPlan:
        prompt = self.prompt_path.read_text(encoding="utf-8")
        context = self.context
        self.context = None
        if context is None:
            context, meta = build_context(prompt, message, {}, [], [])
            self.logger.emit("context_budget", **meta)
        if context is None or units(prompt) + units(context) + FRAMING > INPUT:
            self.logger.emit("llm_skipped", model_id=self.model, status="budget_rejected")
            return TurnPlan((Action(Intent.CLARIFY),), model_id=self.model + ":budget_rejected")
        # A single explicit booking with an impossible ISO date needs a date follow-up.
        booking = re.fullmatch(
            r"(?:please\s+)?(?:book|reserve)\s+(?:the\s+)?(?:hall|clubhouse|terrace)"
            r"(?:\s+facility)?\s+on\s+20\d{2}-\d{2}-\d{2}\s+at\s+\d{1,2}:\d{2}[.!]?",
            message.strip(), re.I,
        )
        if booking and "date" not in extract_slots(message):
            self.logger.emit("llm_skipped", model_id=self.model, status="invalid_booking_date")
            return self.fallback.plan(message)
        if self.route_dues and DIRECT_DUES.fullmatch(message.strip()):
            self.logger.emit("llm_skipped", model_id=self.model, status="direct_dues")
            return TurnPlan((Action(Intent.CHECK_DUES),), model_id="direct-dues-router")
        return self._complete_plan(prompt, context, lambda: self.fallback.plan(message), "interpret")

    def choose_recovery_slot(self, candidates: list[str], occupied: list[str]) -> str | None:
        """Select a read-only probe from the workflow's allowlist, or stop."""
        if not self.model_recovery or not candidates:
            return candidates[0] if candidates else None
        prompt = (
            'Choose one remaining time to check for availability after the original slot was occupied. '
            'Prefer the earliest remaining time. Never book or infer availability. '
            'Respond with {"actions":[{"intent":"check_availability","slots":{"time":"HH:MM"}}]} '
            'or {"actions":[{"intent":"clarify","slots":{}}]} to stop.'
        )
        current = json.dumps({"remaining_times": candidates, "observed_occupied": occupied})
        context, meta = build_context(prompt, current, {}, [], [])
        self.logger.emit("context_budget", **meta)
        if context is None or units(prompt) + units(context) + FRAMING > INPUT:
            return candidates[0]
        plan = self._complete_plan(
            prompt, context,
            lambda: TurnPlan((Action(Intent.CHECK_AVAILABILITY, {"time": candidates[0]}),)),
            "slot_recovery",
        )
        action = plan.actions[0]
        if len(plan.actions) == 1 and action.intent is Intent.CLARIFY and not action.slots:
            return None
        choice = action.slots.get("time")
        if (len(plan.actions) == 1 and action.intent is Intent.CHECK_AVAILABILITY
                and set(action.slots) == {"time"} and choice in candidates):
            return choice
        self.logger.emit("replan", status="decision_rejected", recovery="invalid_model_action")
        return candidates[0]

    def _complete_plan(self, prompt, context, fallback_plan, phase: str) -> TurnPlan:
        body = {
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": 400,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": prompt},
                {"role": "user", "content": context},
            ],
        }
        if self.base_url == "https://api.groq.com/openai/v1" and self.model in {"openai/gpt-oss-20b", "openai/gpt-oss-120b"}:
            body.pop("max_tokens")
            body.update(max_completion_tokens=400, reasoning_effort="low", include_reasoning=False)
        req = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        started = time.perf_counter()
        usage = {}
        try:
            if self.base_url == "https://api.groq.com/openai/v1":
                result = _groq_completion(self.api_key, body)
            else:
                with urllib.request.urlopen(req, timeout=45) as response:
                    result = json.loads(response.read().decode("utf-8"))
            elapsed = round((time.perf_counter() - started) * 1000)
            if not isinstance(result, dict) or not isinstance(result.get("usage"), dict):
                raise ValueError("Missing measured usage")
            usage = {key: value for key, value in result["usage"].items() if type(value) is int and value >= 0}
            if not all(isinstance(usage.get(k), int) and usage[k] >= 0 for k in ("prompt_tokens", "completion_tokens")):
                raise ValueError("Missing measured usage")
            if usage["prompt_tokens"] > INPUT or usage["completion_tokens"] > RESERVE:
                raise ValueError("Provider exceeded context budget")
            choice = result["choices"][0]
            if not isinstance(choice, dict) or choice.get("finish_reason") == "length":
                raise ValueError("Truncated model output")
            content = choice["message"]["content"]
            decoded = json.loads(content)
            if not isinstance(decoded, dict) or set(decoded) != {"actions"} or not isinstance(decoded["actions"], list):
                raise ValueError("Expected JSON object with actions array")
            actions = tuple(Action.from_dict(item) for item in decoded["actions"])
            plan = TurnPlan(actions, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0),
                            self.model, self.prompt_version)
            self.logger.emit("llm_call", model_id=self.model, prompt_version=self.prompt_version,
                             input_tokens=plan.input_tokens, output_tokens=plan.output_tokens,
                             latency_ms=elapsed, status="ok", temperature=self.temperature, budget_status="verified_usage", phase=phase)
            return plan
        except (OSError, urllib.error.URLError, KeyError, IndexError, TypeError, ValueError) as exc:
            self.logger.emit("llm_call", model_id=self.model, prompt_version=self.prompt_version,
                             latency_ms=round((time.perf_counter() - started) * 1000),
                             status="fallback", recovery=type(exc).__name__, phase=phase,
                             input_tokens=usage.get("prompt_tokens"), output_tokens=usage.get("completion_tokens"),
                             temperature=self.temperature,
                             budget_status=("exceeded" if (usage.get("prompt_tokens") or 0)>INPUT or (usage.get("completion_tokens") or 0)>RESERVE else "not_verified"),
                             error_class=(str(exc) if isinstance(exc, GroqRequestError) else
                                          f"HTTP {exc.code}" if isinstance(exc, urllib.error.HTTPError) else type(exc).__name__))
            fallback = fallback_plan()
            return TurnPlan(fallback.actions, model_id=self.model + ":fallback",
                            prompt_version=self.prompt_version)

    def extract_followup_slots(self, message: str) -> dict[str, str]:
        return extract_slots(message)

