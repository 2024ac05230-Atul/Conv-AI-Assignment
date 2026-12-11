"""Local, single-process browser demo; synthetic accounts, not production auth."""
from __future__ import annotations
import argparse
import json
import random
import secrets
import re
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from .agent import ServiceMate
from .config import Settings
from .logging import EventLogger
from .planner import OpenAICompatiblePlanner, RuleBasedPlanner
from .store import Store
from .tools import ServiceTools

ACCOUNTS = {"demo-resident", "demo-resident-2"}

class TraceLogger(EventLogger):
    def __init__(self, path):
        super().__init__(path)
        self.trace = []
    def emit(self, event_type, **fields):
        super().emit(event_type, **fields)
        keys = {"tool", "status", "model_id", "input_tokens", "output_tokens", "input_bound", "reply_reserve", "cut", "budget_status", "latency_ms", "intent", "attempt", "recovery"}
        self.trace.append({"event": event_type, **{k:v for k,v in fields.items() if k in keys}})

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--port', type=int, default=8000)
    p.add_argument('--db', default='data/web_demo.sqlite')
    p.add_argument('--log', default='logs/web_demo.jsonl')
    mode = p.add_mutually_exclusive_group()
    mode.add_argument('--offline', action='store_true')
    mode.add_argument('--llm', action='store_true')
    p.add_argument('--prompt', choices=['v1','v2','v3'], default='v2')
    a = p.parse_args()
    cfg = Settings.from_env()
    if not a.offline and not (cfg.api_key and cfg.model):
        p.error('Groq mode requires GROQ_API_KEY in .env (or use --offline explicitly)')
    live = not a.offline and bool(cfg.api_key and cfg.model)
    if live:
        from .check_groq import check
        if not check(cfg):
            p.error("Live LLM preflight failed; see diagnostic above.")
    logger = TraceLogger(a.log)
    store = Store(a.db)
    planner = OpenAICompatiblePlanner(cfg.api_key, cfg.base_url, cfg.model, Path(__file__).parent/'prompts'/f'system_{a.prompt}.txt', logger, route_dues=True) if live else RuleBasedPlanner()
    agent = ServiceMate(store, ServiceTools(store, logger, cfg.failure_rate, rng=random.Random(cfg.seed)), planner, logger, cfg.variant)
    sessions = {}
    mode_label = cfg.model if live else 'Offline rule-based planner'
    page = (Path(__file__).parent/'web_ui.html').read_bytes()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_): pass  # no request data in access logs
        def send(self, status, data, content_type='application/json'):
            if content_type=='application/json': data=json.dumps(data).encode()
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers(); self.wfile.write(data)
        def do_GET(self):
            if self.path=='/': self.send(200,page,'text/html; charset=utf-8')
            elif self.path=='/api/status': self.send(200,{'mode':mode_label,'live':live})
            else: self.send(404,{'error':'Not found'})
        def do_POST(self):
            if self.headers.get('Origin') not in (None, f'http://127.0.0.1:{a.port}', f'http://localhost:{a.port}') or self.headers.get_content_type()!='application/json':
                return self.send(403,{'error':'Use the local browser interface.'})
            try:
                n=int(self.headers.get('Content-Length','0'))
                if not 0<n<=32768: raise ValueError()
                body=json.loads(self.rfile.read(n))
                if not isinstance(body,dict): raise ValueError()
            except (ValueError, UnicodeError): return self.send(400,{'error':'Invalid request.'})
            if self.path=='/api/session':
                account=body.get('account')
                if not isinstance(account,str) or account not in ACCOUNTS: return self.send(400,{'error':'Choose a synthetic demo account.'})
                token=secrets.token_hex(24)
                store.open_session(account,token,date.today().isoformat())
                if account=='demo-resident': store.seed_demo_dues(account)
                sessions[token]=account
                return self.send(200,{'session':token,'mode':mode_label})
            if self.path!='/api/chat': return self.send(404,{'error':'Not found'})
            sid=body.get('session'); msg=body.get('message')
            if not isinstance(sid,str) or sid not in sessions: return self.send(401,{'error':'Start a new session.'})
            if not isinstance(msg,str) or not msg.strip() or len(msg)>10000: return self.send(400,{'error':'Enter a message of up to 10,000 characters.'})
            if re.search(r'\b[^\s@]+@[^\s@]+\.[^\s@]+',msg): return self.send(400,{'error':'Please use synthetic data without email addresses.'})
            logger.trace=[]
            try:
                reply=agent.handle_turn(sessions[sid],sid,msg)
                state=store.get_state(sessions[sid],sid)
                pending=bool(store.pending_for_session(sessions[sid],sid) or state.get('consent_pending'))
            except Exception as exc:
                logger.emit('web_error',status='error',error_class=type(exc).__name__)
                return self.send(500,{'error':'Request failed. No success is confirmed; check existing records before retrying.'})
            trace=logger.trace
            calls=[e for e in trace if e['event']=='llm_call']
            actual=('LLM fallback' if calls and calls[-1].get('status')!='ok' else 'LLM success' if calls else 'No LLM call this turn') if live else 'Offline rules'
            return self.send(200,{'reply':reply,'trace':trace,'confirmation':pending,'execution':actual})
    server=HTTPServer(('127.0.0.1',a.port),Handler)
    print(f'ServiceMate running at http://127.0.0.1:{a.port} | {mode_label}',flush=True)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close();store.close()
if __name__=='__main__': main()
