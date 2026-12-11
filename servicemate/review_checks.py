"""Independent workflow cases and controlled budget, memory and routing comparisons."""
import argparse
from contextlib import closing
from pathlib import Path
import json
import tempfile
from unittest.mock import patch

from .agent import ServiceMate
from .budget import INPUT, RESERVE, build_context
from .logging import EventLogger
from .memory import rank_facts
from .planner import OpenAICompatiblePlanner, RuleBasedPlanner
from .store import Store
from .tools import ServiceTools

DAY = "2026-12-22"
PROMPTS = Path(__file__).parent / "prompts"


def workflow_checks(root, logger):
    """The baseline uses the same intents, tools and reference memory. Only replanning differs."""
    results = []
    transcript = []
    for mode, adaptive in (("adaptive", True), ("fixed", False)):
        for i, (first, wanted, offer) in enumerate((
            ("08:00", "08:00", "09:00"),
            ("10:00", "09:30", "11:00"),
            ("12:00", "12:30", "13:00"),
            ("15:00", "15:00", "16:00"),
            ("17:00", "17:00", None),
            (None, "10:00", None),
        ), 1):
            logger.set_context(f"{mode}-W{i}", "workflow")
            with closing(Store(root / f"{mode}-{i}.sqlite")) as store:
                store.open_session("resident", "s", DAY)
                if first:
                    store.book("fixture", "Hall", DAY, first, "occupied")
                agent = ServiceMate(store, ServiceTools(store, logger), RuleBasedPlanner(), logger,
                                    find_alternatives=adaptive)
                req = f"Book Hall on {DAY} at {wanted}"
                initial = agent.handle_turn("resident", "s", req)
                turns = [(req, initial)]
                if offer:
                    followup = agent.handle_turn("resident", "s", "Book that slot")
                    turns.append(("Book that slot", followup))
                    consent = offer in initial and "Would you like" in followup and offer in followup
                    if consent:
                        turns.append(("yes", agent.handle_turn("resident", "s", "yes")))
                    passed = consent and store.counts("resident")["bookings"] == 1
                elif first:
                    passed = "not available" in initial and "later slot" not in initial
                    passed &= store.counts("resident")["bookings"] == 0
                else:
                    turns.append(("yes", agent.handle_turn("resident", "s", "yes")))
                    passed = "Would you like" in initial and store.counts("resident")["bookings"] == 1
                logger.emit("workflow_result", status="passed" if passed else "failed")
                results.append({"mode": mode, "case": i, "passed": bool(passed)})
                transcript.extend([f"{mode} W{i}", *(f"> {q}\n{a}" for q, a in turns), ""])
    return results, transcript


def reference_checks(root, logger):
    results = []
    for i, (facility, hour) in enumerate((("Hall", "08:00"), ("Clubhouse", "09:30"), ("Terrace", "16:00")), 1):
        logger.set_context(f"S{i}", "short_term_reference")
        with closing(Store(root / f"short-{i}.sqlite")) as store:
            store.open_session("resident", "one", DAY)
            store.open_session("other", "two", DAY)
            planner = RuleBasedPlanner()
            agent = ServiceMate(store, ServiceTools(store, logger), planner, logger)
            assert "is available" in agent.handle_turn("resident", "one", f"Check {facility} availability on {DAY} at {hour}")
            baseline = planner.plan("Book that slot").actions[0].slots
            assert not baseline
            foreign = agent.handle_turn("other", "two", "Book that slot")
            assert "I need the facility" in foreign
            # Start a new manager with the same authorized session.
            restarted = ServiceMate(store, ServiceTools(store, logger), planner, logger)
            reply = restarted.handle_turn("resident", "one", "Book that slot")
            assert f"{facility} is available" in reply and hour in reply and "Reply yes or no" in reply
            assert store.counts("resident")["bookings"] == 0
            logger.emit("short_memory_result", strategy="verified_offer", status="passed")
            logger.emit("short_memory_result", strategy="current_message_only", status="failed")
            results.append({"case": i, "verified_offer": True, "current_message_only": False,
                            "foreign_account_isolated": True})
    return results


