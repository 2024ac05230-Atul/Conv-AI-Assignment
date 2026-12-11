"""Optional experimental guard around the released OpenAI-compatible planner."""
from dataclasses import replace
import re

from servicemate.models import Action, Intent
from servicemate.planner import OpenAICompatiblePlanner, extract_slots

READ_MEMORY = re.compile(r"what do you remember about me[.!?]?", re.I)
PREFERENCE = re.compile(r"(?:please )?(?:remember that i prefer .+|forget my preference)[.!?]?", re.I)
GROUNDED_KEYS = frozenset({"facility", "date", "time", "booking_id"})
BOOKING_INTENTS = frozenset({Intent.BOOK, Intent.CHECK_AVAILABILITY, Intent.CANCEL})


def grounded_actions(actions, message):
    """Only retain verified literal slot values from the current resident request.

    The application resolves exact verified-offer references before invoking the planner,
    and fills existing draft slots in its separate follow-up branch.
    """
    explicit = extract_slots(message)
    guarded = []
    for action in actions:
        if action.intent in BOOKING_INTENTS:
            slots = {k: v for k, v in action.slots.items()
                     if k not in GROUNDED_KEYS or explicit.get(k, "").casefold()==v.casefold()}
            guarded.append(Action(action.intent, slots))
        else:
            guarded.append(action)
    return tuple(guarded)


class GroundedPlanner(OpenAICompatiblePlanner):
    def plan(self, message):
        text=message.strip()
        if READ_MEMORY.fullmatch(text) or (PREFERENCE.fullmatch(text) and not re.search(r"\b(?:and|then)\b",text,re.I)):
            local=self.fallback.plan(text)
            if all(step.intent in (Intent.MEMORY_READ, Intent.MEMORY_SAVE, Intent.MEMORY_FORGET)
                   for step in local.actions):
                self.context=None
                self.logger.emit("llm_skipped",status="exact_memory_command")
                return replace(local,model_id="exact-memory-router")
        plan=super().plan(message)
        actions=grounded_actions(plan.actions,message)
        if actions!=plan.actions:
            self.logger.emit("agent_recovery",status="ungrounded_slots_removed",recovery="ask_for_missing_fields")
        return replace(plan,actions=actions)
