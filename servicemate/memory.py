"""Stable, task-relevant ordering for facts offered to the planner."""
import re

STOP_WORDS = {"the", "you", "can", "my", "and", "what", "about", "me", "do", "to", "for"}


def terms(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.casefold())) - STOP_WORDS


def rank_facts(request: str, facts: list[tuple[str, str]]) -> list[tuple[str, str]]:
    query = terms(request)
    return sorted(facts, key=lambda fact: (len(query & terms(fact[1])), len(query & terms(fact[0]))), reverse=True)
