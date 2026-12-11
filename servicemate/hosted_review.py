"""Run matched hosted experiments with local credentials and append-only evidence."""
import argparse
from pathlib import Path

from .config import Settings
from .evaluate import evaluate

FIXED = Path("data/test_plan.json")
HARD = Path("data/review_hard_cases.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--pause", type=float, default=3)
    parser.add_argument("--primary", default="openai/gpt-oss-20b")
    parser.add_argument("--secondary", default="openai/gpt-oss-120b")
    args = parser.parse_args()
    if not Settings.from_env().api_key:
        parser.error("Configure GROQ_API_KEY locally in .env before running live experiments.")
    if args.pause < 0:
        parser.error("--pause cannot be negative")
    args.output.mkdir(parents=True, exist_ok=False)
    comparisons = [
        ("fixed_v1", FIXED, args.primary, "v1", .1, False),
        ("fixed_v2", FIXED, args.primary, "v2", .1, False),
        ("fixed_v3", FIXED, args.primary, "v3", .1, False),
        ("fixed_v3_router", FIXED, args.primary, "v3", .1, True),
        ("fixed_v3_temp03", FIXED, args.primary, "v3", .3, False),
        ("fixed_v3_secondary", FIXED, args.secondary, "v3", .1, False),
        ("hard_v1", HARD, args.primary, "v1", .1, False),
        ("hard_v2", HARD, args.primary, "v2", .1, False),
        ("hard_v3", HARD, args.primary, "v3", .1, False),
        ("paraphrases_v3", Path("data/review_paraphrases.json"), args.primary, "v3", .1, False),
    ]
    recovery = Path("data/recovery_comparison.json")
    comparisons.extend([
        ("recovery_v3_model", recovery, args.primary, "v3", .1, False),
        ("recovery_v3_fixed_recovery", recovery, args.primary, "v3", .1, False),
    ])
    for name, data, model, prompt, temperature, router in comparisons:
        status = evaluate(data, args.output / f"{name}.jsonl", args.output / f"{name}.json",
                          "llm", model, prompt, temperature, args.pause, router,
                          model_recovery=not name.endswith("_fixed_recovery"))
        if status == 2:
            raise SystemExit("The hosted run produced no successful calls. Check credentials and provider access.")


if __name__ == "__main__":
    main()
