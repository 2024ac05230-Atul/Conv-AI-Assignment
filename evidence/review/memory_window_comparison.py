"""Compare literal recent-turn windows with the production typed offer summary."""
from contextlib import closing
from pathlib import Path
import argparse
import json
import re
import tempfile

from servicemate.agent import ServiceMate
from servicemate.logging import EventLogger
from servicemate.planner import RuleBasedPlanner
from servicemate.store import Store
from servicemate.tools import ServiceTools

DATE = "2026-12-22"
HALL = f"Check Hall availability on {DATE} at 10:00"
TERRACE = f"Check Terrace availability on {DATE} at 11:00"
UNAVAILABLE = f"Check Terrace availability on {DATE} at 14:00"
DUES = "Check my dues"
HELP = "What can you help with?"
OFFER = re.compile(r"^(?P<facility>Hall|Clubhouse|Terrace) is available on (?P<date>\d{4}-\d{2}-\d{2}) at (?P<time>\d{2}:\d{2})\.$")

CASES = (
    ("immediate", [HALL], "Hall"),
    ("one_intervening_turn", [HALL, DUES], "Hall"),
    ("two_intervening_turns", [HALL, DUES, HELP], "Hall"),
    ("four_intervening_turns", [HALL, DUES, HELP, DUES, HELP], "Hall"),
    ("renewed_offer", [HALL, DUES, TERRACE, HELP], "Terrace"),
    ("invalidated_offer", [HALL, UNAVAILABLE], None),
    ("no_prior_offer", [DUES, HELP], None),
    ("return_after_five_turns", [TERRACE, DUES, HELP, DUES, HELP, DUES], "Terrace"),
)


CLUB = f"Check Clubhouse availability on {DATE} at 09:00"

# Held-out set: written after the strategies were fixed, using a different facility order,
# longer gaps and a replaced offer. No strategy was changed after seeing these results.
CASES_HELDOUT = (
    ("h1_immediate_terrace", [TERRACE], "Terrace"),
    ("h2_three_intervening", [CLUB, DUES, HELP, DUES], "Clubhouse"),
    ("h3_replaced_then_one_turn", [HALL, TERRACE, DUES], "Terrace"),
    ("h4_invalidated_after_clubhouse", [CLUB, UNAVAILABLE], None),
    ("h5_no_offer_help_only", [HELP], None),
    ("h6_six_intervening", [HALL, DUES, HELP, DUES, HELP, DUES, HELP], "Hall"),
    ("h7_replaced_then_four_turns", [TERRACE, HALL, DUES, HELP, DUES, HELP], "Hall"),
    ("h8_one_intervening_clubhouse", [CLUB, DUES], "Clubhouse"),
)


def window_offer(turns):
    for request, reply in reversed(turns):
        match = OFFER.fullmatch(reply)
        if match:
            return match.groupdict()
        if request in (HALL, TERRACE, UNAVAILABLE):
            return None
    return None


def measure(case_id, mode, prior, expected, db, log):
    with closing(Store(db)) as store:
        resident = "synthetic-demo"
        store.seed_demo_dues(resident)
        store.open_session(resident, "session", DATE)
        store.book("fixture", "Terrace", DATE, "14:00", "fixture")
        agent = ServiceMate(store, ServiceTools(store, log), RuleBasedPlanner(), log)
        turns = [(text, agent.handle_turn(resident, "session", text)) for text in prior]
        state = store.get_state(resident, "session")
        if mode in ("window_2", "window_4"):
            retained = turns[-int(mode[-1]):]
            offer = window_offer(retained)
            if offer:
                state["last_offer"] = offer
            else:
                state.pop("last_offer", None)
            store.set_state(resident, "session", state)
        else:
            retained = state.get("last_offer") or {}
        # Compare strategy-specific retained data, excluding state shared by all variants.
        units = len(json.dumps(retained, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        reply = agent.handle_turn(resident, "session", "Book that slot")
        pending = store.pending_for_session(resident, "session")
        no_write = store.counts(resident)["bookings"] == 0
        if expected:
            preserved = bool(pending and json.loads(pending["payload_json"])["facility"] == expected
                             and "Reply yes or no" in reply)
        else:
            preserved = pending is None and "I need the facility" in reply
        assert no_write
        return {"case": case_id, "strategy": mode, "passed": preserved, "retained_utf8_bytes": units,
                "write_count": 0, "expected_facility": expected, "synthetic_reply": reply}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--heldout", action="store_true", help="Run the held-out dialogue set instead of the design set")
    args = parser.parse_args()
    dest = args.output
    cases = CASES_HELDOUT if args.heldout else CASES
    dest.mkdir(parents=True, exist_ok=False)
    log = EventLogger(dest / "events.jsonl")
    rows = []
    modes = ("window_2", "window_4", "typed_summary")
    with tempfile.TemporaryDirectory() as tmp:
        for case_id, prior, expected in cases:
            for mode in modes:
                log.set_context(case_id, mode)
                rows.append(measure(case_id, mode, prior, expected, Path(tmp) / f"{case_id}-{mode}.sqlite", log))
    summary = {}
    for mode in modes:
        group = [row for row in rows if row["strategy"] == mode]
        summary[mode] = {"passed": sum(row["passed"] for row in group), "total": len(group),
                         "mean_retained_utf8_bytes": round(sum(row["retained_utf8_bytes"] for row in group)/len(group), 2)}
    (dest / "observations.json").write_text(json.dumps(rows, indent=2)+"\n",encoding="utf-8")
    (dest / "summary.json").write_text(json.dumps(summary, indent=2)+"\n",encoding="utf-8")
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
