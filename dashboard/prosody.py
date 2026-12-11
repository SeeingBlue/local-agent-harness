"""Prosody shape extraction + per-speaker baseline deviation.
Annotation only: never a verdict about intent or honesty."""
import json, math, re, time
from datetime import datetime
from pathlib import Path
import numpy as np
BASE = Path(__file__).parent
STATE = BASE / "voice_baseline.json"
SR = 16000

def _f0(frame):
    frame = frame - frame.mean()
    if np.sqrt(np.mean(frame ** 2)) < 0.01:
        return 0.0
    corr = np.correlate(frame, frame, mode="full")[len(frame) - 1:]
    lo, hi = SR // 400, SR // 60
    if hi >= len(corr):
        return 0.0
    lag = lo + int(np.argmax(corr[lo:hi]))
    if corr[lag] < 0.3 * corr[0]:
        return 0.0
    return SR / lag

def features(pcm, words):
    x = np.frombuffer(bytes(pcm), "<i2").astype(np.float32) / 32768
    if len(x) < SR // 4:
        return None
    hop, win = 160, 640
    f0s, energies = [], []
    for i in range(0, len(x) - win, hop):
        frame = x[i:i + win]
        energies.append(float(np.sqrt(np.mean(frame ** 2))))
        f = _f0(frame)
        if f:
            f0s.append(f)
    if len(f0s) < 8:
        return None
    f0s = np.array(f0s); energies = np.array(energies)
    voiced = energies > max(0.01, energies.max() * 0.15)
    pauses = 0; run = 0
    for v in voiced:
        run = 0 if v else run + 1
        if run == 25:
            pauses += 1
    dur = len(x) / SR
    tail = f0s[-max(3, len(f0s) // 6):]
    head = f0s[:max(3, len(f0s) // 3)]
    return {
        "f0_mean": float(np.median(f0s)),
        "f0_range": float(np.percentile(f0s, 90) - np.percentile(f0s, 10)),
        "final_slope": float(np.median(tail) - np.median(head)),
        "energy": float(np.median(energies[voiced])) if voiced.any() else 0.0,
        "rate": float(words / dur) if dur else 0.0,
        "pauses": float(pauses),
        "duration": float(dur),
    }

def _load():
    if STATE.exists():
        return json.loads(STATE.read_text())
    return {"count": 0, "mean": {}, "var": {}}

def observe(feat):
    """Update baseline (Welford, slow) and return deviation notes."""
    st = _load()
    notes = []
    labels = {
        "f0_mean": ("pitch higher than his baseline", "pitch lower than his baseline"),
        "f0_range": ("more pitch movement than usual", "flatter than usual"),
        "energy": ("louder/more forceful than usual", "quieter than usual"),
        "rate": ("speaking faster than usual", "speaking slower than usual"),
        "pauses": ("more pauses than usual", "fewer pauses than usual"),
    }
    if st["count"] >= 8:
        for key, (hi_label, lo_label) in labels.items():
            mean = st["mean"].get(key, 0.0)
            sd = math.sqrt(st["var"].get(key, 0.0)) or 1e-6
            z = (feat[key] - mean) / sd
            if z > 1.2:
                notes.append(hi_label)
            elif z < -1.2:
                notes.append(lo_label)
    # final contour is absolute-ish: question rise vs statement fall
    if feat["final_slope"] > 18:
        notes.append("voice rises at the end, question-like contour")
    elif feat["final_slope"] < -18:
        notes.append("voice falls at the end, statement-like contour")
    n = st["count"] + 1
    for key, val in feat.items():
        mean = st["mean"].get(key, val)
        delta = val - mean
        mean += delta / min(n, 40)  # slow adaptation after warmup
        st["mean"][key] = mean
        var = st["var"].get(key, 0.0)
        st["var"][key] = var + (delta * (val - mean) - var) / min(n, 40)
    st["count"] = n
    STATE.write_text(json.dumps(st))
    return notes, n

def annotation(pcm, text):
    feat = features(pcm, max(1, len(text.split())))
    if not feat:
        return ""
    correction(text)
    notes, n = observe(feat, text)
    if n < 8:
        return (f"[voice shape: baseline still forming, {n} samples; "
                + ("; ".join(notes) if notes else "no strong contour") + "]")
    if not notes:
        return "[voice shape: within his usual baseline]"
    return "[voice shape vs his baseline: " + "; ".join(notes) + "]"

CAL = BASE / "voice_calibration.json"

def calibrate(label, pcm, text):
    feat = features(pcm, max(1, len(text.split())))
    if not feat:
        return {"ok": False}
    data = json.loads(CAL.read_text()) if CAL.exists() else {"samples": []}
    data["samples"].append({"label": label, "text": text, "features": feat})
    CAL.write_text(json.dumps(data))
    observe(feat)
    counts = {}
    for s in data["samples"]:
        counts[s["label"]] = counts.get(s["label"], 0) + 1
    return {"ok": True, "counts": counts, "total": len(data["samples"])}

# v2 context baselines + correction loop
def _bucket(hour=None):
    h = datetime.now().hour if hour is None else hour
    return "morning" if 5 <= h < 11 else "day" if 11 <= h < 17 else "evening" if 17 <= h < 23 else "late"

def _load2():
    if STATE.exists():
        st = json.loads(STATE.read_text())
        if "global" not in st:
            st = {"global": st, "buckets": {}, "last": None, "corrections": []}
        return st
    return {"global": {"count": 0, "mean": {}, "var": {}}, "buckets": {}, "last": None, "corrections": []}

def _update(prof, feat):
    n = prof["count"] + 1
    for key, val in feat.items():
        mean = prof["mean"].get(key, val)
        delta = val - mean
        mean += delta / min(n, 40)
        prof["mean"][key] = mean
        var = prof["var"].get(key, 0.0)
        prof["var"][key] = var + (delta * (val - mean) - var) / min(n, 40)
    prof["count"] = n

def observe(feat, text=""):
    st = _load2()
    bucket = _bucket()
    prof = st["buckets"].get(bucket, {"count": 0, "mean": {}, "var": {}})
    ref = prof if prof["count"] >= 8 else st["global"]
    notes = []
    labels = {
        "f0_mean": ("pitch higher than his baseline", "pitch lower than his baseline"),
        "f0_range": ("more pitch movement than usual", "flatter than usual"),
        "energy": ("louder/more forceful than usual", "quieter than usual"),
        "rate": ("speaking faster than usual", "speaking slower than usual"),
        "pauses": ("more pauses than usual", "fewer pauses than usual"),
    }
    if ref["count"] >= 8:
        for key, (hi, lo) in labels.items():
            mean = ref["mean"].get(key, 0.0)
            sd = math.sqrt(ref["var"].get(key, 0.0)) or 1e-6
            z = (feat[key] - mean) / sd
            if z > 1.2: notes.append(hi)
            elif z < -1.2: notes.append(lo)
    if feat["final_slope"] > 18:
        notes.append("voice rises at the end, question-like contour")
    elif feat["final_slope"] < -18:
        notes.append("voice falls at the end, statement-like contour")
    _update(st["global"], feat)
    _update(prof, feat)
    st["buckets"][bucket] = prof
    st["last"] = {"features": feat, "text": text, "bucket": bucket, "ts": time.time()}
    STATE.write_text(json.dumps(st))
    return notes, st["global"]["count"]

CORRECTIONS = [
    ("that was sarcasm|sarcastic", "sarcasm"),
    ("i was asking|that was a question", "question"),
    ("i was telling|that was a statement|not asking", "statement"),
    ("just tired|that was tired", "tired"),
    ("i was joking|just joking|kidding", "sarcasm"),
]

def correction(text):
    low = text.lower()
    for pat, label in CORRECTIONS:
        if re.search(pat, low):
            st = _load2()
            last = st.get("last")
            if last and time.time() - last["ts"] < 600:
                _file_correction(st, last, label)
                return label
    return None

def _file_correction(st, last, label):
    cal = json.loads(CAL.read_text()) if CAL.exists() else {"samples": []}
    cal["samples"].append({"label": label, "text": last["text"], "features": last["features"], "source": "correction"})
    CAL.write_text(json.dumps(cal))
    st["corrections"].append({"label": label, "ts": time.time()})
    STATE.write_text(json.dumps(st))
