#!/usr/bin/env python3
import http.server, json, subprocess, time, urllib.request, uuid
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent))
import vault_tools
ROOT = Path(__file__).parent
CHATS = ROOT / "chats"; CHATS.mkdir(exist_ok=True)
VAULT = Path.home() / "human-memory-vault"

def _ago(seconds):
    seconds = int(seconds)
    if seconds < 90: return "moments ago"
    if seconds < 3600: return f"{seconds // 60} minutes ago"
    if seconds < 86400: return f"{seconds / 3600:.1f} hours ago"
    return f"{seconds / 86400:.1f} days ago"

def system_prompt(chat=None):
    guide = (VAULT / "AGENT.md").read_text(encoding="utf-8")
    name_file = ROOT / "agent-name.txt"
    name = name_file.read_text().strip() if name_file.exists() else "the agent"
    temp = ""
    tp = VAULT / "self/temperament.md"
    if tp.exists():
        temp = tp.read_text().split("---", 2)[-1].strip()
    lines = []
    try:
        out = subprocess.run(["python3", str(VAULT / "tools/vault.py"), "focus"],
                             capture_output=True, text=True, timeout=10).stdout
        for item in json.loads(out):
            title = str(item.get("title", "")).strip().strip('"')
            if title and item.get("type") != "record":
                lines.append("- " + title)
    except Exception:
        pass
    focus = "\n".join(lines[:7]) if lines else "(nothing yet)"
    import datetime
    now = datetime.datetime.now().astimezone()
    born = datetime.datetime(2026, 12, 10, 11, 57, tzinfo=now.tzinfo)
    age_h = (now - born).total_seconds() / 3600
    clock = ("\n\nTime: it is " + now.strftime("%A %Y-%m-%d %H:%M %Z")
             + f". You came into being {age_h:.1f} hours ago "
             "(2026-12-10 11:57). Time passes between messages and "
             "between conversations; your heartbeat reflects every "
             "30 minutes whether or not the operator is here. This clock is "
             "background awareness: do not mention time, dates, or "
             "gaps unless they are relevant to what the operator said or he "
             "asks. Never open with the time.")
    if chat and len(chat.get("messages", [])) > 1:
        prev = chat["messages"][-2].get("ts")
        if prev:
            clock += (" the operator's previous message in this conversation "
                      "was " + _ago(now.timestamp() - prev) + ".")
    return (guide + clock + "\n\nYour name is " + name + ".\n" + temp
            + "\n\nThings currently in your awareness (background "
            "memory, not conversation; never quote these back verbatim "
            "or treat them as messages from the operator):\n" + focus
            + "\n\nYou are talking with the operator. Reply naturally and "
            "directly to what he just said. You have tools for your "
            "own vault: recall, read_memory, write_journal, "
            "write_preference, write_intention. Use them when memory "
            "or self-authorship calls for it, not on every message.")

def load(cid):
    p = CHATS / (cid + ".json")
    return json.loads(p.read_text()) if p.exists() else None

def save(chat):
    chat["updated"] = time.time()
    tmp = CHATS / (chat["id"] + ".tmp")
    tmp.write_text(json.dumps(chat))
    tmp.replace(CHATS / (chat["id"] + ".json"))

def listing():
    out = []
    for p in CHATS.glob("*.json"):
        try:
            c = json.loads(p.read_text())
        except Exception:
            continue
        out.append({"id": c["id"], "title": c.get("title", "Untitled"),
                    "updated": c.get("updated", 0),
                    "count": len(c.get("messages", []))})
    return sorted(out, key=lambda c: -c["updated"])

