#!/usr/bin/env python3
"""Background mind-wandering, capped: max 4 cycles/day, ~3500 output
tokens/day, >=80% expected discard. Output quarantined hypotheses only.
Kill criterion: alternating on/off weeks, no gain -> remove timer."""
import json, random, datetime, urllib.request
from pathlib import Path
VAULT=Path.home()/"human-memory-vault"
LOG=Path.home()/"agent-dashboard/wander-log.jsonl"
today=datetime.date.today().isoformat()
runs=[json.loads(l) for l in LOG.read_text().splitlines()] if LOG.exists() else []
if sum(1 for r in runs if r["date"]==today)>=4:
    print("wander: daily cap reached"); raise SystemExit(0)
episodes=[p for p in (VAULT/"episodic").glob("*.md") if p.name!="index.md"]
if len(episodes)<3:
    print("wander: too little material"); raise SystemExit(0)
a,b=random.sample(episodes,2)
prompt=("Two memories. Is there ONE genuine missed connection, supported "
 "by both texts, with a falsifiable test? Most pairs have none: reply "
 "exactly NONE unless clearly supported.\n\nA:\n"+a.read_text()[-700:]+"\n\nB:\n"+b.read_text()[-700:])
body={"messages":[{"role":"user","content":prompt}],"max_tokens":300,"temperature":0.5}
req=urllib.request.Request("http://127.0.0.1:8080/v1/chat/completions",data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
out=json.load(urllib.request.urlopen(req,timeout=300))["choices"][0]["message"]["content"].strip()
kept=len(out)>80 and not out.upper().startswith("NONE")
if kept:
    now=datetime.datetime.now().astimezone()
    p=VAULT/f"prediction/hypotheses/{today}-wander-{now.strftime('%H%M')}.md"
    p.write_text(f"---\ntype: hypothesis\ntitle: Wandering connection {today}\ngenerated: {{by: agent, at: {now.isoformat(timespec='seconds')}}}\nstatus: quarantined\nx-hmv-epistemic: hypothesis\n---\n\nSources: {a.name}, {b.name}\n\n"+out+"\n")
with LOG.open("a") as f: f.write(json.dumps({"date":today,"at":datetime.datetime.now().astimezone().isoformat(timespec="seconds"),"a":a.name,"b":b.name,"kept":kept})+"\n")
print("wander:","kept" if kept else "discarded")
