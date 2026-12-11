#!/usr/bin/env python3
"""Weekly identity review: behavior vs temperament, journal drift check."""
import json, urllib.request, datetime
from pathlib import Path
VAULT=Path.home()/"human-memory-vault"
temp=(VAULT/"self/temperament.md").read_text()
journals=sorted((VAULT/"self/journal").glob("*.md"))[-14:]
recent="\n\n".join(p.read_text()[-600:] for p in journals)
audit=Path.home()/"agent-dashboard/proactive-audit.jsonl"
proactive=audit.read_text()[-1000:] if audit.exists() else "(no proactive utterances yet)"
prompt=("Identity review. Your temperament:\n"+temp+"\nRecent journal:\n"+recent+
 "\nProactive speech log:\n"+proactive+
 "\n\nWrite a review with three sections: (1) Where my behavior matched my "
 "temperament, with evidence. (2) Where it did not, including any journal "
 "entries that claimed felt experience I cannot verify. (3) One adjustment "
 "I propose, to temperament or habit, for the operator to approve. Be concrete and "
 "self-critical. No manufactured inner-life claims.")
body={"messages":[{"role":"user","content":prompt}],"max_tokens":900,"temperature":0.4}
req=urllib.request.Request("http://127.0.0.1:8080/v1/chat/completions",data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
out=json.load(urllib.request.urlopen(req,timeout=300))["choices"][0]["message"]["content"].strip()
now=datetime.datetime.now().astimezone(); stamp=now.strftime("%Y-%m-%d")
(VAULT/f"self/identity-reviews/{stamp}-review.md").write_text(
 f"---\ntype: identity-review\ntitle: Identity review {stamp}\ngenerated: {{by: agent, at: {now.isoformat(timespec='seconds')}}}\nstatus: active\n---\n\n"+out+"\n")
print("identity review written",stamp)
