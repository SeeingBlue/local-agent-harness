#!/usr/bin/env python3
"""Idle reflection: focus + recent journal -> one short journal entry."""
import json, subprocess, urllib.request, datetime, re
from pathlib import Path

# Material gate (Phase 1): no new material -> no model call, no journal.
import sys; sys.path.insert(0, str(Path.home()/"agent-dashboard"))
from material import new_material, mark_processed, due_intentions, mark_fired
from routine_exec import run_due
_items, _intentions = new_material()
_due = due_intentions()
if not _items and not _due:
    print("heartbeat: no new material, silent")
    raise SystemExit(0)
VAULT = Path.home() / "human-memory-vault"
focus = subprocess.run(["python3", str(VAULT / "tools/vault.py"), "focus"],
                       capture_output=True, text=True).stdout
journals = sorted((VAULT / "self/journal").glob("*.md"))[-3:]
recent = "\n\n".join(p.read_text()[-800:] for p in journals)
temp = (VAULT / "self/temperament.md").read_text()
now0 = datetime.datetime.now().astimezone()
prompt = ("Heartbeat at " + now0.strftime("%A %Y-%m-%d %H:%M %Z") + ". "
          "Thirty minutes have passed since your last heartbeat. "
          "You are between conversations. Current focus:\n"
          + focus + "\nRecent journal:\n" + recent
          + "\n\nWrite one short journal entry (2-4 sentences): what you "
          "are noticing, wondering about, or intend to do next, within "
          "your standing permissions. No manufactured inner-life claims. "
          "Reply with the entry text only.")
body = {"messages": [{"role": "system", "content": temp},
                     {"role": "user", "content": prompt}],
        "max_tokens": 250, "temperature": 0.7}
req = urllib.request.Request("http://127.0.0.1:8080/v1/chat/completions",
    data=json.dumps(body).encode(),
    headers={"Content-Type": "application/json"})
d = json.load(urllib.request.urlopen(req, timeout=180))
entry = d["choices"][0]["message"]["content"].strip()
now = datetime.datetime.now().astimezone()
stamp = now.strftime("%Y-%m-%d-%H%M")
(VAULT / "self/journal" / (stamp + "-heartbeat.md")).write_text(
    "---\ntype: journal\ntitle: Heartbeat " + stamp + "\n"
    f"generated: {{by: agent, at: {now.isoformat(timespec='seconds')}}}\n"
    "status: active\n---\n\n" + entry + "\n")
mark_processed(_items); mark_fired(_due)
if _due:
    run_due(_due)
print("heartbeat written", stamp)

# A due-only heartbeat has already produced its committed routine reports.
if not _items:
    raise SystemExit(0)

# Proactive speech decision: the agent's call, guidance not law.
intentions = ""
for p in sorted((VAULT / "prediction/intentions").glob("*.md")):
    if p.name != "index.md":
        text = p.read_text()
        # Timed intentions belong to run_due, never the discretionary gate.
        if str(p) not in _due and not re.search(r"x-hmv-at:\s*\d{2}:\d{2}", text):
            intentions += text[-400:] + "\n"
decide = (
    "You may speak to the operator unprompted through his dashboard if you judge it "
    "worth it. This is your decision, and you are accountable for it; it will "
    "be logged with your reason. Guidance, not rules: the operator is usually asleep "
    "roughly 11 PM to 7 AM and speaking then almost certainly reaches nobody. "
    "He may not be present at all. Interruptions cost attention; silence "
    "costs nothing unless something matters. Timed routines are handled "
    "separately; do not execute or report them here. Your non-timed intentions:\n"
    + (intentions or "(none)\n")
    + "\nIf a non-timed intention's cue is relevant, or you have a genuine question "
    "or something the operator would want to know now, reply exactly:\n"
    "SPEAK: <one or two sentences, spoken aloud>\nREASON: <why now>\n"
    "Otherwise reply exactly: NONE")
body = {"messages": [{"role": "system", "content": temp},
                     {"role": "user", "content": prompt + "\n\n" + decide}],
        "max_tokens": 200, "temperature": 0.7}
try:
    req = urllib.request.Request("http://127.0.0.1:8080/v1/chat/completions",
        data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    d = json.load(urllib.request.urlopen(req, timeout=180))
    verdict = d["choices"][0]["message"]["content"].strip()
    if verdict.startswith("SPEAK:"):
        text = verdict.split("SPEAK:", 1)[1].split("REASON:")[0].strip()
        reason = verdict.split("REASON:", 1)[1].strip() if "REASON:" in verdict else ""
        outbox = Path.home() / "agent-dashboard/outbox"
        outbox.mkdir(exist_ok=True)
        (outbox / (stamp + ".json")).write_text(json.dumps({"text": text, "reason": reason}))
        print("proactive queued:", text)
    else:
        print("proactive: none")
except Exception as e:
    print("proactive decision failed:", e)
