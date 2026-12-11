from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from typing import Any

from .logging import EventLogger
from .budget import build_context
from .memory import rank_facts
from pathlib import Path
from .models import Action, Intent, TurnPlan
from .planner import Planner, ReferencePlanner
from .store import Store, StoreError
from .tools import ServiceTools, TransientBackendError


class ServiceMate:
    def __init__(self, store: Store, tools: ServiceTools, planner: Planner, logger: EventLogger,
                 variant: str = "V11", find_alternatives: bool = True):
        self.store, self.tools, self.planner, self.logger = store, tools, planner, logger
        self.variant = variant
        self.find_alternatives = find_alternatives

    def handle_turn(self, customer_id: str, session_id: str, message: str) -> str:
        text = message.strip()
        if not text:
            return "Please tell me what you need help with."
        pending = self.store.pending_for_session(customer_id, session_id)
        state = self.store.get_state(customer_id, session_id)
        # Persist only bounded, typed outcomes. Free text and preference values stay out of history.
        history = list(state.get("recent_steps", []))
        workflow = {key: value for key, value in state.items() if key != "recent_steps"}
        system = getattr(self.planner, 'prompt_path', Path(__file__).parent / 'prompts/system_v2.txt').read_text(encoding='utf-8')
        facts = rank_facts(text, self.store.read_memory(customer_id))
        context, meta = build_context(system, text, workflow, facts, history)
        self.logger.emit('context_budget', **meta, variant=self.variant)
        if context is None:
            return 'Your request exceeds the context budget. Please shorten it; nothing was changed.'

        if re.match(r"^(?:please\s+)?forget\b", text, re.I):
            if pending:
                self.store.settle_pending(pending["action_id"], customer_id, "cancelled")
            state.pop("consent_pending", None)
            state.pop("draft_action", None)
            state["queued_actions"] = []
            self.store.set_state(customer_id, session_id, state)
            pending = None

        if pending:
            answer = self._confirmation(text)
            if answer is None:
                return "A change is waiting for confirmation. Reply yes to proceed or no to cancel it."
            if answer is False:
                self.store.settle_pending(pending["action_id"], customer_id, "cancelled")
                self.logger.emit("confirmation", status="declined", variant=self.variant)
                reply = "I cancelled the proposed change. Nothing was changed."
            else:
                reply = self._commit_pending(customer_id, pending)
            state = self.store.get_state(customer_id, session_id)
            return self._append(reply, self._drain_queue(customer_id, session_id, state))

        if state.get("consent_pending"):
            answer = self._confirmation(text)
            if answer is None:
                return "I will only save that preference with your permission. Reply yes to save or no to discard it."
            consent = state.pop("consent_pending")
            if answer:
                self.store.save_memory(customer_id, consent["fact_key"], consent["fact_value"])
                self.logger.emit("memory_write", status="consented", variant=self.variant)
                reply = "I saved that preference for this account. You can ask me to forget it at any time."
            else:
                self.logger.emit("memory_write", status="declined", variant=self.variant)
                reply = "I did not save that preference."
            self.store.set_state(customer_id, session_id, state)
            return self._append(reply, self._drain_queue(customer_id, session_id, state))

        draft = state.pop("draft_action", None)
        if draft:
            slots = dict(draft["slots"])
            slots.update(self.planner.extract_followup_slots(text))
            action = Action(Intent(draft["intent"]), slots)
            state["active_action"] = self._action_data(action)
            self.store.set_state(customer_id, session_id, state)
            return self._append(self._process_action(customer_id, session_id, action, state),
                                self._drain_queue(customer_id, session_id, state))

        plan = ReferencePlanner.resolve(text, state.get("last_offer"))
        if plan is None:
            if hasattr(self.planner, 'context'):
                self.planner.context = context
            plan = self.planner.plan(text)
        else:
            self.logger.emit("llm_skipped", status="grounded_reference")
        self.logger.emit("plan", model_id=plan.model_id, prompt_version=plan.prompt_version,
                         input_tokens=plan.input_tokens, output_tokens=plan.output_tokens,
                         intent=",".join(action.intent.value for action in plan.actions), variant=self.variant)
        state["queued_actions"] = [self._action_data(action) for action in plan.actions]
        self.store.set_state(customer_id, session_id, state)
        return self._drain_queue(customer_id, session_id, state)

    @staticmethod
    def _action_data(action: Action) -> dict[str, Any]:
        return {"intent": action.intent.value, "slots": action.slots}

    @staticmethod
    def _confirmation(text: str) -> bool | None:
        normalized = re.sub(r"[.!\s]+$", "", text.strip().lower())
        if normalized in {"yes", "y", "confirm", "confirmed", "go ahead", "proceed"}:
            return True
        if normalized in {"no", "n", "cancel", "stop", "don't", "do not"}:
            return False
        return None

    @staticmethod
    def _append(first: str, second: str) -> str:
        return first if not second else first + "\n" + second

    def _drain_queue(self, customer_id: str, session_id: str, state: dict[str, Any]) -> str:
        replies: list[str] = []
        queue = state.get("queued_actions", [])
        while queue and not (self.store.pending_for_session(customer_id, session_id) or state.get("consent_pending") or state.get("draft_action")):
            current = queue.pop(0)
            action = Action(Intent(current["intent"]), current.get("slots", {}))
            state["queued_actions"] = queue
            state["active_action"] = current
            reply = self._process_action(customer_id, session_id, action, state)
            queue = state.get("queued_actions", [])
            if action.intent not in (Intent.MEMORY_SAVE, Intent.MEMORY_READ, Intent.MEMORY_FORGET):
                recent = state.get("recent_steps", [])
                if state.get("draft_action"):
                    outcome = "missing details"
                elif self.store.pending_for_session(customer_id, session_id):
                    outcome = "awaiting confirmation"
                else:
                    outcome = "returned to resident"
                state["recent_steps"] = (recent + [f"{action.intent.value}: {outcome}"])[-6:]
            if reply:
                replies.append(reply)
            if self.store.pending_for_session(customer_id, session_id) or state.get("consent_pending") or state.get("draft_action"):
                break
        state.pop("active_action", None)
        # An action such as forget may replace the remaining queue.
        self.store.set_state(customer_id, session_id, state)
        return "\n".join(replies)

    def _process_action(self, customer_id: str, session_id: str, action: Action,
                        state: dict[str, Any]) -> str:
        intent, slots = action.intent, dict(action.slots)
        if intent is Intent.CHECK_DUES:
            try:
                row = self.tools.check_dues(customer_id)
            except TransientBackendError:
                return "I could not retrieve dues after three attempts. I will not guess the amount."
            if row is None:
                return "No dues record was found for this account. I cannot verify a balance."
            return f"Your outstanding maintenance dues for {row['period']} are INR {row['amount_paise']/100:.2f}."
        if intent in (Intent.BOOK, Intent.CHECK_AVAILABILITY):
            state.pop("last_offer", None)
            missing = [key for key in ("facility", "date", "time") if not slots.get(key)]
            if missing:
                state["draft_action"] = self._action_data(action)
                self.store.set_state(customer_id, session_id, state)
                labels = {"facility": "facility", "date": "date (YYYY-MM-DD)", "time": "time (HH:MM)"}
                return "I need the " + ", ".join(labels[key] for key in missing) + " to continue."
            try:
                available, _ = self.tools.check_availability(slots["facility"], slots["date"], slots["time"])
            except TransientBackendError:
                self.logger.emit("agent_recovery", recovery="stop_after_tool_failures", variant=self.variant)
                return "I could not verify availability after three attempts. I have not made a booking. Please try again later."
            except StoreError as exc:
                return f"I could not check that request: {exc}. No change was made. Please adjust the request and try again."
            if not available:
                reply = f"{slots['facility']} is not available at {slots['date']} {slots['time']}. I have not booked it."
                if intent is Intent.BOOK and self.find_alternatives:
                    offer = self._find_later_slot(slots)
                    if offer:
                        state["last_offer"] = offer
                        reply = self._append(reply, f"A later slot is available at {offer['time']}. Ask to book it if that time works for you.")
                    else:
                        reply = self._append(reply, "No other slot was free after that time on this date. Try an earlier time or another date.")
                return reply
            if intent is Intent.CHECK_AVAILABILITY:
                state["last_offer"] = {key: slots[key] for key in ("facility", "date", "time")}
                return f"{slots['facility']} is available on {slots['date']} at {slots['time']}."
            action_id = self.store.create_pending(customer_id, session_id, "book", slots)
            self.logger.emit("confirmation", status="requested", variant=self.variant)
            return (f"{slots['facility']} is available on {slots['date']} at {slots['time']} for one hour. "
                    "Would you like me to book it? Reply yes or no.")

        if intent is Intent.CANCEL:
            booking_id = slots.get("booking_id", "")
            if not booking_id:
                state["draft_action"] = self._action_data(action)
                self.store.set_state(customer_id, session_id, state)
                return "Please provide the booking ID you want to cancel."
            try:
                owned = self.tools.can_cancel(customer_id, booking_id)
            except TransientBackendError:
                return "I could not verify that booking after three attempts. I have not cancelled anything."
            if not owned:
                return "I could not find an active booking with that ID on this account. Nothing was changed."
            self.store.create_pending(customer_id, session_id, "cancel", {"booking_id": booking_id})
            self.logger.emit("confirmation", status="requested", variant=self.variant)
            return f"Please confirm: cancel booking {booking_id}? Reply yes or no."

        if intent is Intent.RAISE_TICKET:
            missing = [key for key in ("facility", "issue") if not slots.get(key)]
            if missing:
                state["draft_action"] = self._action_data(action)
                self.store.set_state(customer_id, session_id, state)
                labels = {"facility": "facility", "issue": "what needs repair"}
                return "Please tell me the " + " and ".join(labels[key] for key in missing) + "."
            try:
                self.store.facility_id(slots["facility"])
            except StoreError:
                return "That facility is not in this society facility directory. No complaint was created."
            self.store.create_pending(customer_id, session_id, "complaint", slots)
            self.logger.emit("confirmation", status="requested", variant=self.variant)
            return f"Please confirm: create a complaint for {slots['facility']}: {slots['issue']}? Reply yes or no."

        if intent is Intent.MEMORY_READ:
            facts = self.store.read_memory(customer_id)
            if not facts:
                return "I do not have any saved preferences or past-request memory for this account."
            return "I remember: " + "; ".join(f"{key.replace('_', ' ')}: {value}" for key, value in facts)

        if intent is Intent.MEMORY_SAVE:
            key, value = slots.get("fact_key", ""), slots.get("fact_value", "")
            if not key or not value:
                return "Tell me the preference you want me to remember, for example: ‘Remember that I prefer a quiet facility.’"
            if len(key) > 40 or len(value) > 120:
                return "That preference is too long to save. Please shorten it."
            state["consent_pending"] = {"fact_key": key, "fact_value": value}
            self.store.set_state(customer_id, session_id, state)
            self.logger.emit("memory_write", status="consent_requested", variant=self.variant)
            return f"May I save that you prefer {value} for this account? Reply yes or no."

        if intent is Intent.MEMORY_FORGET:
            key = slots.get("fact_key", "")
            removed = self.store.forget_memory(customer_id, key)
            consent = state.get("consent_pending")
            if consent and (not key or consent.get("fact_key") == key):
                state.pop("consent_pending", None)
            queued = state.get("queued_actions", [])
            state["queued_actions"] = [item for item in queued if not (
                item.get("intent") == Intent.MEMORY_SAVE.value and
                (not key or item.get("slots", {}).get("fact_key") == key))]
            state.pop("draft_action", None)
            self.store.set_state(customer_id, session_id, state)
            self.logger.emit("memory_delete", status="deleted" if removed else "not_found", variant=self.variant)
            if removed:
                return "I forgot that saved fact and removed it from this account's memory."
            return "I did not find that fact or past request in this account's memory."

        if intent is Intent.OUT_OF_SCOPE:
            return "I can help with clubhouse/facility bookings, maintenance dues, cancellations, and complaints. I cannot help with that request."

        return "I can help with facility bookings, maintenance dues, complaints, and saved preferences. What would you like to do?"

    def _find_later_slot(self, slots: dict[str, str]) -> dict[str, str] | None:
        start = datetime.fromisoformat(f"{slots['date']}T{slots['time']}")
        close = start.replace(hour=17, minute=0)
        remaining = [slot.strftime("%H:%M") for slot in
                     (start + timedelta(minutes=offset) for offset in (30, 60, 90))
                     if slot <= close]
        occupied = [slots["time"]]
        choose = getattr(self.planner, "choose_recovery_slot", None)
        while remaining:
            hour = choose(remaining, occupied) if choose else remaining[0]
            if hour not in remaining:
                break
            remaining.remove(hour)
            try:
                self.logger.emit("replan", tool="check_availability", recovery="next_candidate")
                available, _ = self.tools.check_availability(slots["facility"], slots["date"], hour)
            except (TransientBackendError, StoreError):
                self.logger.emit("observation", tool="check_availability", status="unverified")
                break
            self.logger.emit("observation", tool="check_availability", status="available" if available else "occupied")
            if available:
                self.logger.emit("agent_recovery", recovery="suggest_alternative_slot", variant=self.variant)
                return {"facility": slots["facility"], "date": slots["date"], "time": hour}
            occupied.append(hour)
        return None

    def _commit_pending(self, customer_id: str, pending: Any) -> str:
        action_id, kind = pending["action_id"], pending["kind"]
        try:
            payload = json.loads(pending["payload_json"])
            if kind == "book":
                booking_id = self.tools.book_facility(customer_id, payload["facility"], payload["date"], payload["time"], action_id)
                self.store.settle_pending(action_id, customer_id, "confirmed")
                self.logger.emit("tool_outcome", tool="book_facility", status="confirmed", variant=self.variant)
                return f"Booking confirmed. Your booking ID is {booking_id}."
            if kind == "cancel":
                ok = self.tools.cancel_booking(customer_id, payload["booking_id"])
                if not ok:
                    self.store.settle_pending(action_id, customer_id, "cancelled")
                    return "I could not cancel that booking because it is no longer active on this account."
                self.store.settle_pending(action_id, customer_id, "confirmed")
                self.logger.emit("tool_outcome", tool="cancel_booking", status="confirmed", variant=self.variant)
                return f"Booking {payload['booking_id']} is cancelled."
            if kind == "complaint":
                complaint_id = self.tools.raise_complaint(customer_id, payload["facility"], payload["issue"], action_id)
                self.store.settle_pending(action_id, customer_id, "confirmed")
                self.logger.emit("tool_outcome", tool="create_complaint", status="created", variant=self.variant)
                return f"Complaint created. Its ID is {complaint_id}."
        except TransientBackendError:
            self.store.settle_pending(action_id, customer_id, "cancelled")
            self.logger.emit("agent_recovery", recovery="pending_write_failed", variant=self.variant)
            return "The service is still unavailable after three attempts. The change did not complete; please try again later."
        except (StoreError, KeyError, TypeError, ValueError):
            self.store.settle_pending(action_id, customer_id, "cancelled")
            return "I could not complete that change because the record changed or failed validation. No success was recorded."
        self.store.settle_pending(action_id, customer_id, "cancelled")
        return "I could not identify the pending change. Nothing was changed."

