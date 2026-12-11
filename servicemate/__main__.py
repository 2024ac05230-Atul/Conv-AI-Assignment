from __future__ import annotations

import argparse
import os
import uuid
from datetime import date
from pathlib import Path

from .agent import ServiceMate
from .config import Settings
from .logging import EventLogger
from .planner import OpenAICompatiblePlanner, RuleBasedPlanner
from .store import Store
from .tools import ServiceTools


def main() -> None:
    parser = argparse.ArgumentParser(description="Run ServiceMate with synthetic customer data.")
    parser.add_argument("--db", default="data/servicemate.sqlite")
    parser.add_argument("--log", default="logs/session.jsonl")
    parser.add_argument("--date", default=date.today().isoformat(), help="Session date in YYYY-MM-DD format")
    parser.add_argument("--prompt", choices=("v1", "v2", "v3"), default="v2")
    parser.add_argument("--offline", action="store_true", help="Force the rule-based offline planner")
    args = parser.parse_args()

    settings = Settings.from_env()
    logger = EventLogger(args.log)
    store = Store(args.db)
    synthetic_account = input("Synthetic account handle (do not enter a real name or email): ").strip()
    if not synthetic_account or len(synthetic_account) > 48 or "@" in synthetic_account:
        raise SystemExit("Use a short synthetic account handle.")
    session_id = uuid.uuid4().hex
    store.open_session(synthetic_account, session_id, args.date)
    if synthetic_account == "demo-resident":
        store.seed_demo_dues(synthetic_account)
    if settings.api_key and settings.model and not args.offline:
        prompt_path = Path(__file__).parent / "prompts" / f"system_{args.prompt}.txt"
        planner = OpenAICompatiblePlanner(settings.api_key, settings.base_url, settings.model, prompt_path, logger, route_dues=True)
        print(f"ServiceMate ready (model: {settings.model}, prompt: {args.prompt}). Type /quit to exit.")
    else:
        planner = RuleBasedPlanner()
        print("ServiceMate ready (offline rule-based planner). Type /quit to exit.")
    tools = ServiceTools(store, logger, settings.failure_rate, rng=__import__("random").Random(settings.seed))
    agent = ServiceMate(store, tools, planner, logger, settings.variant)
    try:
        while True:
            message = input("You: ")
            if message.strip().lower() in {"/quit", "/exit"}:
                break
            print("ServiceMate: " + agent.handle_turn(synthetic_account, session_id, message))
    except (KeyboardInterrupt, EOFError):
        print("\nSession saved. You can start another process with the same synthetic account to test memory.")
    finally:
        store.close()


if __name__ == "__main__":
    main()

