# ServiceMate V11

Group 118, AIMLCZG521 Conversational AI. ServiceMate books apartment society facilities, checks maintenance dues, and raises complaints for synthetic resident accounts. The [technical report](report.pdf) documents the design, evaluation, and the scope of the supplied evidence.

## Run locally

Python 3.11 or later. From this directory:

```sh
python -m servicemate.web --offline
```

Open http://127.0.0.1:8000 and select `demo-resident` to see seeded INR 2,500 dues. The app uses synthetic account selection and loopback hosting.

For a terminal demo:

```sh
python -m servicemate --offline --db data/demo.sqlite --log logs/demo.jsonl
```

Enter `demo-resident`. Ask to book Clubhouse on 2026-12-22 at 10:00, confirm with `yes`, and ask what ServiceMate remembers. Restart using the same database and account to see the saved event. Only enter synthetic details.

## Reproduce the evidence

Use new output paths for each run. All commands below run without an API key.

```sh
python -m unittest discover -s tests -v
python -m servicemate.evaluate --log logs/recheck.jsonl --summary artifacts/recheck.json
python -m servicemate.evaluate --planner baseline --log logs/recheck_baseline.jsonl --summary artifacts/recheck_baseline.json
python -m servicemate.evidence --output artifacts/recheck_supplemental
python -m servicemate.release_checks --output artifacts/recheck_quality
```

The baseline exits with code 1 because it misses the second request in one case. The fixed workload is `data/test_plan.json`. The `assignment_` files preserve earlier runs. The report cites `artifacts/v12_compare/` for the local baseline comparisons and the three dated hosted directories for the December model results. Earlier review and historical hosted evidence are labeled separately. See [TEST_PATHS.md](TEST_PATHS.md) for the corner-case and negative-path matrix. Older logs preserve the submitted experiments. `artifacts/groq20_v1.json` reconciles the earlier summary to the available raw log.

## Live mode

Install dependencies with `python -m pip install -r requirements.txt`. Copy `.env.example` to `.env`, set a Groq key locally, then run `python -m servicemate.check_groq` and `python -m servicemate.web`. Use `--no-direct-dues` with the evaluation harness for a before/after router comparison. See [GROQ_SETUP.md](GROQ_SETUP.md).

The hosted Prayogshala runs on 7–8 December predate the T26 date guard. For hosted suite selection, divide fallback interpretation calls by all interpretation calls in the same JSONL file (events with `event=llm_call` and `phase=interpret`). Include suites at or below 5%. Report slot-recovery calls separately. The paired dues-router runs used 2.4% fewer input tokens. With routing enabled they passed 38/39 and 36/39 cases. With routing disabled both runs passed 38/39. Hosted review logs are in artifacts/hosted_20261207_r1, artifacts/hosted_20261207_r2 (partial) and artifacts/hosted_20261208_r3 (partial), with the console output in hosted_*_console.txt. The Prayogshala run logs are logs/run_20261207_*.jsonl and the nine uncropped screenshots are in evidence/prayogshala_20261207.

## Source and submission

