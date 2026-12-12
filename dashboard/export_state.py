#!/usr/bin/env python3
"""Overwrite sample state.json fields with live vault/model data."""
import json, subprocess, urllib.request, datetime, re, os, math
from pathlib import Path
ROOT = Path(__file__).parent
VAULT = Path.home() / "human-memory-vault"
s = json.loads((ROOT / "state.sample.json").read_text())
now = datetime.datetime.now().astimezone()
s["sample"] = False
s["generated_at"] = now.isoformat(timespec="seconds")
name = (ROOT / "agent-name.txt").read_text().strip() if (ROOT / "agent-name.txt").exists() else "Agent"
s["agent"].update(name=name, name_is_placeholder=False, host="bluse2",
                  status="idle", status_detail="Live")
s["agent"]["vault"].update(path="~/human-memory-vault", okf_version="0.3",
                            git_head="none", dirty_files=0)
try:
    h = json.load(urllib.request.urlopen("http://127.0.0.1:8080/health", timeout=5))
    s["model"]["server"]["health"] = h.get("status", "ok")
except Exception:
    s["model"]["server"]["health"] = "down"
s["model"]["server"]["n_ctx"] = 65536
try:
    out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu",
                          "--format=csv,noheader,nounits"],
                         capture_output=True, text=True).stdout.strip()
    used, total, util = [int(x) for x in out.split(",")]
    s["model"]["gpu"].update(total_mib=total, util_pct=util)
except Exception:
    pass
stats = json.loads(subprocess.run(["python3", str(VAULT / "tools/vault.py"), "stats"],
                                  capture_output=True, text=True).stdout)
if isinstance(s.get("stats"), dict):
    s["stats"].update(total_concepts=stats["concepts"], by_type=stats["by_type"])
# stores: real counts per directory
store_dirs = {"working": "working", "episodic": "episodic",
              "semantic": "semantic", "procedural": "procedural",
              "record": "record", "self": "self",
              "prediction": "prediction"}
for store in s.get("stores", []):
    d = VAULT / store_dirs.get(store["id"], store["id"])
    files = [p for p in d.rglob("*.md") if p.name != "index.md"] if d.exists() else []
    store["count"] = len(files)
    store["recent"] = []
    if files:
        latest = max(files, key=lambda p: p.stat().st_mtime)
        store["last_write"] = datetime.datetime.fromtimestamp(
            latest.stat().st_mtime).astimezone().isoformat(timespec="seconds")
# self: real journal + temperament
journals = sorted((VAULT / "self/journal").glob("*.md"))
journals = [p for p in journals if p.name != "index.md"]
entries = []
for p in journals[-8:]:
    text = p.read_text()
    body = text.split("---", 2)[-1].strip()
    title = re.search(r"title: (.+)", text)
    entries.append({"id": "self/journal/" + p.name,
                    "title": title.group(1) if title else p.stem,
                    "at": datetime.datetime.fromtimestamp(p.stat().st_mtime).astimezone().isoformat(timespec="seconds"),
                    "body": body[:600], "excerpt": body[:280], "tempo": "reflection", "tags": []})
s["self"]["journal"] = entries
temp_text = (VAULT / "self/temperament.md").read_text() if (VAULT / "self/temperament.md").exists() else ""
for trait in s["self"].get("temperament", {}).get("traits", []):
    m = re.search(r"- " + re.escape(str(trait.get("id", ""))) + r": ([0-9.]+)", temp_text)
    if m and "value" in trait:
        trait["value"] = float(m.group(1))
# working focus: real
try:
    focus = json.loads(subprocess.run(["python3", str(VAULT / "tools/vault.py"), "focus"],
                                      capture_output=True, text=True).stdout)
    if isinstance(focus, list) and focus:
        s["working"]["focus"] = focus
    s["working"]["updated_at"] = s["generated_at"]
except Exception:
    pass
