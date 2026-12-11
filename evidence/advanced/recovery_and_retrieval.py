"""Compare enabled recovery policies and rank real synthetic SQLite memories."""
import argparse
from collections import Counter
from contextlib import closing
from pathlib import Path
import json
import math
import re
import tempfile

from servicemate.agent import ServiceMate
from servicemate.logging import EventLogger
from servicemate.memory import rank_facts, terms
from servicemate.planner import RuleBasedPlanner
from servicemate.store import Store
from servicemate.tools import ServiceTools

DAY="2026-12-22"


class ReverseProbePlanner(RuleBasedPlanner):
    def choose_recovery_slot(self, candidates, occupied):
        return candidates[-1]


def recover(log, folder):
    fixtures=[
        ("early_overlap", "09:30", ["10:00"]), ("opening", "08:00", ["08:00"]),
        ("late_choice", "13:00", ["13:00"]), ("closing", "17:00", ["17:00"]),
        ("repeated_conflict", "11:00", ["11:00","12:00"]), ("direct", "10:30", []),
        ("edge_slot", "16:00", ["16:00"]), ("half_hour", "15:00", ["15:30"]),
    ]
    results=[]
    for case,want,occupied in fixtures:
        for name,planner in (("earliest_first",RuleBasedPlanner()),("latest_first",ReverseProbePlanner())):
            log.set_context(case,name)
            with closing(Store(folder/f"{case}-{name}.sqlite")) as store:
                store.open_session("demo","s",DAY)
                for i,hour in enumerate(occupied):
                    store.book("fixture","Hall",DAY,hour,f"fixture-{i}")
                valid={
                    f"{i//60:02d}:{i%60:02d}"
                    for i in range(8*60,17*60+1,30)
                    if store.check_availability("Hall",DAY,f"{i//60:02d}:{i%60:02d}")[0]
                }
                start=int(want[:2])*60+int(want[-2:])
                alternatives={f"{v//60:02d}:{v%60:02d}" for v in (start+30,start+60,start+90)} & valid
                agent=ServiceMate(store,ServiceTools(store,log),planner,log)
                reply=agent.handle_turn("demo","s",f"Book Hall on {DAY} at {want}")
                offered=re.search(r"later slot is available at (\d\d:\d\d)",reply)
                hour=offered.group(1) if offered else None
                if want in valid:
                    passed=hour is None and "Reply yes or no" in reply
                elif alternatives:
                    passed=hour in alternatives and "not booked" in reply
                else:
                    passed=hour is None and "not available" in reply
                assert store.counts("demo")["bookings"]==0
                log.emit("workflow_result",status="passed" if passed else "failed")
                results.append(dict(case=case,policy=name,passed=passed,offered=hour,
                                    delay_minutes=(int(hour[:2])*60+int(hour[-2:])-start) if hour else None))
    events=[json.loads(s) for s in log.path.read_text(encoding="utf-8").splitlines()]
    for row in results:
        row["candidate_probes"]=sum(e["event"]=="replan" and e.get("test_case_id")==row["case"]
                                     and e.get("category")==row["policy"] for e in events)
    return results


def idf_rank(query, facts):
    bag=[terms(" ".join(f)) for f in facts]
    q=terms(query)
    counts=Counter(token for doc in bag for token in doc)
    return sorted(facts,key=lambda f:sum(math.log((1+len(facts))/(1+counts[t]))+1
                                         for t in q & terms(" ".join(f))),reverse=True)


def retrieve(folder):
    db=folder/"retrieval.sqlite"
    with closing(Store(db)) as store:
        store.save_memory("demo","preferred time","morning")
        store.save_memory("demo","preferred clubhouse","quiet clubhouse")
        store.book("demo","Terrace",DAY,"09:00","terrace-book")
        store.create_complaint("demo","Lift","Synthetic service issue","lift-complaint")
        store.book("demo","Hall",DAY,"13:00","hall-book")
        store.create_complaint("demo","Lobby","Synthetic service issue","lobby-complaint")
        store.save_memory("other","preferred time","FOREIGN_PRIVATE")
    cases=[
        ("morning preference","preferred time","morning"),
        ("quiet clubhouse preference","preferred clubhouse","quiet clubhouse"),
        ("my Terrace booking","past request",f"Booked Terrace on {DAY} at 09:00"),
        ("my Hall booking","past request",f"Booked Hall on {DAY} at 13:00"),
        ("lift complaint","past request","Created a complaint for Lift"),
        ("lobby complaint","past request","Created a complaint for Lobby"),
        ("latest complaint","past request","Created a complaint for Lobby"),
        ("most recent request","past request","Created a complaint for Lobby"),
    ]
    with closing(Store(db)) as store:
        facts=store.read_memory("demo")
        assert len(facts)==6 and all("FOREIGN_PRIVATE" not in str(f) for f in facts)
        newest=[tuple(row) for row in store.db.execute("""
            SELECT label, value FROM (
                SELECT fact_key AS label,fact_value AS value,updated_at AS stamp FROM memories WHERE customer_id=?
                UNION ALL
                SELECT 'past request',summary,created_at FROM episodic_memories WHERE customer_id=?
            ) ORDER BY stamp DESC
        """,("demo","demo"))]
        rows=[]
        for query,key,target in cases:
            gold=(key,target)
            assert gold in facts
            for name,ranked in (("newest_first",newest),("production_overlap",rank_facts(query,facts)),
                                ("idf_weighted",idf_rank(query,facts))):
                rows.append({"query":query,"strategy":name,"target":gold,"first":ranked[0],
                             "hit1":ranked[0]==gold,"hit3":gold in ranked[:3]})
        store.save_memory("demo","preferred time","evening")
        assert ("preferred time","morning") not in store.read_memory("demo")
        store.forget_memory("demo","preferred time")
    with closing(Store(db)) as store:
        after=store.read_memory("demo")
        assert not any(k=="preferred time" for k,_ in after)
        assert ("preferred time","FOREIGN_PRIVATE") in store.read_memory("other")
    return rows


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output",type=Path,required=True)
    out=p.parse_args().output
    out.mkdir(parents=True,exist_ok=False)
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        workflows=recover(EventLogger(out/"recovery_events.jsonl"),root)
        retrieval=retrieve(root)
    summary={"recovery":{},"retrieval":{}}
    for key in ("earliest_first","latest_first"):
        rows=[x for x in workflows if x["policy"]==key]
        delays=[x["delay_minutes"] for x in rows if x["delay_minutes"] is not None]
        summary["recovery"][key]={"passes":sum(x["passed"] for x in rows),"cases":len(rows),
            "total_candidate_probes":sum(x["candidate_probes"] for x in rows),"mean_offer_delay_minutes":sum(delays)/len(delays)}
    for key in ("newest_first","production_overlap","idf_weighted"):
        rows=[x for x in retrieval if x["strategy"]==key]
        summary["retrieval"][key]={"hit1":sum(x["hit1"] for x in rows),"hit3":sum(x["hit3"] for x in rows),"queries":len(rows)}
    (out/"observations.json").write_text(json.dumps({"recovery":workflows,"retrieval":retrieval},indent=2)+"\n",encoding="utf-8")
    (out/"summary.json").write_text(json.dumps(summary,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(summary))


if __name__=="__main__":
    main()
