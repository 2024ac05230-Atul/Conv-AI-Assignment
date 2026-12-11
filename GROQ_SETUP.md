# Groq-first web application — Windows CMD

Extract the full ZIP to a NEW directory; open its `repository` folder. Do not merge with an earlier version or copy an old SQLite database. Python 3.11+ required.

```cmd
python -m pip install -r requirements.txt
copy .env.example .env
```

Open `.env` and put your own Groq key in `GROQ_API_KEY`. Do not put the key in source, screenshots or GitHub. Remove any stale `SERVICEMATE_API_KEY` from the environment or `.env` (it has precedence). Obtain a key at https://console.groq.com/keys.

```cmd
python -m servicemate.check_groq
python -m servicemate.web
```

Open http://127.0.0.1:8000 and select `demo-resident`. The web server starts only after a successful real structured-output probe; individual later model failures fall back to labelled offline rules. No resident records are used in the probe. The interface is a localhost synthetic-data demo, not public authentication.

If you still get HTTP 403, the SDK cannot bypass provider restrictions. Verify the model in the Groq Playground and check organization/project model permissions (https://console.groq.com/settings/limits and https://console.groq.com/settings/project/limits). Use `python -m servicemate.check_groq --list-models` to see models returned by the API; listing is not proof of permission to generate. Change `SERVICEMATE_MODEL` only to an accessible compatible model, then rerun the probe. A Cloudflare block requires provider/network troubleshooting. Do not share credentials.

Offline demo: `python -m servicemate.web --offline`. This is not evidence of live LLM quality. To stop the server press Ctrl+C.

## Required experiments
Run the same fixed 39-case plan, using new paths each time. Select models available to your account. The following commands use the two proposed GPT-OSS models, with a delay to reduce request bursts. Adjust delay to actual account limits.

```cmd
python -m servicemate.evaluate --planner llm --model openai/gpt-oss-20b --prompt v1 --pause 3 --no-direct-dues --log logs/recheck_groq20_v1.jsonl --summary artifacts/recheck_groq20_v1.json
python -m servicemate.evaluate --planner llm --model openai/gpt-oss-20b --prompt v2 --pause 3 --no-direct-dues --log logs/recheck_groq20_v2.jsonl --summary artifacts/recheck_groq20_v2.json
python -m servicemate.evaluate --planner llm --model openai/gpt-oss-120b --prompt v2 --pause 3 --no-direct-dues --log logs/recheck_groq120_v2.jsonl --summary artifacts/recheck_groq120_v2.json
python -m servicemate.evaluate --planner llm --model openai/gpt-oss-20b --prompt v2 --temperature 0.3 --pause 3 --no-direct-dues --log logs/recheck_groq20_temp03.jsonl --summary artifacts/recheck_groq20_temp03.json
```

For the router experiment, repeat the v2 20B command without `--no-direct-dues` and choose fresh paths.

V1 is zero-shot, V2 adds instructions and two examples. Compare end-to-end case pass rate, cases with fallback, successful model calls by category, measured token counts, latency and context violations. Fallback is not LLM success. A run with zero successful LLM calls returns a nonzero exit status. The summary includes provider usage when available, including failed JSON validation; missing usage is not zero usage. Repeat with fresh paths. Use actual provider prices on the run date and measured average tokens per daily workload to estimate monthly cost. Review the remaining Task 3/4/5 experiments in the checklist; this harness does not alone satisfy every rubric item.

Sources: https://console.groq.com/docs/quickstart ; https://console.groq.com/docs/model-permissions ; https://console.groq.com/docs/reasoning ; https://console.groq.com/docs/structured-outputs .
