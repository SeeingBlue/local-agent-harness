#!/usr/bin/env python3
"""Material ledger: deterministic gate for unprompted model calls.
New material = new episodes/record since last processed watermark,
due intentions, corrections. No material -> no model call."""
import json, time
from pathlib import Path
VAULT=Path.home()/"human-memory-vault"
LEDGER=Path.home()/"agent-dashboard/material-ledger.json"
def load():
    return json.loads(LEDGER.read_text()) if LEDGER.exists() else {"watermark":0,"processed":[]}
def new_material():
    led=load(); items=[]
    for store in ("episodic","record"):
        for p in (VAULT/store).rglob("*.md"):
            if p.name=="index.md": continue
            if p.stat().st_mtime>led["watermark"] and str(p) not in led["processed"]:
                items.append(str(p))
    intentions=[str(p) for p in (VAULT/"prediction/intentions").glob("*.md") if p.name!="index.md"]
    return items, intentions
def mark_processed(items):
    led=load(); led["processed"]=(led["processed"]+items)[-500:]
    led["watermark"]=time.time()
    LEDGER.write_text(json.dumps(led))
if __name__=="__main__":
    items,intentions=new_material()
    print(json.dumps({"new":len(items),"intentions":len(intentions)}))

import datetime, re
def due_intentions(now=None):
    """Timed intentions whose HH:MM passed today (or repeat matches)
    and not yet fired today. Returns paths; caller marks fired."""
    now = now or datetime.datetime.now().astimezone()
    fired = load().get("fired", {})
    due = []
    for p in (VAULT/"prediction/intentions").glob("*.md"):
        if p.name == "index.md": continue
        text = p.read_text()
        m = re.search(r"x-hmv-at:\s*(\d{2}):(\d{2})", text)
        if not m: continue
        rep = re.search(r"x-hmv-repeat:\s*(\w+)", text)
        if rep and rep.group(1) == "weekdays" and now.weekday() >= 5: continue
        when = now.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0)
        if when <= now and fired.get(str(p)) != now.date().isoformat():
            due.append(str(p))
    return due
def mark_fired(paths):
    led = load(); led.setdefault("fired", {})
    today = datetime.datetime.now().astimezone().date().isoformat()
    for p in paths: led["fired"][p] = today
    LEDGER.write_text(json.dumps(led))
