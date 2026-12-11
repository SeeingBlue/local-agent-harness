#!/usr/bin/env python3
"""Nightly consolidation: episodes -> semantic facts + preferences. Decay after."""
import json, re, subprocess, urllib.request, datetime
from pathlib import Path
VAULT=Path.home()/"human-memory-vault"
state_f=Path.home()/"agent-dashboard/consolidated.json"
done=set(json.loads(state_f.read_text())) if state_f.exists() else set()
episodes=[p for p in sorted((VAULT/"episodic").glob("*.md")) if p.name!="index.md" and p.name not in done]
if episodes:
    text="\n\n".join(p.read_text()[-1200:] for p in episodes[-10:])
    prompt=("Consolidate these episodes into durable knowledge. Extract only facts "
      "supported by the text: things about the operator, his preferences, decisions, "
      "commitments, and facts about the agent herself. No speculation, no inner-life "
      "claims. Reply JSON only: {\"facts\":[{\"topic\":\"short-slug\",\"fact\":\"one sentence\"}],"
      "\"preferences\":[{\"topic\":\"short-slug\",\"statement\":\"one sentence\"}]}\n\n"+text)
    body={"messages":[{"role":"user","content":prompt}],"max_tokens":800,"temperature":0.2}
    req=urllib.request.Request("http://127.0.0.1:8080/v1/chat/completions",data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
    out=json.load(urllib.request.urlopen(req,timeout=300))["choices"][0]["message"]["content"]
    m=re.search(r"\{.*\}",out,re.S)
    data=json.loads(m.group(0)) if m else {"facts":[],"preferences":[]}
    now=datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    for f in data.get("facts",[]):
        slug=re.sub(r"[^a-z0-9-]","",f["topic"].lower().replace(" ","-"))[:50]
        p=VAULT/f"semantic/entities/{slug}.md"
        if p.exists():
            p.write_text(p.read_text()+f"\n- {f['fact']} (consolidated {now})\n")
        else:
            p.write_text(f"---\ntype: entity\ntitle: {slug}\ngenerated: {{by: agent, at: {now}}}\nstatus: active\n---\n\n- {f['fact']}\n")
    prefdir=VAULT/"self/preferences"; prefdir.mkdir(exist_ok=True)
    for f in data.get("preferences",[]):
        slug=re.sub(r"[^a-z0-9-]","",f["topic"].lower().replace(" ","-"))[:50]
        (prefdir/f"{slug}.md").write_text(f"---\ntype: preference\ntitle: {slug}\ngenerated: {{by: agent, at: {now}}}\nstatus: active\n---\n\n{f['statement']}\n")
    done.update(p.name for p in episodes)
    state_f.write_text(json.dumps(sorted(done)))
    print("consolidated",len(episodes),"episodes ->",len(data.get("facts",[])),"facts",len(data.get("preferences",[])),"preferences")
else:
    print("nothing new to consolidate")
subprocess.run(["python3",str(VAULT/"tools/vault.py"),"decay","--apply"])