# prediction: real intentions only, no template leftovers
intentions=[]
for f in sorted((VAULT/"prediction/intentions").glob("*.md")):
    if f.name=="index.md": continue
    text=f.read_text(); body=text.split("---",2)[-1].strip()
    title=re.search(r"title: (.+)",text)
    cue=re.search(r"cue: (.+)",text)
    intentions.append({"id":"prediction/intentions/"+f.name,
      "text":title.group(1) if title else body[:120],
      "cue":{"type":"context","value":cue.group(1) if cue else ""},
      "status":"open","priority":"normal",
      "created":datetime.datetime.fromtimestamp(f.stat().st_mtime).astimezone().isoformat(timespec="seconds")})
if isinstance(s.get("prediction"),dict):
    s["prediction"]["intentions"]=intentions
    s["prediction"]["expectations"]=[]
    s["prediction"]["briefs"]=[]
if isinstance(s.get("recall_index"),dict):
    s["recall_index"]={"entries":[],"note":"recall index not yet built"}

# --- honesty pass: no template numbers anywhere ---
s["agent"]["since"]="2026-12-10T11:57:00-05:00"
try:
    chats=[json.loads(f.read_text()) for f in (ROOT/"chats").glob("*.json")]
    msgs=[m for c in chats for m in c.get("messages",[])]
    s["agent"]["turns_today"]=sum(1 for m in msgs if m.get("role")=="user")
    ts=[m["ts"] for m in msgs if m.get("ts")]
    s["agent"]["last_turn_at"]=datetime.datetime.fromtimestamp(max(ts)).astimezone().isoformat(timespec="seconds") if ts else None
except Exception:
    s["agent"]["turns_today"]=0; s["agent"]["last_turn_at"]=None
s["model"]["server"]["build"]="b12040"
s["model"]["server"]["flags"]="--n-gpu-layers 99 --cpu-moe --moe-cache-mib 8192 -c 65536 --jinja"
s["model"]["server"]["ctx_used"]=None
s["model"]["gpu"]["name"]="RTX 5070 Ti"
s["model"]["gpu"]["segments"]=[]
s["model"]["ram"]["segments"]=[]
for k in list(s["model"].get("expert_cache",{})):
    if k!="capacity_mib": s["model"]["expert_cache"][k]=None
s["model"]["expert_cache"]["per_layer_resident"]=[]
for k in ("decode_tps","prefill_tps"):
    s["model"]["throughput"][k]=None
s["model"]["throughput"]["history_decode_tps"]=[]
if isinstance(s.get("stats"),dict):
    s["stats"]["total"]=stats["concepts"]
    s["stats"]["by_store"]={st["id"]:st["count"] for st in s.get("stores",[])}
    s["stats"]["trust"]={"unverified":stats["concepts"],"machine-confirmed":0,"human-reviewed":0}
    s["stats"]["status"]={"draft":stats["concepts"],"stable":0,"deprecated":0}
    s["stats"]["validate"]={"ran_at":None,"checked":stats["concepts"],"warnings":0,"messages":[]}
    s["stats"]["decay"]={"ran_at":None,"d":0.5,"below_threshold":0,"archived":0}
s["working"]["activated"]=s["working"].get("focus",[])
prefs=[]
prefdir=VAULT/"self/preferences"
if prefdir.exists():
    for f in sorted(prefdir.glob("*.md")):
        if f.name=="index.md": continue
        body=f.read_text().split("---",2)[-1].strip()
        prefs.append({"id":"self/preferences/"+f.name,"subject":"josh","statement":body[:200],"confidence":None,"evidence_n":None,"last_confirmed":datetime.datetime.fromtimestamp(f.stat().st_mtime).astimezone().isoformat(timespec="seconds")})
s["self"]["preferences"]=prefs
reviews=[]
for f in sorted((VAULT/"self/identity-reviews").glob("*.md")):
    if f.name!="index.md": reviews.append({"id":"self/identity-reviews/"+f.name})
s["self"]["identity_reviews"]=reviews
s["self"]["temperament"]["label"]="Self-seeded"
s["self"]["temperament"]["summary"]="Curiosity-led; values set by the agent at birth, revised in identity review."
s["self"]["temperament"]["updated_at"]=datetime.datetime.fromtimestamp((VAULT/"self/temperament.md").stat().st_mtime).astimezone().isoformat(timespec="seconds")
if isinstance(s.get("prediction"),dict):
    s["prediction"]["calibration"]={"window_days":30,"resolved":0,"brier":None}