See [ARCHITECTURE.md](ARCHITECTURE.md) for the code map and the appendix of the report for verification scope. Source is available in the [ServiceMate GitHub repository](https://github.com/2024ac05230-Atul/Conv-AI-Assignment).

Demo video (12-20 min): [Microsoft Stream recording](https://wilpbitspilaniacin0-my.sharepoint.com/:v:/g/personal/2025aa05576_wilp_bits-pilani_ac_in/IQA3TbyKTeuwTp0L_NTVh8p4AVHwS3Qy2u1e6MeP7fNyYXY?nav=eyJyZWZlcnJhbEluZm8iOnsicmVmZXJyYWxBcHAiOiJPbmVEcml2ZUZvckJ1c2luZXNzIiwicmVmZXJyYWxBcHBQbGF0Zm9ybSI6IldlYiIsInJlZmVycmFsTW9kZSI6InZpZXciLCJyZWZlcnJhbFZpZXciOiJNeUZpbGVzTGlua0NvcHkifX0&e=rsyMtP). Backup copy: [Google Drive](https://drive.google.com/file/d/1j0W2x1c8TKtUm5yxTF7iG6ARIttBNCGV/view?usp=sharing). Per-member timestamps are in the contribution matrix in section 9 of the report.

## Review experiments

From the repository directory, with fresh output paths:

```sh
python -B -m servicemate.review_checks --output artifacts/local_workflow_comparison
python -B -m servicemate.evaluate --plan data/review_hard_cases.json --log logs/local_hard.jsonl --summary artifacts/local_hard.json
python -B -m servicemate.evaluate --plan data/review_paraphrases.json --log logs/local_paraphrases.jsonl --summary artifacts/local_paraphrases.json
python -B -m servicemate.hosted_review --output artifacts/hosted_review
```

The paraphrase diagnostic may return code 1 when the planner misses an intent. The hosted runner requires local Groq credentials. It uses paired prompt versions, generation settings, models, and router modes and records provider success separately from application success. Historical Groq evidence predates these changes.

## Assignment evidence

- [Corner-case matrix](TEST_PATHS.md) ties inputs to safety and functional assertions.
- Local Edge captures show [application startup](artifacts/local-ui.png), [confirmation](artifacts/local-confirmation.png), [booking completion](artifacts/local-booking.png), and [memory in a new session](artifacts/local-memory.png). Reproduce the interaction captures on Windows with Node.js 24 and Edge using `node tests/browser_evidence.mjs`. This runs the local synthetic app, not Prayogshala.
- `python -B -m servicemate.evaluate --plan data/recovery_comparison.json --log logs/recovery_check.jsonl --summary artifacts/recovery_check.json` runs the seeded conflict cases locally. The hosted grid runs the same cases with model recovery and fixed-order recovery. The only changed variable in that pair is who selects the next read-only probe.
- [Human response review protocol](HUMAN_REVIEW.md) defines how to obtain independent ratings without treating engineering checks as student or faculty responses.

## Group 118 assignments

| Member | BITS ID | GitHub | Branch and assignment | Reviewer of this PR |
|---|---|---|---|---|
| Atul Kumar Goel | 2024AC05230 | 2024ac05230-Atul | [atul/dialogue-restart](https://github.com/2024ac05230-Atul/Conv-AI-Assignment/tree/atul/dialogue-restart) | Vivek |
| Ashish Gupta | 2025AA05576 | 2025AA05576-ashish | [ashish/tool-transactions](https://github.com/2024ac05230-Atul/Conv-AI-Assignment/tree/ashish/tool-transactions) | Atul |
| Shaifali Garg | 2025AA05574 | 2025aa05574 | [shaifali/planner-memory](https://github.com/2024ac05230-Atul/Conv-AI-Assignment/tree/shaifali/planner-memory) | Ashish |
| Vivek Sharma | 2025AA05588 | 2025a05588-vivek | [vivek/evaluation](https://github.com/2024ac05230-Atul/Conv-AI-Assignment/tree/vivek/evaluation) | Shaifali |

## Revision v12 checks (11 December 2026)

```sh
python -m servicemate.evaluate --planner workflow_baseline --log logs/x1.jsonl --summary artifacts/x1.json
python -m servicemate.evaluate --plan data/recovery_comparison.json --planner workflow_baseline --log logs/x2.jsonl --summary artifacts/x2.json
python -m evidence.review.memory_window_comparison --heldout --output evidence/review/memory_window_heldout_new
python -m unittest discover -s tests -v
```

The no-recovery workflow baseline passes 39/39 on the fixed plan but only 2/6 on the slot-recovery plan (exit code 1 on the latter is expected). Results are in `artifacts/v12_compare` and `evidence/review/memory_window_heldout`.
