"""Evaluate the tagged ServiceMate adapter with real local Qwen inference."""
import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import json
import os
import platform
import urllib.request
import urllib.error
from threading import Thread
from time import perf_counter

import torch
import transformers
from transformers import AutoModelForCausalLM, AutoTokenizer
import servicemate.evaluate as evaluator
from servicemate.evaluate import evaluate
from grounded_planner import GroundedPlanner

MODEL = "Qwen/Qwen2.5-0.5B-Instruct"


@contextmanager
def endpoint(tokenizer, model, cap):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            try:
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                batch = tokenizer.apply_chat_template(request["messages"], tokenize=True, add_generation_prompt=True,
                                                     return_dict=True, return_tensors="pt")
                input_count = batch["input_ids"].shape[-1]
                if input_count > 2600:
                    self.send_error(400, "Qwen token limit exceeded")
                    return
                temperature = float(request["temperature"])
                budget = min(int(request.get("max_tokens", 400)), cap)
                with torch.inference_mode():
                    output = model.generate(**batch, max_new_tokens=budget, do_sample=temperature > 0,
                                            temperature=temperature if temperature > 0 else None,
                                            pad_token_id=tokenizer.pad_token_id)
                generated = output[0][input_count:]
                eos = model.generation_config.eos_token_id
                ends = eos if isinstance(eos,list) else [eos]
                stop = len(generated)<budget or int(generated[-1]) in ends
                body = json.dumps({
                    "usage":{"prompt_tokens":input_count,"completion_tokens":len(generated)},
                    "choices":[{"finish_reason":"stop" if stop else "length","message":{
                        "content":tokenizer.decode(generated, skip_special_tokens=True)
                    }}],
                }).encode()
                self.send_response(200)
                self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (ValueError,KeyError,RuntimeError,TypeError) as exc:
                print("Local inference error:",type(exc).__name__,flush=True)
                self.send_error(500)

    with HTTPServer(("127.0.0.1",0),Handler) as server:
        thread=Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1"
        finally:
            server.shutdown()
            thread.join()


def run_boundary(tokenizer, base_url, out):
    """Use the real Qwen chat template to exercise the local endpoint boundary."""
    rows=[]
    for target in (2599,2600,2601):
        messages=[{"role":"system","content":"Reply with the single word OK."},
                  {"role":"user","content":""}]
        def length():
            return len(tokenizer.apply_chat_template(messages, tokenize=True, add_generation_prompt=True))
        empty=length()
        for offset in range(-8,9):
            messages[1]["content"]=" word"*(target-empty+offset)
            if length()==target:
                break
        assert length()==target
        body={"messages":messages,"temperature":0,"max_tokens":8}
        req=urllib.request.Request(base_url+"/chat/completions",data=json.dumps(body).encode(),
                                   headers={"Content-Type":"application/json"})
        try:
            with urllib.request.urlopen(req,timeout=75) as r:
                value=json.load(r)
                rows.append({"target":target,"status":r.status,"reply_reserve":400,**value["usage"]})
        except urllib.error.HTTPError as e:
            if target<=2600 or e.code!=400:
                raise
            rows.append({"target":target,"status":e.code,"reply_reserve":400,"model_call":"skipped"})
    assert [r["status"] for r in rows]==[200,200,400]
    assert [r.get("prompt_tokens") for r in rows]==[2599,2600,None]
    (out/"boundary.json").write_text(json.dumps(rows,indent=2)+"\n",encoding="utf-8")
    print(rows)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-path",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--threads",type=int,default=4)
    parser.add_argument("--generation-cap",type=int,default=96,choices=range(32,401),metavar="32-400")
    parser.add_argument("--suite",choices=("pilot","fixed","recovery","expanded","boundary"),default="pilot")
    parser.add_argument("--guard",action="store_true",help="Use the experimental grounded planner")
    args=parser.parse_args()
    if args.guard:
        evaluator.OpenAICompatiblePlanner=GroundedPlanner
    args.output.mkdir(parents=True,exist_ok=False)
    torch.set_num_threads(args.threads)
    tokenizer=AutoTokenizer.from_pretrained(args.model_path,local_files_only=True,trust_remote_code=False)
    model=AutoModelForCausalLM.from_pretrained(args.model_path,local_files_only=True,trust_remote_code=False,
                                              torch_dtype=torch.float32).eval()
    fixed=Path("data/test_plan.json")
    if args.suite=="pilot":
        requested={"T01","T12","T24","T29","T32","T33","T37","T39"}
        base=json.loads(fixed.read_text(encoding="utf-8-sig"))
        base.update(plan_version="V11-Qwen-review-pilot-1",cases=[row for row in base["cases"] if row["id"] in requested])
        assert len(base["cases"])==8
        assigned=args.output/"pilot_cases.json"
        assigned.write_text(json.dumps(base,indent=2)+"\n",encoding="utf-8")
        trials=[("v3_01",assigned,"v3",.1,False,True),
                ("v3_03",assigned,"v3",.3,False,True),
                ("v3_router_01",assigned,"v3",.1,True,True)]
    elif args.suite=="boundary":
        trials=[]
    elif args.suite=="fixed":
        trials=[("v3_fixed_01",fixed,"v3",.1,False,True)]
    elif args.suite=="recovery":
        plan=Path("data/recovery_comparison.json")
        trials=[("model_recovery",plan,"v3",.1,False,True),("fixed_order_recovery",plan,"v3",.1,False,False)]
    else:
        plan=Path("data/review_hard_cases.json")
        trials=[(f"hard_{v}",plan,v,.1,False,True) for v in ("v1","v2","v3")]
    if args.guard and args.suite=="pilot":
        trials=trials[:1]
    metadata={"experimental_guard":args.guard,"model":MODEL,"checkpoint":args.model_path.name,"transformers":transformers.__version__,
              "torch":torch.__version__,"platform":platform.platform(),"local_cpu_dtype":"float32",
              "generation_cap":args.generation_cap,"threads":args.threads,"seed_per_run":118}
    (args.output/"runtime.json").write_text(json.dumps(metadata,indent=2)+"\n",encoding="utf-8")
    with endpoint(tokenizer,model,args.generation_cap) as base_url:
        os.environ.update(SERVICEMATE_BASE_URL=base_url,SERVICEMATE_API_KEY="local-inference-no-secret")
        if args.suite=="boundary":
            run_boundary(tokenizer,base_url,args.output)
        for name,plan,version,temp,router,recovery in trials:
            torch.manual_seed(118)
            start=perf_counter()
            status=evaluate(plan,args.output/f"{name}.jsonl",args.output/f"{name}.json","llm",
                            MODEL,version,temp,0,router,model_recovery=recovery)
            print(f"{name}: evaluation exit {status}, elapsed {perf_counter()-start:.1f} s",flush=True)


if __name__=="__main__":
    main()

