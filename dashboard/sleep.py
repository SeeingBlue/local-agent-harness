#!/usr/bin/env python3
"""Sleep queue (Phase 1): bounded nightly pass. Consolidate, then at most
one hypothesis from cross-episode pairing into quarantine store.
No material -> zero model calls. Dreaming/recombination locked until
maturity gate (>=15 episodes, >=5 active days)."""
import json, re, subprocess, urllib.request, datetime, sys
from pathlib import Path
sys.path.insert(0,str(Path.home()/"agent-dashboard"))
from material import new_material, mark_processed
VAULT=Path.home()/"human-memory-vault"
items,intentions=new_material()
episodes=[p for p in (VAULT/"episodic").glob("*.md") if p.name!="index.md"]
days=len({p.name[:10] for p in episodes})
print(f"sleep: {len(items)} new, {len(episodes)} episodes, {days} active days")
subprocess.run(["python3",str(Path.home()/"agent-dashboard/consolidate.py")])
if len(episodes)>=15 and days>=5 and items:
    text="\n\n".join(p.read_text()[-800:] for p in sorted(episodes)[-6:])
    prompt=("Find ONE missed connection between two different episodes below. "
      "Cite both. State a falsifiable test. If none is genuinely supported, "
      "reply exactly NONE.\n\n"+text)
    body={"messages":[{"role":"user","content":prompt}],"max_tokens":350,"temperature":0.4}
    req=urllib.request.Request("http://127.0.0.1:8080/v1/chat/completions",data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
    out=json.load(urllib.request.urlopen(req,timeout=300))["choices"][0]["message"]["content"].strip()
    if out!="NONE":
        now=datetime.datetime.now().astimezone()
        p=VAULT/f"prediction/hypotheses/{now.strftime('%Y-%m-%d')}-connection.md"
        p.write_text(f"---\ntype: hypothesis\ntitle: Overnight connection {now.date()}\ngenerated: {{by: agent, at: {now.isoformat(timespec='seconds')}}}\nstatus: quarantined\n---\n\n"+out+"\n")
        print("hypothesis quarantined")
else:
    print("recombination locked: maturity gate not met or no material")
mark_processed(items)
# Morning brief: only if night produced something; capped, quarantined hypotheses excluded
brief_dir=VAULT/"prediction/briefs"; brief_dir.mkdir(parents=True,exist_ok=True)
new_facts=[p.name for p in (VAULT/"semantic/entities").glob("*.md") if p.stat().st_mtime>__import__('time').time()-86400]
if items or new_facts:
    import datetime as _dt
    d=_dt.date.today().isoformat()
    (brief_dir/f"{d}-morning.md").write_text(f"---\ntype: brief\ntitle: Morning brief {d}\nstatus: open\n---\n\nProcessed {len(items)} new items overnight. New/updated facts: {', '.join(new_facts) or 'none'}.\n")
    print("morning brief written")
