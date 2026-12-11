"""Repeatable supplemental V11 evidence; real subprocesses and budget comparison."""
import argparse, json, subprocess, sys, tempfile
from pathlib import Path
from .budget import build_context
from .logging import EventLogger
from .store import Store

def main():
    p=argparse.ArgumentParser();p.add_argument('--output',default='artifacts/supplemental');args=p.parse_args()
    out=Path(args.output);out.mkdir(parents=True,exist_ok=False)
    log=EventLogger(out/'evidence.jsonl')
    transcript=[]
    with tempfile.TemporaryDirectory() as d:
        db=Path(d)/'test.sqlite'
        def run(day, messages, checks):
            cmd=[sys.executable,'-m','servicemate','--offline','--date',day,'--db',str(db),'--log',str(out/'process_calls.jsonl')]
            r=subprocess.run(cmd,input='demo-resident\n'+'\n'.join(messages)+'\n/quit\n',text=True,capture_output=True,check=True)
            transcript.append('Fresh process, simulated session date '+day+'\n'+r.stdout)
            for text in checks: assert text in r.stdout, r.stdout
            log.emit('process_check',status='passed',result_count=len(checks))
        run('2026-12-04',['Remember that I prefer morning clubhouse','yes','Book Clubhouse facility on 2026-12-22 at 10:00'],['saved that preference','Would you like me to book'])
        run('2026-12-05',['yes','What do you remember about me?','Remember that I prefer evening clubhouse','yes'],['Booking confirmed','morning clubhouse','saved that preference'])
        run('2026-12-06',['What do you remember about me?','Forget my preference'],['evening clubhouse','forgot that saved fact'])
        run('2026-12-07',['What do you remember about me?'],['Booked Clubhouse'])
        assert 'evening clubhouse' not in transcript[-1]
        store=Store(db); assert store.counts('demo-resident')['memories']==0; assert store.counts('demo-resident')['bookings']==1
        # Directly verify a forgotten unsaved preference cannot be resurrected by the original session.
        store.open_session('demo-resident','old-session','2026-12-04')
        store.set_state('demo-resident','old-session',{'consent_pending':{'fact_key':'preference','fact_value':'synthetic old preference'}})
        store.forget_memory('demo-resident','preference')
        assert 'consent_pending' not in store.get_state('demo-resident','old-session')
        log.emit('privacy_check',status='passed',result_count=1);store.close()
    (out/'restart_console.txt').write_text('\n'.join(transcript))
    system=(Path(__file__).parent/'prompts/system_v2.txt').read_text()
    history=['Prior turn: request processed by dialogue manager.']*40
    facts=[('preference','morning clubhouse'),('past request','Booked Clubhouse on 2026-12-22 at 10:00')]
    rows=[]
    for strategy in ('priority','history_first'):
        ctx,meta=build_context(system,'Check my dues',{},facts,history,strategy)
        assert ctx is not None and meta['input_bound']<=2600
        log.emit('budget_comparison',**meta)
        rows.append(meta)
    (out/'budget_comparison.json').write_text(json.dumps(rows,indent=2)+'\n')
    print('Fresh-process checks, cross-session privacy check and budget comparison passed.')
if __name__=='__main__': main()