def boundary_checks(logger):
    prompt_path = PROMPTS / "system_v3.txt"
    prompt = prompt_path.read_text(encoding="utf-8-sig")
    _, meta = build_context(prompt, "", {}, [], [])
    contents = "x" * (INPUT - meta["input_bound"])
    boundary = []
    for usage, overflow in ((INPUT - 1, False), (INPUT, False), (INPUT + 1, True)):
        logger.set_context(f"B{usage}", "mocked_provider_budget")
        planner = OpenAICompatiblePlanner("fixture", "https://api.groq.com/openai/v1",
                                          "openai/gpt-oss-20b", prompt_path, logger)
        payload = {"usage": {"prompt_tokens": usage, "completion_tokens": RESERVE},
                   "choices": [{"finish_reason": "stop", "message": {
                       "content": '{"actions":[{"intent":"clarify","slots":{}}]}'}}]}
        with patch("servicemate.planner._groq_completion", return_value=payload) as transport:
            plan = planner.plan(contents)
            assert transport.call_count == 1
        assert plan.model_id.endswith("fallback") == overflow
        with patch("servicemate.planner._groq_completion") as transport:
            too_large = planner.plan(contents + "xx")
            assert transport.call_count == 0 and too_large.model_id.endswith("budget_rejected")
        boundary.append({"mock_prompt_tokens": usage, "reserve": RESERVE, "rejected": overflow})
    return boundary


def memory_checks(logger):
    cases = [
        ("terrace booking", [("past request", "Booked Hall"), ("past request", "Booked Terrace")], 1),
        ("lift complaint", [("past request", "Created complaint for Lobby"), ("past request", "Created complaint for Lift")], 1),
        ("morning preference", [("preference", "evening"), ("preferred time", "morning")], 1),
        ("clubhouse event", [("past request", "Booked Terrace"), ("past request", "Booked Clubhouse")], 1),
        ("hall booking", [("past request", "Booked Hall"), ("past request", "Booked Terrace")], 0),
        ("lobby complaint", [("past request", "Created complaint for Lobby"), ("past request", "Created complaint for Lift")], 0),
        ("what do you remember about me", [("past request", "Booked Hall"), ("past request", "Booked Clubhouse")], 0),
        ("which preference", [("preference", "evening"), ("past request", "Booked Hall")], 0),
        ("most recent hall booking", [("past request", "Booked Hall on November 27"), ("past request", "Booked Hall on November 21")], 0),
        ("quiet terrace", [("preference", "quiet terrace"), ("past request", "Booked Hall")], 0),
        ("morning clubhouse preference", [("past request", "Booked Clubhouse for maintenance"), ("preference", "morning clubhouse")], 1),
        ("latest booking", [("past request", "Booked Hall"), ("past request", "Booked Terrace")], 0),
    ]
    outcomes = []
    for i, (query, facts, wanted) in enumerate(cases, 1):
        logger.set_context(f"M{i}", "memory_ranking")
        row = {"case": i, "fixed_first": wanted == 0,
               "relevance_first": rank_facts(query, facts)[0] == facts[wanted]}
        outcomes.append(row)
        for name in ("fixed_first", "relevance_first"):
            logger.emit("memory_strategy", strategy=name, status="passed" if row[name] else "failed")
    return outcomes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    dest = parser.parse_args().output
    dest.mkdir(parents=True, exist_ok=False)
    logger = EventLogger(dest / "review_run.jsonl")
    with tempfile.TemporaryDirectory() as tmp:
        result, lines = workflow_checks(Path(tmp), logger)
        references = reference_checks(Path(tmp), logger)
    boundary = boundary_checks(logger)
    memory = memory_checks(logger)
    assert sum(x["passed"] for x in result if x["mode"] == "adaptive") == 6
    assert sum(x["passed"] for x in result if x["mode"] == "fixed") == 2
    assert len(memory) == 12
    (dest / "workflow_console.txt").write_text("\n".join(lines), encoding="utf-8")
    (dest / "summary.json").write_text(
        json.dumps({"workflow": result, "mock_boundary": boundary, "memory_rank": memory, "references": references}, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Adaptive workflow 6/6; matching fixed workflow 2/6; ranking {sum(x['relevance_first'] for x in memory)}/{len(memory)} vs {sum(x['fixed_first'] for x in memory)}/{len(memory)}; mocked boundary passed.")


if __name__ == "__main__":
    main()
