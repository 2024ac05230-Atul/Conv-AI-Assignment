"""Audit a saved evaluation JSONL against its original case plan."""
import argparse
from collections import Counter
import json
from pathlib import Path


def audit(plan, events):
    expected = {case["id"] for case in plan["cases"]}
    counts = Counter()
    fallback = set()
    passed = set()
    for event in events:
        case = event.get("test_case_id")
        if event.get("event") == "test_case_result":
            counts[case] += 1
            if event["status"] == "passed":
                passed.add(case)
        elif event.get("event") == "llm_call" and event.get("status") != "ok":
            fallback.add(case)
    return {
        "missing": sorted(expected - counts.keys()),
        "unexpected": sorted(counts.keys() - expected),
        "duplicates": sorted(case for case, count in counts.items() if count > 1),
        "passed_with_fallback": sorted(passed & expected & fallback),
        "passed_without_fallback": sorted((passed & expected) - fallback),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--plan", type=Path, default=Path("data/test_plan.json"))
    args = parser.parse_args()
    with args.log.open(encoding="utf-8") as source:
        result = audit(json.loads(args.plan.read_text(encoding="utf-8")),
                       (json.loads(line) for line in source if line.strip()))
    print(json.dumps(result, indent=2))
    return int(any(result[key] for key in ("missing", "unexpected", "duplicates")))


if __name__ == "__main__":
    raise SystemExit(main())
