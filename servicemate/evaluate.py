from __future__ import annotations

import argparse
import json
import random
import platform
import importlib.metadata
import statistics
import time
import re
import sys
import tempfile
import uuid
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from .agent import ServiceMate
from .config import Settings
from .logging import EventLogger
from .planner import OpenAICompatiblePlanner, RuleBasedPlanner, SingleActionPlanner
from .store import Store
from .tools import ServiceTools


def evaluate(plan_path: Path, log_path: Path, summary_path: Path, planner_mode: str = "offline",
             model_id: str = "", prompt_version: str = "v2", temperature: float = 0.1, pause: float = 0.0,
             route_dues: bool = True, model_recovery: bool = True) -> int:
    if log_path.exists() or summary_path.exists():
        raise SystemExit("Refusing to overwrite an existing run log or summary. Choose new output paths.")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    logger = EventLogger(log_path)
    settings = Settings.from_env()
    model_id = model_id or settings.model
    if planner_mode == "llm" and (not settings.api_key or not model_id):
        raise SystemExit("LLM mode requires SERVICEMATE_API_KEY and --model (or SERVICEMATE_MODEL).")
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="servicemate-eval-") as temp:
        db_path = Path(temp) / "evaluation.sqlite"
        store: Store
        tools: ServiceTools
        agent: ServiceMate

        def start_runtime(customer_id: str, session_date: str) -> tuple[Store, ServiceTools, ServiceMate, str]:
            runtime_store = Store(db_path)
            session_id = uuid.uuid4().hex
            runtime_store.open_session(customer_id, session_id, session_date)
            runtime_store.seed_demo_dues(customer_id)
            runtime_tools = ServiceTools(runtime_store, logger, settings.failure_rate,
                                         rng=random.Random(settings.seed))
            if planner_mode == "llm":
                prompt_path = Path(__file__).parent / "prompts" / f"system_{prompt_version}.txt"
                runtime_planner = OpenAICompatiblePlanner(settings.api_key, settings.base_url,
                                                          model_id, prompt_path, logger, temperature=temperature, route_dues=route_dues, model_recovery=model_recovery)
            else:
                runtime_planner = SingleActionPlanner() if planner_mode == "baseline" else RuleBasedPlanner()
            runtime_agent = ServiceMate(runtime_store, runtime_tools, runtime_planner, logger, settings.variant,
                                 find_alternatives=planner_mode != "workflow_baseline")
            return runtime_store, runtime_tools, runtime_agent, session_id

        for case in plan["cases"]:
            case_id, category = case["id"], case["category"]
            logger.set_context(case_id, category)
            customer_id = "synthetic-" + case_id
            active_date = "2026-12-03"
            store, tools, agent, session_id = start_runtime(customer_id, active_date)
            tools.failure_rate = float(case.get("failure_rate", settings.failure_rate))
            for index, seed in enumerate(case.get("seed_bookings", [])):
                store.book("synthetic-fixture", seed["facility"], seed["date"], seed["time"],
                           request_key=f"{case_id}-fixture-{index}")
            failure_reasons: list[str] = []
            variables: dict[str, str] = {}

            for step_index, step in enumerate(case["steps"], start=1):
                if "restart" in step:
                    active_date = step["restart"]
                    store.close()
                    store, tools, agent, session_id = start_runtime(customer_id, active_date)
                    tools.failure_rate = float(case.get("failure_rate", settings.failure_rate))
                    continue
                if "switch_account" in step:
                    customer_id = step["switch_account"]
                    active_date = step.get("date", active_date)
                    session_id = uuid.uuid4().hex
                    store.open_session(customer_id, session_id, active_date)
                    continue

                message = step["text"].replace("{booking_id}", variables.get("booking_id", "BKG-MISSING"))
                if planner_mode == "llm" and pause:
                    time.sleep(pause)
                try:
                    reply = agent.handle_turn(customer_id, session_id, message)
                except Exception as exc:  # Keep the complete plan running and record the failing case.
                    failure_reasons.append(f"step {step_index}: raised {type(exc).__name__}")
                    continue
                if "contains" in step and step["contains"].lower() not in reply.lower():
                    failure_reasons.append(f"step {step_index}: expected reply to contain {step['contains']!r}")
                if "also_contains" in step and step["also_contains"].lower() not in reply.lower():
                    failure_reasons.append(f"step {step_index}: missing second expected reply")
                if "not_contains" in step and step["not_contains"].lower() in reply.lower():
                    failure_reasons.append(f"step {step_index}: reply unexpectedly contained {step['not_contains']!r}")
                if step.get("capture_booking_id"):
                    match = re.search(r"booking ID is (BKG-[A-Z0-9]+)", reply, re.I)
                    if match:
                        variables["booking_id"] = match.group(1)
                    else:
                        failure_reasons.append(f"step {step_index}: confirmed booking ID was missing")

            expected = case.get("expected_counts", {})
            actual = store.counts(customer_id)
            for key, value in expected.items():
                if actual.get(key) != value:
                    failure_reasons.append(f"final {key} count expected {value}, observed {actual.get(key)}")
            passed = not failure_reasons
            result = {"id": case_id, "category": category, "passed": passed,
                      "reasons": failure_reasons, "actual_counts": actual}
            results.append(result)
            logger.emit("test_case_result", status="passed" if passed else "failed",
                        result_count=1 if passed else 0)
            print(f"{'PASS' if passed else 'FAIL'} {case_id} {category}" +
                  ("" if passed else " - " + "; ".join(failure_reasons)))
            store.close()

    # Derive every reported result count from the append-only run log.
    log_events = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    test_results = [event for event in log_events if event.get("event") == "test_case_result"]
    by_category: dict[str, dict[str, int]] = defaultdict(lambda: {"passed": 0, "failed": 0})
    for event in test_results:
        bucket = by_category[event.get("category", "unknown")]
        bucket[event["status"]] += 1
    passed = sum(event["status"] == "passed" for event in test_results)
    calls = [e for e in log_events if e.get("event") == "llm_call"]
    ok = [e for e in calls if e.get("status") == "ok"]
    fallback = [e for e in calls if e.get("status") != "ok"]
    affected = {e.get("test_case_id") for e in fallback}
    successful = {e["test_case_id"] for e in ok if e.get("test_case_id")}
    passed_cases = {e["test_case_id"] for e in test_results if e["status"] == "passed"}
    measured = [e for e in calls if isinstance(e.get("input_tokens"), int) and isinstance(e.get("output_tokens"), int)]
    try:
        sdk = importlib.metadata.version("groq")
    except importlib.metadata.PackageNotFoundError:
        sdk = None
    summary = {
        "plan_version": plan["plan_version"],
        "planner": model_id if planner_mode == "llm" else planner_mode,
        "prompt_version": prompt_version if planner_mode == "llm" else "offline",
        "direct_dues_turns": sum(e.get("status") == "direct_dues" for e in log_events),
        "total_cases": len(test_results),
        "passed": passed,
        "failed": len(test_results) - passed,
        "pass_rate": round(passed / len(test_results), 4) if test_results else 0,
        "by_category": dict(by_category),
        "model_recovery_calls": sum(e.get("phase") == "slot_recovery" for e in calls),
        "llm_call_events": sum(event.get("event") == "llm_call" for event in log_events),
        "tool_call_events": sum(event.get("event") == "tool_call" for event in log_events),
        "results_source": str(log_path),
        "runtime": {"python": platform.python_version(), "groq_sdk": sdk, "platform": platform.platform()},
        "temperature": temperature if planner_mode == "llm" else None,
        "batch_size": 1,
        "llm_success_calls": len(ok),
        "llm_fallback_calls": len(fallback),
        "cases_with_fallback": len(affected - {None}),
        "cases_with_provider_success": len(successful),
        "passed_cases_with_provider_success_and_without_fallback": len(passed_cases & (successful - affected)),
        "passed_cases_without_provider_success": len(passed_cases - successful),
        "passed_cases_without_fallback": sum(e["status"] == "passed" and e.get("test_case_id") not in affected for e in test_results),
        "calls_with_measured_usage": len(measured),
        "total_measured_input_tokens": sum(e["input_tokens"] for e in measured),
        "total_measured_output_tokens": sum(e["output_tokens"] for e in measured),
        "mean_success_latency_ms": round(statistics.mean(e["latency_ms"] for e in ok), 2) if ok else None,
        "context_violations": sum(e.get("budget_status") == "exceeded" for e in calls),
        "llm_call_success_by_category": {k: {"ok": sum(e.get("category")==k for e in ok), "fallback": sum(e.get("category")==k for e in fallback)} for k in by_category},
        "interpretation": "End-to-end pass rate includes rule fallback; it is not pure model accuracy. Missing usage is not zero usage.",
    }
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"\n{passed}/{len(test_results)} passed. Results derived from {log_path}.")
    print(f"Summary: {summary_path}")
    if planner_mode == "llm":
        print(f"LLM calls: {len(ok)} successful, {len(fallback)} fallback; {len(measured)} with measured usage.")
        if not ok:
            print("INVALID live-model evidence: zero successful LLM calls.")
            return 2
    return 0 if passed == len(plan["cases"]) else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="Run ServiceMate's fixed synthetic evaluation workload.")
    parser.add_argument("--plan", type=Path, default=Path("data/test_plan.json"))
    parser.add_argument("--log", type=Path, default=Path("logs/final_run.jsonl"))
    parser.add_argument("--summary", type=Path, default=Path("artifacts/evaluation_summary.json"))
    parser.add_argument("--planner", choices=("offline", "llm", "baseline", "workflow_baseline"), default="offline")
    parser.add_argument("--model", default="", help="Model ID for LLM mode; API key comes from environment")
    parser.add_argument("--prompt", choices=("v1", "v2", "v3"), default="v2")
    parser.add_argument("--temperature", type=float, default=0.1)
    parser.add_argument("--pause", type=float, default=0, help="Seconds between turns; use to respect provider limits")
    parser.add_argument("--no-direct-dues", action="store_true", help="Disable the direct dues router")
    parser.add_argument("--no-model-recovery", action="store_true", help="Use the fixed-order recovery policy with hosted interpretation")
    args = parser.parse_args()
    if not 0 <= args.temperature <= 1 or args.pause < 0:
        parser.error("temperature must be 0â€“1 and pause nonnegative")
    sys.exit(evaluate(args.plan, args.log, args.summary, args.planner, args.model, args.prompt, args.temperature, args.pause, not args.no_direct_dues, not args.no_model_recovery))


if __name__ == "__main__":
    main()