# real model numbers from llama-server metrics + nvidia-smi
try:
    raw=urllib.request.urlopen("http://127.0.0.1:8080/metrics",timeout=5).read().decode()
    m={}
    for line in raw.splitlines():
        if line.startswith("llamacpp:"):
            k,v=line.split(); m[k]=float(v)
    if m.get("llamacpp:predicted_tokens_seconds"):
        s["model"]["throughput"]["decode_tps"]=round(m["llamacpp:predicted_tokens_seconds"],1)
    if m.get("llamacpp:prompt_tokens_seconds"):
        s["model"]["throughput"]["prefill_tps"]=round(m["llamacpp:prompt_tokens_seconds"],1)
    s["model"]["server"]["slots_busy"]=int(m.get("llamacpp:requests_processing",0))
except Exception:
    pass
try:
    out=subprocess.run(["nvidia-smi","--query-gpu=memory.used","--format=csv,noheader,nounits"],capture_output=True,text=True).stdout.strip()
    s["model"]["gpu"]["used_mib"]=int(out)
except Exception:
    pass
# store by_type: real frontmatter counts
for store in s.get("stores",[]):
    d=VAULT/store_dirs.get(store["id"],store["id"])
    counts={}
    if d.exists():
        for f in d.rglob("*.md"):
            if f.name=="index.md": continue
            mm=re.search(r"^type: (.+)$",f.read_text()[:500],re.M)
            t=mm.group(1).strip() if mm else "unknown"
            counts[t]=counts.get(t,0)+1
    store["by_type"]=[{"type":k,"count":v} for k,v in sorted(counts.items())]
# --- v0.2 additions (2026-12-11 dashboard rev 2): real values or blank ---
s["schema"] = "agent-dashboard.state/0.2"
s["export_period_s"] = 60
s["consolidation"] = {"tempos": []}  # sample tempos removed; see rhythm.schedules
s["model"]["server"]["flags"] = "--n-gpu-layers 99 --cpu-moe --moe-cache-mib 8192 -c 65536 --jinja --metrics"
try:
    mi = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        k, _, v = line.partition(":")
        mi[k] = int(v.split()[0])
    s["model"]["ram"]["total_mib"] = mi["MemTotal"] // 1024
    s["model"]["ram"]["used_mib"] = (mi["MemTotal"] - mi["MemAvailable"]) // 1024
except Exception:
    pass

def _fm(p):
    try:
        t = p.read_text(errors="ignore")[:3000]
    except Exception:
        return {}
    d = {}
    for key in ("type", "title", "status", "x-hmv-epistemic", "epistemic", "x-hmv-at", "x-hmv-repeat", "at", "repeat"):
        m = re.search(r"^" + re.escape(key) + r":\s*(.+)$", t, re.M)
        if m:
            d[key] = m.group(1).strip().strip('"')
    m = re.search(r"generated:\s*\{by:[^,]+,\s*at:\s*([^}]+)\}", t)
    if m:
        d["generated_at"] = m.group(1).strip()
    return d

def _epi(d):
    e = d.get("x-hmv-epistemic") or d.get("epistemic")
    return e if e in ("observed", "derived", "self", "hypothesis") else None

def _iso(ts):
    return datetime.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")

_store_files = {}
for _sid, _sd in store_dirs.items():
    _d = VAULT / _sd
    _store_files[_sid] = [p for p in _d.rglob("*.md") if p.name != "index.md"] if _d.exists() else []
_all = [p for v in _store_files.values() for p in v]
# epistemic + quarantine counts, from frontmatter / quarantine paths
_ep = {"observed": 0, "derived": 0, "self": 0, "hypothesis": 0, "untagged": 0}
_q = {"total": 0, "by_type": {}, "by_store": {}, "by_origin": {}}
_status = {}
for _sid, _files in _store_files.items():
    for p in _files:
        d = _fm(p)
        e = _epi(d)
        _ep[e if e else "untagged"] += 1
        if d.get("status"):
            _status[d["status"]] = _status.get(d["status"], 0) + 1
        rel = str(p.relative_to(VAULT))
        if "quarantine" in rel or "hypotheses" in rel or d.get("status") == "quarantined":
            _q["total"] += 1
            t = d.get("type", "unknown")
            _q["by_type"][t] = _q["by_type"].get(t, 0) + 1
            _q["by_store"][_sid] = _q["by_store"].get(_sid, 0) + 1
            origin = str(p.parent.relative_to(VAULT))
            _q["by_origin"][origin] = _q["by_origin"].get(origin, 0) + 1
