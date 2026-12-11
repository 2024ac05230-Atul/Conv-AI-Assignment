"""Run paired v3 hosted trials and derive router metrics from the raw event logs."""
import argparse
from collections import Counter
import json
from pathlib import Path
import statistics
from time import perf_counter

from servicemate.config import Settings
from servicemate.evaluate import evaluate


def read_events(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line]


def metrics(log):
    entries = read_events(log)
    calls = [row for row in entries if row["event"] == "llm_call"]
    successful = [row for row in calls if row.get("status") == "ok"]
    measured = [row for row in calls if type(row.get("input_tokens")) is int and type(row.get("output_tokens")) is int]
    scenarios = {row["test_case_id"]: row["status"] for row in entries if row["event"] == "test_case_result"}
    if not successful or not scenarios:
        raise SystemExit("A trial produced no successful hosted calls or no case outcomes.")
    categories = Counter((row.get("category"), row.get("status")) for row in entries if row["event"] == "test_case_result")
    return {
        "passed": sum(value == "passed" for value in scenarios.values()), "total_cases": len(scenarios),
        "model_calls": len(calls), "provider_success": len(successful), "fallbacks": len(calls)-len(successful),
        "invalid_recovery_actions": sum(row.get("status")=="decision_rejected" for row in entries),
        "recovery_model_calls": sum(row.get("phase")=="slot_recovery" for row in calls),
        "router_skips": sum(row.get("status")=="direct_dues" for row in entries),
        "latency_ms_p50_provider": statistics.median(row["latency_ms"] for row in successful),
        "measured_input": sum(row["input_tokens"] for row in measured),
        "measured_output": sum(row["output_tokens"] for row in measured),
        "calls_without_measured_usage": len(calls)-len(measured),
        "max_measured_input_plus_reserve": max((row["input_tokens"]+400 for row in measured),default=None),
        "category_outcomes": [{"category": category, "outcome": status, "count": count}
                              for (category,status),count in sorted(categories.items())],
        "case_outcomes": scenarios,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--model",default="openai/gpt-oss-20b")
    parser.add_argument("--pause",type=float,default=2.0)
    parser.add_argument("--pairs",type=int,default=1)
    args=parser.parse_args()
    if not Settings.from_env().api_key:
        parser.error("No local Groq key is configured. Set GROQ_API_KEY in the repository's local .env.")
    if args.pause < 0 or args.pairs < 1:
        parser.error("Use a nonnegative pause and at least one pair.")
    args.output.mkdir(parents=True,exist_ok=False)
    trials=[]
    for index in range(args.pairs):
        enabled = (False,True) if index%2==0 else (True,False)
        for router in enabled:
            name = f"pair-{index+1:02d}-{'router' if router else 'unrouted'}"
            log = args.output/f"{name}.jsonl"
            start=perf_counter()
            status=evaluate(Path("data/test_plan.json"),log,args.output/f"{name}.summary.json",
                            "llm",args.model,"v3",.1,args.pause,route_dues=router)
            if status not in (0,1):
                raise SystemExit(f"Trial {name} did not produce assessable hosted results.")
            elapsed=round(perf_counter()-start,3)
            result=metrics(log)
            trials.append({"name":name,"routing":router,"wall_seconds_including_configured_pacing":elapsed,**result})
            (args.output/"paired_results.json").write_text(json.dumps(trials,indent=2)+"\n",encoding="utf-8")
    print("Recorded paired v3 trials. Compare each matched pair; token totals exclude missing usage.")


if __name__=="__main__":
    main()
