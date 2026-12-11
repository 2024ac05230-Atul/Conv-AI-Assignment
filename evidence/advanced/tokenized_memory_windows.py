"""Compare literal recent-turn windows with the production typed offer summary."""
from contextlib import closing
from pathlib import Path
import argparse
import json
import re
import tempfile

import tiktoken
from tokenizers import Tokenizer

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


def window_offer(turns):
    for request, reply in reversed(turns):
        match = OFFER.fullmatch(reply)
        if match:
            return match.groupdict()
        if request in (HALL, TERRACE, UNAVAILABLE):
            return None
    return None


def measure(case_id, mode, prior, expected, db, log, qwen, harmony):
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
        payload = json.dumps(retained, ensure_ascii=False, separators=(",", ":"))
        units = len(payload.encode("utf-8"))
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
                "qwen_tokens": len(qwen.encode(payload, add_special_tokens=False).ids),
                "harmony_tokens": len(harmony.encode(payload)), "write_count": 0, "expected_facility": expected, "synthetic_reply": reply}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--qwen-tokenizer", type=Path, required=True)
    args = parser.parse_args()
    qwen = Tokenizer.from_file(str(args.qwen_tokenizer))
    harmony = tiktoken.get_encoding("o200k_harmony")
    dest = args.output
    dest.mkdir(parents=True, exist_ok=False)
    log = EventLogger(dest / "events.jsonl")
    rows = []
    modes = ("window_2", "window_4", "typed_summary")
    with tempfile.TemporaryDirectory() as tmp:
        for case_id, prior, expected in CASES:
            for mode in modes:
                log.set_context(case_id, mode)
                rows.append(measure(case_id, mode, prior, expected, Path(tmp) / f"{case_id}-{mode}.sqlite", log, qwen, harmony))
    summary = {}
    for mode in modes:
        group = [row for row in rows if row["strategy"] == mode]
        summary[mode] = {"passed": sum(row["passed"] for row in group), "total": len(group),
                         **{f"mean_{name}": round(sum(row[name] for row in group)/len(group), 2)
                            for name in ("retained_utf8_bytes","qwen_tokens","harmony_tokens")}}
    (dest / "observations.json").write_text(json.dumps(rows, indent=2)+"\n",encoding="utf-8")
    (dest / "summary.json").write_text(json.dumps(summary, indent=2)+"\n",encoding="utf-8")
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