if isinstance(s.get("stats"), dict):
    s["stats"]["epistemic"] = _ep
    s["stats"]["quarantine"] = _q
    s["stats"]["status"] = _status
    s["stats"]["trust"] = {}
    s["stats"]["validate"] = {"ran_at": None, "checked": None, "warnings": None, "messages": []}
    s["stats"]["decay"] = {"ran_at": None, "d": 0.5, "below_threshold": None, "archived": None}
# stores: last_write from generated frontmatter (not bulk-rewrite mtime); recent items
for store in s.get("stores", []):
    files = [p for p in _store_files.get(store["id"], []) if "quarantine" not in str(p)]
    if not files:
        store["last_write"] = None
        store["recent"] = []
        continue
    dated = []
    for p in files:
        d = _fm(p)
        at = d.get("generated_at") or _iso(p.stat().st_mtime)
        dated.append((at, p, d))
    dated.sort(key=lambda x: x[0], reverse=True)
    store["last_write"] = dated[0][0]
    store["recent"] = [{"id": str(p.relative_to(VAULT)), "title": d.get("title") or p.stem,
                         "type": d.get("type"), "at": at, "epistemic": _epi(d)}
                        for at, p, d in dated[:5]]
# journal / preferences / identity reviews: real generated times + epistemic
for entry in s["self"].get("journal", []):
    p = VAULT / entry["id"]
    if p.exists():
        d = _fm(p)
        if d.get("generated_at"):
            entry["at"] = d["generated_at"]
        entry["epistemic"] = _epi(d)
for pref in s["self"].get("preferences", []):
    p = VAULT / pref["id"]
    if p.exists():
        d = _fm(p)
        if d.get("generated_at"):
            pref["last_confirmed"] = d["generated_at"]
        pref["epistemic"] = _epi(d)
for rev in s["self"].get("identity_reviews", []):
    p = VAULT / rev["id"]
    if p.exists():
        d = _fm(p)
        rev["title"] = d.get("title") or p.stem
        rev["at"] = d.get("generated_at")
        rev["status"] = None
# temperament: traits actually in the file; baselines are its birth values
_traits = {"curiosity": ("Curiosity", "focused", "exploring"), "caution": ("Caution", "bold", "careful"),
           "warmth": ("Warmth", "neutral", "warm"), "humor": ("Humor", "dry", "playful"),
           "initiative": ("Initiative", "waits", "acts")}
_tlist = []
for _tid, (_label, _lo, _hi) in _traits.items():
    m = re.search(r"- " + _tid + r": ([0-9.]+)", temp_text)
    if m:
        v = float(m.group(1))
        _tlist.append({"id": _tid, "label": _label, "low": _lo, "high": _hi, "value": v, "baseline": v})
if _tlist:
    s["self"]["temperament"]["traits"] = _tlist
    s["self"]["temperament"]["baseline_source"] = "birth values, self/temperament.md"
    _td = _fm(VAULT / "self/temperament.md")
    if _td.get("generated_at"):
        s["self"]["temperament"]["updated_at"] = _td["generated_at"]
# focus epistemic; activated de-duplicated (no second source exists)
for item in s["working"].get("focus", []):
    p = VAULT / item.get("path", "")
    if p.exists():
        item["epistemic"] = _epi(_fm(p))
s["working"]["activated"] = []
# turns today means today
try:
    _today = now.date()
    _msgs = [m for c in chats for m in c.get("messages", [])]
    s["agent"]["turns_today"] = sum(1 for m in _msgs if m.get("role") == "user" and m.get("ts")
                                    and datetime.datetime.fromtimestamp(m["ts"]).astimezone().date() == _today)
except Exception:
    pass