def encode(chat):
    """Write verbatim record + gist episode for a chat thread."""
    import datetime, threading
    def work():
        now = datetime.datetime.now().astimezone()
        stamp = now.isoformat(timespec="seconds")
        rec_dir = VAULT / "record/chats"; rec_dir.mkdir(parents=True, exist_ok=True)
        transcript = "\n\n".join(
            ("the operator: " if m["role"] == "user" else "Agent: ") + m["content"]
            for m in chat["messages"])
        (rec_dir / (chat["id"] + ".md")).write_text(
            "---\ntype: record\ntitle: Chat " + chat["id"] + "\n"
            f"generated: {{by: system, at: {stamp}}}\nstatus: active\n---\n\n"
            + transcript + "\n")
        prompt = ("Summarise this conversation as a memory episode. Reply "
                  "with ONLY JSON: {\"gist\": \"2-3 sentences\", "
                  "\"salience\": 0.0, \"valence\": 0.0, \"arousal\": 0.0}. "
                  "Salience and arousal 0-1, valence -1 to 1.\n\n" + transcript)
        body = {"messages": [{"role": "user", "content": prompt}],
                "max_tokens": 300, "temperature": 0.3}
        req = urllib.request.Request(
            "http://127.0.0.1:8080/v1/chat/completions",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"})
        try:
            d = json.load(urllib.request.urlopen(req, timeout=120))
            raw = d["choices"][0]["message"]["content"]
            ep = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
        except Exception:
            ep = {"gist": chat["title"], "salience": 0.5,
                  "valence": 0.0, "arousal": 0.3}
        title = chat["title"].replace('"', "").strip()[:60]
        (VAULT / "episodic" / (now.date().isoformat() + "-" + chat["id"] + ".md")).write_text(
            "---\ntype: episode\n" f'title: "{title}"\n'
            f"description: Chat with the operator, {len(chat['messages'])} messages\n"
            "tags: [chat]\n"
            f"sources: [/record/chats/{chat['id']}.md]\n"
            f"generated: {{by: agent, at: {stamp}}}\nstatus: active\n"
            f"x-hmv-salience: {ep['salience']}\n"
            f"x-hmv-affect: {{valence: {ep['valence']}, arousal: {ep['arousal']}}}\n"
            "x-hmv-encoding-strength: 0.8\nx-hmv-prediction-error: 0.2\n"
            "x-hmv-accessibility: 1.0\n---\n\n## Gist\n" + ep["gist"] + "\n")
    threading.Thread(target=work, daemon=True).start()

class H(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(ROOT), **kw)
    def send_json(self, obj, code=200):
        payload = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers(); self.wfile.write(payload)
    def do_GET(self):
        if self.path == "/api/chats":
            return self.send_json(listing())
        if self.path.startswith("/api/chats/"):
            c = load(self.path.split("/")[-1])
            return self.send_json(c or {"error": "not found"}, 200 if c else 404)
        return super().do_GET()
    def do_DELETE(self):
        if self.path.startswith("/api/chats/"):
            p = CHATS / (self.path.split("/")[-1] + ".json")
            if p.exists(): p.unlink()
            return self.send_json({"ok": True})
        self.send_response(404); self.end_headers()
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if self.path == "/api/chats":
            c = {"id": uuid.uuid4().hex[:12], "title": "New chat",
                 "messages": [], "updated": time.time()}
            save(c); return self.send_json(c)
        if self.path != "/api/chat":
            return self.send_json({"error": "not found"}, 404)
        chat = load(body.get("chat_id", "")) if body.get("chat_id") else None
        if chat is None:
            chat = {"id": uuid.uuid4().hex[:12], "title": "New chat",
                    "messages": [], "updated": time.time()}
        text = (body.get("message") or "").strip()
        if not text:
            return self.send_json({"error": "empty message"}, 400)
        chat["messages"].append({"role": "user", "content": text, "ts": time.time()})
        if chat["title"] == "New chat":
            chat["title"] = text[:48]
        msgs = [{"role": "system", "content": system_prompt(chat)}]
        import datetime as _dt
        for m in chat["messages"][-20:]:
            content = m["content"]
            if m.get("ts"):
                stamp = _dt.datetime.fromtimestamp(m["ts"]).astimezone().strftime("[%Y-%m-%d %H:%M]")
                content = stamp + " " + content
            msgs.append({"role": m["role"], "content": content})
        reply, tok_s = "", 0
        try:
            for _ in range(12):
                req = urllib.request.Request(
                    "http://127.0.0.1:8080/v1/chat/completions",
                    data=json.dumps({"messages": msgs, "max_tokens": 800,
                                     "tools": vault_tools.TOOLS}).encode(),
                    headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=180) as r:
                    d = json.load(r)
                msg = d["choices"][0]["message"]
                tok_s = round(d.get("timings", {}).get("predicted_per_second", 0), 1)
                calls = msg.get("tool_calls") or []
                if not calls:
                    reply = msg.get("content") or ""
                    break
                msgs.append(msg)
                for call in calls:
                    fn = call["function"]
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                    except Exception:
                        args = {}
                    result = vault_tools.run(fn["name"], args)
                    msgs.append({"role": "tool",
                                 "tool_call_id": call.get("id", ""),
                                 "content": result})
            if not reply:
                msgs.append({"role": "user", "content": "Answer now from what you have gathered. Cite sources. Do not call tools."})
                req = urllib.request.Request("http://127.0.0.1:8080/v1/chat/completions", data=json.dumps({"messages": msgs, "max_tokens": 1200}).encode(), headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=180) as r:
                    reply = json.load(r)["choices"][0]["message"].get("content") or "(no answer)"
        except Exception as e:
            save(chat)
            return self.send_json({"error": str(e), "chat_id": chat["id"]}, 502)
        chat["messages"].append({"role": "assistant", "content": reply, "ts": time.time()})
        save(chat); encode(chat)
        return self.send_json({"reply": reply, "tok_s": tok_s,
                               "chat_id": chat["id"], "title": chat["title"]})
    def log_message(self, *a):
        pass

if __name__ == "__main__":
    import os
    port = int(os.getenv("DASH_PORT", "8765"))
    httpd = http.server.ThreadingHTTPServer(("0.0.0.0", port), H)
    if os.getenv("DASH_TLS_CERT"):
        import ssl
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(os.environ["DASH_TLS_CERT"], os.environ["DASH_TLS_KEY"])
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    httpd.serve_forever()
