#!/usr/bin/env python3
"""Vault machinery: deterministic bookkeeping. Model proposes content;
this code owns parsing, activation, retrieval, decay, validation."""
import argparse, json, math, os, re, sys
from datetime import datetime, timezone
from pathlib import Path
VAULT = Path(os.environ.get("HMV_VAULT", Path.home() / "human-memory-vault"))
STORES = ["record","episodic","semantic","procedural","working","prediction","self"]

def parse_fm(text):
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end < 0:
        return {}, text
    fm = {}
    for line in text[3:end].splitlines():
        m = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", line)
        if m:
            fm[m.group(1)] = m.group(2).strip()
    return fm, text[end+4:].lstrip("\n")

def concepts():
    out = []
    for store in STORES:
        base = VAULT / store
        if not base.exists():
            continue
        for p in sorted(base.rglob("*.md")):
            if p.name in ("index.md", "log.md"):
                continue
            fm, body = parse_fm(p.read_text(encoding="utf-8"))
            out.append({"path": str(p.relative_to(VAULT)), "fm": fm, "body": body})
    return out

def fnum(fm, key, default=0.0):
    try:
        return float(fm.get(key, "") or default)
    except ValueError:
        return default

def age_days(fm):
    m = re.search(r"at:\s*([0-9T:+-]+)", fm.get("generated", ""))
    if not m:
        return 30.0
    try:
        t = datetime.fromisoformat(m.group(1))
        return max(0.0, (datetime.now(timezone.utc) - t).total_seconds() / 86400)
    except ValueError:
        return 30.0

def activation(c, focus_terms=()):
    fm = c["fm"]
    base = -0.5 * math.log1p(age_days(fm))
    base += 0.3 * math.log1p(fnum(fm, "x-hmv-access-count"))
    sal = fnum(fm, "x-hmv-salience", 0.3)
    m = re.search(r"arousal:\s*([0-9.]+)", fm.get("x-hmv-affect", ""))
    arousal = float(m.group(1)) if m else 0.0
    text = (fm.get("title","") + " " + fm.get("tags","") + " " + c["body"]).lower()
    spread = sum(0.25 for t in focus_terms if t.lower() in text)
    access = fnum(fm, "x-hmv-accessibility", 0.5)
    return round(base + 1.2*sal + 0.6*arousal + spread + 0.8*access, 3)

def recall(cue, limit=7):
    terms = [t for t in re.split(r"\W+", cue.lower()) if len(t) > 2]
    scored = []
    for c in concepts():
        if c["fm"].get("status") in ("superseded", "archived", "quarantined"):
            continue
        if "quarantine" in c["path"] or "hypotheses" in c["path"]:
            continue
        text = (c["fm"].get("title","") + " " + c["fm"].get("tags","") + " " + c["body"]).lower()
        match = sum(text.count(t) for t in terms)
        if match:
            scored.append((activation(c, terms) + 0.5*math.log1p(match), c))
    scored.sort(key=lambda s: -s[0])
    return [{"score": round(s,3), "path": c["path"], "type": c["fm"].get("type"),
             "epistemic": c["fm"].get("x-hmv-epistemic") or {"record":"observed","episode":"observed","entity":"derived","preference":"self","journal":"self","intention":"self","hypothesis":"hypothesis"}.get(c["fm"].get("type"),"derived"), "title": c["fm"].get("title","")} for s, c in scored[:limit]]

def focus(limit=7):
    cs = [c for c in concepts() if c["fm"].get("status") in ("open","active","")]
    ranked = sorted(cs, key=lambda c: -activation(c))[:limit]
    return [{"activation": activation(c), "path": c["path"],
             "type": c["fm"].get("type"), "title": c["fm"].get("title","")} for c in ranked]

def decay(half_life_days=21.0, dry_run=True):
    changes = []
    for c in concepts():
        if c["path"].startswith("record/"):
            continue
        cur = fnum(c["fm"], "x-hmv-accessibility", 0.5)
        strength = fnum(c["fm"], "x-hmv-encoding-strength", 0.5)
        hl = half_life_days * (0.5 + strength)
        new = round(cur * 0.5 ** (age_days(c["fm"]) / hl), 3) if cur else cur
        if abs(new - cur) >= 0.01:
            changes.append({"path": c["path"], "accessibility": [cur, new]})
            if not dry_run:
                p = VAULT / c["path"]
                text = p.read_text(encoding="utf-8")
                if "x-hmv-accessibility:" in text:
                    text = re.sub(r"x-hmv-accessibility:.*",
                                  "x-hmv-accessibility: %s" % new, text, count=1)
                else:
                    text = text.replace("\n---\n",
                        "\nx-hmv-accessibility: %s\n---\n" % new, 1)
                p.write_text(text, encoding="utf-8")
    return changes

def validate():
    problems = []
    for c in concepts():
        if not c["fm"].get("type"):
            problems.append(c["path"] + ": missing type")
        for link in re.findall(r"\]\((/[^)]+\.md)\)", c["body"]):
            if not (VAULT / link.lstrip("/")).exists():
                problems.append(c["path"] + ": broken link " + link)
        sup = c["fm"].get("superseded_by", "")
        if sup and not (VAULT / sup.lstrip("/")).exists():
            problems.append(c["path"] + ": superseded_by missing: " + sup)
    return problems

def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("recall"); r.add_argument("cue")
    r.add_argument("--limit", type=int, default=7)
    sub.add_parser("focus")
    d = sub.add_parser("decay"); d.add_argument("--apply", action="store_true")
    sub.add_parser("validate")
    sub.add_parser("stats")
    a = ap.parse_args()
    if a.cmd == "recall":
        print(json.dumps(recall(a.cue, a.limit), indent=1))
    elif a.cmd == "focus":
        print(json.dumps(focus(), indent=1))
    elif a.cmd == "decay":
        print(json.dumps(decay(dry_run=not a.apply), indent=1))
    elif a.cmd == "validate":
        p = validate()
        print("OK" if not p else "\n".join(p))
        sys.exit(1 if p else 0)
    elif a.cmd == "stats":
        by = {}
        for c in concepts():
            k = c["fm"].get("type", "?")
            by[k] = by.get(k, 0) + 1
        print(json.dumps({"concepts": sum(by.values()), "by_type": by}, indent=1))

if __name__ == "__main__":
    main()