# intentions: timed fields + computed next fire
try:
    _ledger = json.loads((ROOT / "material-ledger.json").read_text()) if (ROOT / "material-ledger.json").exists() else {}
except Exception:
    _ledger = {}
_fired = _ledger.get("fired", {})
for inten in s["prediction"].get("intentions", []):
    p = VAULT / inten["id"]
    if not p.exists():
        continue
    d = _fm(p)
    at = d.get("x-hmv-at") or d.get("at")
    rep = d.get("x-hmv-repeat") or d.get("repeat")
    if at:
        inten["at"] = at
    if rep:
        inten["repeat"] = rep
    inten["epistemic"] = _epi(d)
    m = re.match(r"(\d{2}):(\d{2})", at or "")
    if m:
        cand = now.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
        for _ in range(8):
            ok_day = not (rep == "weekdays" and cand.weekday() >= 5)
            fired_today = _fired.get(str(p)) == cand.date().isoformat()
            if ok_day and cand > now and not fired_today:
                break
            cand += datetime.timedelta(days=7 if rep == "weekly" else 1)
        inten["next_fire_at"] = cand.isoformat(timespec="seconds")
# morning brief (latest) + briefs list
_briefs = []
for p in sorted((VAULT / "prediction/briefs").glob("*.md")):
    if p.name == "index.md":
        continue
    d = _fm(p)
    body = p.read_text().split("---", 2)[-1].strip()
    date = p.name[:10] if re.match(r"\d{4}-\d{2}-\d{2}", p.name) else None
    _briefs.append({"id": "prediction/briefs/" + p.name, "path": "prediction/briefs/" + p.name,
                    "title": d.get("title") or p.stem, "date": date, "produced": True,
                    "at": d.get("generated_at") or _iso(p.stat().st_mtime),
                    "items": [{"text": body, "kind": "note"}] if body else []})
s["prediction"]["briefs"] = _briefs
if _briefs:
    s["brief"] = _briefs[-1]
# proactive speech: audit log when it exists; absence + empty outbox = none yet
_audit = []
_ap = ROOT / "proactive-audit.jsonl"
if _ap.exists():
    for line in _ap.read_text().splitlines():
        try:
            _audit.append(json.loads(line))
        except Exception:
            pass
def _audit_at(a):
    v = a.get("at") or a.get("ts") or a.get("time")
    if isinstance(v, (int, float)):
        return datetime.datetime.fromtimestamp(v).astimezone()
    try:
        return datetime.datetime.fromisoformat(str(v))
    except Exception:
        return None
_audit_norm = []
for a in _audit:
    when = _audit_at(a)
    _audit_norm.append({"at": when.isoformat(timespec="seconds") if when else None,
                        "channel": a.get("channel", "dashboard"), "outcome": a.get("outcome", "sent"),
                        "trigger": a.get("reason") or a.get("trigger"), "text": a.get("text", "")})
_today_n = sum(1 for a in _audit if (_audit_at(a) and _audit_at(a).date() == now.date()))
s["proactive"] = {"cap_per_day": 6, "today": _today_n, "total": len(_audit_norm),
                  "breaker": "tripped" if _today_n >= 6 else "armed",
                  "last_at": _audit_norm[-1]["at"] if _audit_norm else None,
                  "audit": _audit_norm[-20:]}
# voice
_voice = {"wake_phrase": "Hey the agent", "always_on": True, "hidden_tab_listening": True,
          "calibrate_url": "/calibrate.html"}
try:
    for line in (ROOT / ".voice-env").read_text().splitlines():
        if line.startswith("MIRA_WAKE_PHRASE="):
            _voice["wake_phrase"] = line.split("=", 1)[1].strip()
except Exception:
    pass
try:
    _vb = json.loads((ROOT / "voice_baseline.json").read_text())
    _cal = ROOT / "voice_calibration.json"
    _voice["prosody_baseline"] = {"calibrated_at": _iso(_cal.stat().st_mtime) if _cal.exists() else None,
                                  "samples": _vb.get("global", {}).get("count")}
except Exception:
    pass
