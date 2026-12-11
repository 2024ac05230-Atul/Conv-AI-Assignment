"""Run a real structured-output probe without reading or writing resident records."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import argparse
from .config import Settings
from .logging import EventLogger
from .planner import OpenAICompatiblePlanner

def check(cfg):
    if not cfg.api_key or cfg.api_key in {'YOUR_GROQ_API_KEY','paste_your_key_here'}:
        print('Missing API key: create .env and set GROQ_API_KEY.'); return False
    if cfg.base_url != "https://api.groq.com/openai/v1":
        print("Groq endpoint not configured: set SERVICEMATE_BASE_URL=https://api.groq.com/openai/v1.")
        return False
    print(f"Testing Groq SDK | model={cfg.model}")
    with TemporaryDirectory() as tmp:
        log = Path(tmp)/'probe.jsonl'
        planner = OpenAICompatiblePlanner(cfg.api_key,cfg.base_url,cfg.model,Path(__file__).parent/'prompts/system_v2.txt',EventLogger(log))
        plan = planner.plan('Check my maintenance dues')
        try:
            events = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
            event = next((e for e in reversed(events) if e.get("event") == "llm_call"), None)
        except (OSError, ValueError, AttributeError):
            print("LLM probe failed: could not read the diagnostic log.")
            return False
        if event is None:
            print("LLM probe failed: no LLM call recorded.")
            return False
        if event.get('status') != 'ok':
            diagnostic = event.get('error_class','')
            print('LLM probe failed:',event.get('recovery','unknown'), diagnostic)
            if '403' in diagnostic:
                print('Check organization/project model permissions at https://console.groq.com/settings/limits and /settings/project/limits. Try the same model in the Groq Playground. If Cloudflare 1010, contact Groq support; the SDK cannot override a server block.')
            else:
                print('Check key, model access, quota, network and SDK installation.')
            return False
        if not plan.actions or plan.actions[0].intent.value != 'check_dues':
            print('LLM returned an unexpected intent.'); return False
        print(f"LLM connected: {cfg.model} | input={plan.input_tokens}, output={plan.output_tokens} tokens")
        return True

def list_models(cfg):
    if not cfg.api_key or cfg.base_url != 'https://api.groq.com/openai/v1':
        print('Set GROQ_API_KEY and the Groq endpoint in .env first.'); return False
    try:
        from groq import Groq
        with Groq(api_key=cfg.api_key, timeout=20, max_retries=0) as client:
            for model in sorted(client.models.list().data, key=lambda m: m.id):
                print(model.id)
        print('Listed models are not a guarantee of completion permission. Test the chosen model.')
        return True
    except Exception as exc:
        print('Model listing failed:',type(exc).__name__,getattr(exc,'status_code',''))
        return False

if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--list-models',action='store_true')
    args=parser.parse_args()
    cfg=Settings.from_env()
    raise SystemExit(0 if (list_models(cfg) if args.list_models else check(cfg)) else 1)
