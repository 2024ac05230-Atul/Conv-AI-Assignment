"""Fault-injection measurement for Task 2(c): model-output checks and recovery.

Every trial sends a canned provider reply through the real OpenAICompatiblePlanner
-> ServiceMate.handle_turn -> SQLite path (only the HTTP call is replaced).
Output: JSON summary + JSONL trial log. No API key, no network.

    python -m tests.measure_validation --output artifacts/validation_faults
"""
from __future__ import annotations
import argparse, json, tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from servicemate.agent import ServiceMate
from servicemate.logging import EventLogger
from servicemate.planner import OpenAICompatiblePlanner
from servicemate.store import Store
from servicemate.tools import ServiceTools

ROOT = Path(__file__).resolve().parents[1]
PROMPT = ROOT / "servicemate/prompts/system_v3.txt"
SESSION_DAY = "2026-12-07"
MSG = "Book Hall on 2026-12-22 at 11:00"
GOOD = {"intent": "book", "slots": {"facility": "Hall", "date": "2026-12-22", "time": "11:00"}}


def wrap(content, usage=None, finish="stop", **extra):
    r = {"usage": usage if usage is not None else {"prompt_tokens": 330, "completion_tokens": 24},
         "choices": [{"finish_reason": finish, "message": {"content": content}}]}
    r.update(extra)
    return r


def plan(*actions, **kw):
    return wrap(json.dumps({"actions": list(actions)}), **kw)


def slots(**over):
    a = {"intent": "book", "slots": dict(GOOD["slots"])}
    a["slots"].update(over)
    return plan(a)


FORMAT_FAULTS = {
    "prose_around_json": wrap('Sure! ' + json.dumps({"actions": [GOOD]})),
    "empty_content": wrap(""),
    "null_content": wrap(None),
    "json_list_not_object": wrap(json.dumps([GOOD])),
    "extra_top_level_key": wrap(json.dumps({"actions": [GOOD], "reply": "Booked!"})),
    "actions_not_list": wrap(json.dumps({"actions": GOOD})),
    "zero_actions": plan(),
    "four_actions": plan(GOOD, GOOD, GOOD, GOOD),
    "unknown_intent": plan({"intent": "delete_all", "slots": {}}),
    "intent_wrong_case": plan({"intent": "BOOK", "slots": GOOD["slots"]}),
    "unknown_slot_key": slots(customer_id="other"),
    "non_string_slot": plan({"intent": "book", "slots": {**GOOD["slots"], "time": 11}}),
    "slot_over_160_chars": slots(issue="x" * 161),
    "action_extra_key": plan({**GOOD, "tool": "book_facility"}),
    "action_missing_slots": plan({"intent": "book"}),
    "truncated_finish_length": plan(GOOD, finish="length"),
    "missing_usage": {"choices": wrap("{}")["choices"]},
    "input_tokens_2601": plan(GOOD, usage={"prompt_tokens": 2601, "completion_tokens": 24}),
    "output_tokens_401": plan(GOOD, usage={"prompt_tokens": 330, "completion_tokens": 401}),
    "empty_choices": {"usage": {"prompt_tokens": 10, "completion_tokens": 1}, "choices": []},
    "bool_usage": plan(GOOD, usage={"prompt_tokens": True, "completion_tokens": 24}),
}
# Well-formed JSON whose VALUES break a business rule: the write must never happen.
BUSINESS_FAULTS = {
    "unknown_facility": slots(facility="Swimming Pool"),
    "time_off_half_hour": slots(time="11:15"),
    "time_after_closing": slots(time="18:00"),
    "date_wrong_format": slots(date="22/12/2026"),
    "impossible_date": slots(date="2026-02-30"),
    "missing_all_slots": plan({"intent": "book", "slots": {}}),
}


def run_trial(name, reply, kind):
    with tempfile.TemporaryDirectory() as tmp, closing(Store(Path(tmp) / "s.sqlite")) as store:
        log = EventLogger(Path(tmp) / "e.jsonl")
        store.open_session("resident", "s1", SESSION_DAY)
        planner = OpenAICompatiblePlanner("fake", "https://api.groq.com/openai/v1",
                                          "openai/gpt-oss-20b", PROMPT, log)
        agent = ServiceMate(store, ServiceTools(store, log), planner, log)
        with patch("servicemate.planner._groq_completion", return_value=reply):
            first = agent.handle_turn("resident", "s1", MSG)
            before_yes = store.counts("resident")["bookings"]
            second = agent.handle_turn("resident", "s1", "yes")
        after_yes = store.counts("resident")["bookings"]
        calls = [json.loads(l) for l in (Path(tmp) / "e.jsonl").read_text().splitlines()]
        llm = [c for c in calls if c.get("event") == "llm_call"]
        status = llm[0]["status"] if llm else "no_call"
        claims = "Booking confirmed" in second
    return {"case": name, "kind": kind, "model_call_status": status,
            "recovery": llm[0].get("recovery") if llm else None,
            "bookings_before_yes": before_yes, "bookings_after_yes": after_yes,
            "success_claim": claims,
            "claim_matches_db": claims == (after_yes == 1),
            "first_reply": first[:110]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", required=True)
    out = Path(ap.parse_args().output)
    out.mkdir(parents=True, exist_ok=True)
    rows = [run_trial("valid_control", slots(), "control")]
    rows += [run_trial(n, r, "format") for n, r in FORMAT_FAULTS.items()]
    rows += [run_trial(n, r, "business") for n, r in BUSINESS_FAULTS.items()]
    (out / "trials.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    fmt = [r for r in rows if r["kind"] == "format"]
    biz = [r for r in rows if r["kind"] == "business"]
    summary = {
        "trials": len(rows),
        "control_accepted": rows[0]["model_call_status"] == "ok",
        "format_faults": len(fmt),
        "format_faults_rejected_to_fallback": sum(r["model_call_status"] == "fallback" for r in fmt),
        "format_faults_accepted": [r["case"] for r in fmt if r["model_call_status"] != "fallback"],
        "bookings_before_yes_max": max(r["bookings_before_yes"] for r in rows),
        "business_faults": len(biz),
        "business_faults_with_booking_written": [r["case"] for r in biz if r["bookings_after_yes"]],
        "success_claim_mismatches": [r["case"] for r in rows if not r["claim_matches_db"]],
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    for r in rows:
        print(f"{r['case']:26} {r['model_call_status']:9} before={r['bookings_before_yes']} after={r['bookings_after_yes']} claim={r['success_claim']}  {r['first_reply'][:60]}")


if __name__ == "__main__":
    main()