s["voice"] = _voice
# rhythm: ticks from heartbeat journal, wandering log, real timers
def _unit_props(unit):
    try:
        out = subprocess.run(["systemctl", "show", unit, "-p", "NextElapseUSecRealtime",
                              "-p", "LastTriggerUSec", "-p", "ExecMainStartTimestamp",
                              "-p", "ExecMainExitTimestamp", "-p", "ExecMainStatus", "-p", "ActiveState"],
                             capture_output=True, text=True, timeout=10).stdout
        return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    except Exception:
        return {}

def _sysd_time(v):
    if not v or v in ("n/a", "0"):
        return None
    try:
        dt = datetime.datetime.strptime(v, "%a %Y-%m-%d %H:%M:%S %Z")
        return dt.replace(tzinfo=now.tzinfo).isoformat(timespec="seconds")
    except Exception:
        return None
_ticks = []
try:
    _since = (now - datetime.timedelta(hours=25)).strftime("%Y-%m-%d %H:%M:%S")
    _out = subprocess.run(["journalctl", "-u", "agent-heartbeat.service", "--since", _since,
                           "--no-pager", "-o", "short-iso"], capture_output=True, text=True, timeout=20).stdout
    for line in _out.splitlines():
        if "heartbeat: no new material" in line:
            _ticks.append({"at": line[:25], "material": False})
        elif "heartbeat written" in line:
            _ticks.append({"at": line[:25], "material": True, "op": "journal"})
except Exception:
    pass
_ticks = [t for t in _ticks if t['at'] >= '2026-12-11T11:35:00']  # material gate installed then; earlier journals ungated
_today_ticks = [t for t in _ticks if t["at"][:10] == now.date().isoformat()]
_mat = [t for t in _ticks if t["material"]]
_wander_runs = []
try:
    _wl = ROOT / "wander-log.jsonl"
    if _wl.exists():
        _wander_runs = [json.loads(l) for l in _wl.read_text().splitlines() if l.strip()]
except Exception:
    pass
_wtoday = [r for r in _wander_runs if r.get("date") == now.date().isoformat()]
_w7 = [r for r in _wander_runs if r.get("date", "") >= (now.date() - datetime.timedelta(days=7)).isoformat()]
_hyp_total = len([p for p in (VAULT / "prediction/hypotheses").glob("*.md") if p.name != "index.md"]) if (VAULT / "prediction/hypotheses").exists() else 0
_wnext = _sysd_time(_unit_props("agent-wander.timer").get("NextElapseUSecRealtime"))
_schedules = []
for _uid, _label in (("agent-heartbeat", "Heartbeat tick"), ("agent-wander", "Background wandering"),
                     ("agent-consolidate", "Nightly consolidation + brief"), ("agent-identity", "Identity review"),
                     ("agent-export", "Dashboard export")):
    _tp = _unit_props(_uid + ".timer")
    _sp = _unit_props(_uid + ".service")
    _cad = None
    try:
        _tt = Path("/etc/systemd/system/" + _uid + ".timer").read_text()
        _cm = re.search(r"OnCalendar=(.+)", _tt)
        _cad = _cm.group(1).strip() if _cm else None
    except Exception:
        pass
    _last = _sysd_time(_sp.get("ExecMainStartTimestamp")) or _sysd_time(_tp.get("LastTriggerUSec"))
    _schedules.append({"id": _uid, "label": _label, "cadence": _cad,
                       "next_run": _sysd_time(_tp.get("NextElapseUSecRealtime")),
                       "last_run": _last,
                       "last_result": ("ok" if _sp.get("ExecMainStatus") == "0" else "fail") if _last else None})
_consol = _unit_props("agent-consolidate.service")
s["rhythm"] = {
    "ticks": {"period_s": 1800,
              "last_at": _ticks[-1]["at"] if _ticks else None,
              "last_material_at": _mat[-1]["at"] if _mat else None,
              "today": {"total": len(_today_ticks),
                        "material": sum(1 for t in _today_ticks if t["material"]),
                        "silent": sum(1 for t in _today_ticks if not t["material"])},
              "recent": _ticks[-48:]},
    "wandering": {"cap_per_day": 4, "today": len(_wtoday),
                  "candidates_today": len(_wtoday), "kept_today": 0,
                  "quarantined_today": sum(1 for r in _wtoday if r.get("kept")),
                  "discarded_today": sum(1 for r in _wtoday if not r.get("kept")),
                  "discard_rate_7d": (sum(1 for r in _w7 if not r.get("kept")) / len(_w7)) if _w7 else None,
                  "quarantine_total": _hyp_total, "next_eligible_at": _wnext,
                  "cycles": [{"at": r["at"], "candidates": 1,
                              "discarded": 0 if r.get("kept") else 1,
                              "quarantined": 1 if r.get("kept") else 0}
                             for r in _wander_runs if r.get("at")][-12:]},
    "sleep": {"last": {"started_at": _sysd_time(_consol.get("ExecMainStartTimestamp")),
                       "ended_at": _sysd_time(_consol.get("ExecMainExitTimestamp")),
                       "produced": 1 if _briefs and _briefs[-1].get("date") == now.date().isoformat() else 0}},
    "schedules": _schedules,
}
# --- connectors (2026-12-11): configured from env, uses from the tool-usage log ---
# Mirrors vault_tools.py. Public connectors need no credentials: always configured.
# Personal connectors are configured only if every env var their tool checks is non-empty
# (same test as vault_tools: HA needs both HA_URL and HA_TOKEN). This reads the EXPORTER's
# environment; only the boolean is exported, never a value.
# uses / last_used: vault_tools.run appends {"tool", "at": epoch seconds} to the log on every
# call attempt, before the tool runs, so errors and "not configured" replies count too.
# No log file (or an unreadable one) means unknown: uses is null, not 0.
_CONNECTORS = (("web_search", "Web search", "public", ()),
               ("github_search", "GitHub search", "public", ()),
               ("weather", "Weather", "public", ()),
               ("news", "News", "public", ()),
               ("home_assistant", "Home Assistant", "personal", ("HA_URL", "HA_TOKEN")),
               ("calendar", "Calendar", "personal", ("CALENDAR_ICS_URL",)))
_usage_log = Path.home() / "agent-dashboard" / "tool-usage.jsonl"   # the path vault_tools.run writes
_uses, _last, _first, _skipped = {}, {}, None, 0
try:
    _raw = _usage_log.read_text(encoding="utf-8", errors="replace")
except OSError:
    _raw = None
for _line in (_raw or "").splitlines():
    if not _line.strip():
        continue
    try:
        _e = json.loads(_line)
        _tool, _at = _e["tool"], _e["at"]
        if not isinstance(_tool, str) or isinstance(_at, bool) or not isinstance(_at, (int, float)) \
                or not math.isfinite(_at):
            raise ValueError("bad entry")
        _at = float(_at)
        datetime.datetime.fromtimestamp(_at)   # out-of-range epochs are skipped, not exported
    except Exception:
        _skipped += 1   # malformed, or a line still being written
        continue
    _uses[_tool] = _uses.get(_tool, 0) + 1
    if _at > _last.get(_tool, -math.inf):
        _last[_tool] = _at
    if _first is None or _at < _first:
        _first = _at
s["connectors"] = [{"id": _cid, "label": _label, "kind": _kind,
                    "configured": all(os.environ.get(_v, "") for _v in _needs),   # all(()) is True: public
                    "uses": _uses.get(_cid, 0) if _raw is not None else None,
                    "last_used": _iso(_last[_cid]) if _cid in _last else None}
                   for _cid, _label, _kind, _needs in _CONNECTORS]
s["connector_log"] = {"path": "~/agent-dashboard/tool-usage.jsonl", "found": _raw is not None,
                      "first_at": _iso(_first) if _first is not None else None,
                      "skipped_lines": _skipped}
if isinstance(s.get("sources"), dict):
    s["sources"]["connectors"] = ("configured: kind=public always; personal from env HA_URL+HA_TOKEN / "
                                  "CALENDAR_ICS_URL as seen by the exporter (values never exported). "
                                  "uses, last_used: ~/agent-dashboard/tool-usage.jsonl from vault_tools.run "
                                  "(call attempts, whatever the outcome)")
tmp = ROOT / "state.tmp"
tmp.write_text(json.dumps(s))
tmp.replace(ROOT / "state.json")
print("exported", name, stats)
