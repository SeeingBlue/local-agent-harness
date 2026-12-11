"""the agent V2 always-on and push-to-talk gateway. Install beside server.py and vault_tools.py."""
import asyncio
import contextlib
import copy
import fcntl
import inspect
import ipaddress
import json
import logging
import os
import re
import resource
import signal
import ssl
import struct
import subprocess
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

import aiohttp
import numpy as np
import onnx_asr
import onnxruntime as ort
from kokoro_onnx import Kokoro
import prosody
from always_on import Config, Detectors, Listener
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

BASE = Path(__file__).resolve().parent
HEADER = struct.Struct("<16sIII")  # UUID bytes, epoch, clause (0 on input), frame sequence
CPU = ["CPUExecutionProvider"]
INPUT_LIMIT = 30 * 16000 * 2
CREDIT = 4800  # samples, 200 ms at 24 kHz
HINT = "This is a voice turn. Use short, natural sentences unless more detail was requested."
METRICS = sys.stdout
LLAMA = "http://127.0.0.1:8080/v1/chat/completions"


class Fault(Exception):
    """Only constant public error codes belong here."""


def metric(event, turn=None, **values):
    entry = {"event": event, **values}
    if turn:
        entry.update(turn_id=turn.id, epoch=turn.epoch,
                     elapsed_ms=round(1000 * (time.monotonic() - turn.start), 1))
    print(json.dumps(entry, separators=(",", ":")), file=METRICS, flush=True)


def tls_context(ip, directory=BASE):
    ip = ipaddress.ip_address(ip)
    cert, key = directory / "cert.pem", directory / "key.pem"
    # Serialize bootstraps and never replace an existing identity automatically.
    with (directory / ".voice-cert.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not (cert.exists() or key.exists()):
            with tempfile.TemporaryDirectory(dir=directory) as tmp:
                k, c = Path(tmp, "key.pem"), Path(tmp, "cert.pem")
                subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:3072", "-sha256",
                                "-nodes", "-days", "365", "-subj", "/CN=the agent Voice",
                                "-addext", f"subjectAltName=IP:{ip}",
                                "-addext", "extendedKeyUsage=serverAuth",
                                "-keyout", k, "-out", c], check=True, capture_output=True)
                k.chmod(0o600)
                k.replace(key)
                c.replace(cert)
        sans = subprocess.check_output(["openssl", "x509", "-in", cert, "-noout",
                                        "-ext", "subjectAltName"], text=True)
        if ip not in {ipaddress.ip_address(s) for s in re.findall(r"IP Address:([\da-fA-F.:]+)", sans)}:
            raise RuntimeError("certificate IP mismatch")
        subprocess.run(["openssl", "x509", "-in", cert, "-checkend", "0", "-noout"],
                       check=True, capture_output=True)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(cert, key)
        return ctx


def options(threads):
    opt = ort.SessionOptions()
    opt.intra_op_num_threads = threads
    opt.inter_op_num_threads = 1
    opt.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    opt.log_severity_level = 4
    return opt


class Speech:
    def __init__(self, directory):
        self.asr = onnx_asr.load_model(
            "nemo-parakeet-tdt-0.6b-v3", directory / "parakeet", quantization="int8",
            sess_options=options(4), providers=CPU)
        k = directory / "kokoro"
        sess = ort.InferenceSession(str(k / "kokoro-v1.0.onnx"), options(2), providers=CPU)
        self.tts = Kokoro.from_session(sess, str(k / "voices-v1.0.bin"))
        a = self.tts.get_voice_style(os.getenv("MIRA_VOICE_A", "af_heart"))
        b = self.tts.get_voice_style(os.getenv("MIRA_VOICE_B", "af_bella"))
        self.style = (a + b) * np.float32(0.5)
        self.asr.recognize(np.zeros(16000, np.float32), sample_rate=16000)
        self.synthesize("Ready.")

    def recognize(self, pcm):
        samples = np.frombuffer(pcm, "<i2").astype(np.float32) / 32768
        if len(samples) < 1600 or np.max(np.abs(samples)) < 0.001:
            return ""
        text = self.asr.recognize(samples, sample_rate=16000).strip()
        return text if any(c.isalnum() for c in text) else ""

    def synthesize(self, words):
        samples, rate = self.tts.create(words, self.style, lang="en-us")
        if rate != 24000 or not len(samples) or not np.isfinite(samples).all():
            raise Fault("invalid_tts_audio")
        return np.rint(np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()


# Filter private model markup before either UI or speech sees it. Withhold split
# delimiters across SSE events. A missing close suppresses the rest of the stream.
PRIVATE = re.compile(r"</?(think|thinking|analysis|reasoning|tool_calls?|tool_results?|tool_responses?|tool_outputs?|"
                     r"function_call|function|tool|script|style)(?=[\s=>/])", re.I)


class PublicText:
    def __init__(self):
        self.pending = ""
        self.hidden = []

    def feed(self, delta, final=False):
        self.pending += delta
        out = []
        while self.pending:
            p = self.pending.find("<")
            if p != 0:
                n = p if p > 0 else len(self.pending)
                if not self.hidden:
                    out.append(self.pending[:n])
                self.pending = self.pending[n:]
                continue
            end = self.pending.find(">")
            nested = self.pending.find("<", 1)
            comparison = len(self.pending) > 1 and self.pending[1] not in "/|!?" and not self.pending[1].isalpha()
            if comparison or (nested >= 0 and (end < 0 or nested < end)):
                if not self.hidden:
                    out.append("<")
                self.pending = self.pending[1:]
                continue
            if end < 0:
                if final:
                    self.pending = ""
                break
            tag, self.pending = self.pending[:end + 1], self.pending[end + 1:]
            m = PRIVATE.match(tag)
            if m:
                name = m[1].lower()
                if tag.startswith("</"):
                    if self.hidden and self.hidden[-1] == name:
                        self.hidden.pop()
                elif not tag.endswith("/>"):
                    self.hidden.append(name)
            elif tag.startswith("<|"):
                # Template control tokens in a supposedly public field are ambiguous.
                self.hidden.append("template")
            elif not self.hidden:
                out.append(tag)
        return "".join(out)


# Speech lexer consumes complete constructs before clause splitting. It can
# safely wait across arbitrary token boundaries, including inside Markdown.
ATOM = re.compile(r"[^\s`~{\[<|]+")
ABBREV = re.compile(r"(?:mr|mrs|ms|dr|prof|sr|jr|st|vs|etc|e\.g|i\.e|(?:[a-z]\.)+[a-z]|[A-Z])\.$", re.I)


def balanced(s, opening, closing):
    depth, quote, escape = 0, False, False
    for i, c in enumerate(s):
        if quote:
            if escape:
                escape = False
            elif c == "\\":
                escape = True
            elif c == '"':
                quote = False
        elif c == '"':
            quote = True
        elif c == opening:
            depth += 1
        elif c == closing:
            depth -= 1
            if not depth:
                return i + 1
    return 0


class Clauses:
    def __init__(self):
        self.buffer = ""
        self.words = []
        self.first = True

    def feed(self, delta, final=False):
        self.buffer += delta
        clauses = []
        while self.buffer:
            s = self.buffer
            c = s[0]
            word = ""
            if c.isspace():
                self.buffer = s.lstrip()
                continue
            if c in "`~":
                size = len(s) - len(s.lstrip(c))
                if size == len(s) and not final:
                    break
                if c == "~" and size < 3:
                    self.buffer = s[size:]
                    continue
                mark = c * size
                end = s.find(mark, size)
                n = end + size if end >= 0 else 0
            elif c in "{[":
                n = balanced(s, c, "}" if c == "{" else "]")
                if c == "[" and n:
                    if n == len(s) and not final:
                        break
                    if s[n:n+1] == "(":
                        end = balanced(s[n:], "(", ")")
                        if end:
                            label = s[1:n-1]
                            if re.fullmatch(r"[\w '\-]{1,100}", label):
                                word = label
                            n += end
                        else:
                            n = 0
            elif c == "<":
                if len(s) > 1 and (s[1].isspace() or s[1].isdigit()):
                    n, word = 1, "less than"
                else:
                    n = s.find(">") + 1
            elif c == "|":
                n = s.find("\n") + 1
            else:
                m = ATOM.match(s)
                n = m.end()
                if n == len(s) and not final:
                    break
                word = m[0].strip("*_#")
                if re.search(r"(?:\w+://|www\.|[/\\]|@\w|\w+\.(?:com|org|net|io)\b)", word, re.I):
                    word = ""
                word = re.sub(r"[^\w\s.,!?;:'’$%°+\-—]", "", word)
            if not n:
                if final:
                    self.buffer = ""
                break
            self.buffer = s[n:]
            if not word or not any(ch.isalnum() for ch in word):
                continue
            self.words.append(word)
            boundary = word.endswith(("!", "?", ".")) and not ABBREV.fullmatch(word)
            soft = self.first and word.endswith((",", ":", ";", "—"))
            if ((boundary or soft) and len(self.words) >= (4 if self.first else 6)
                    or len(self.words) >= (14 if self.first else 28)):
                clauses.append(" ".join(self.words))
                self.first = False
                self.words = []
        if final and self.words:
            clauses.append(" ".join(self.words))
            self.words = []
        return clauses


def stamp(ts):
    if isinstance(ts, (float, int)):
        return datetime.fromtimestamp(ts / (1000 if ts > 1e11 else 1)).astimezone()
    if isinstance(ts, str):
        try:
            return datetime.fromisoformat(ts).astimezone()
        except ValueError:
            pass
    return None


def new_message(chat, role, content, **fields):
    now = datetime.now().astimezone()
    old = next((m["ts"] for m in reversed(chat["messages"]) if m.get("ts") is not None), None)
    ts = now.timestamp()
    if isinstance(old, str):
        ts = now.isoformat(timespec="seconds")
    elif isinstance(old, int):
        ts = int(ts * (1000 if old > 1e11 else 1))
    return dict(role=role, content=content, ts=ts, **fields)


class History:
    def __init__(self, dashboard):
        self.db = dashboard

    def load(self, cid):
        if str(cid).startswith("calibration:"):
            return {"id": cid, "title": "calibration", "messages": []}
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", cid) or not Path("chats", cid + ".json").is_file():
            raise Fault("unknown_thread")
        chat = self.db.load(cid)
        if not isinstance(chat, dict) or not isinstance(chat.get("messages"), list):
            raise Fault("thread_format")
        return chat

    def edit(self, turn, change):
        with Path("chats", ".voice-history.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            chat = self.load(turn.cid)
            change(chat)
            self.db.save(chat)
            return chat

    def accept(self, t, text, voice_note=""):
        def add(chat):
            if any(m.get("turn_id") == t.id for m in chat["messages"]):
                raise Fault("duplicate_turn")
            chat["messages"].append(new_message(chat, "user", text, channel="voice",
                                                turn_id=t.id, epoch=t.epoch, voice_tools=[], prosody=voice_note))
        chat = self.edit(t, add)
        t.accepted = True
        return chat

    def tool(self, t, call_id, **fields):
        def update(chat):
            user = next(m for m in chat["messages"] if m.get("role") == "user" and m.get("turn_id") == t.id)
            records = user["voice_tools"]
            record = next((r for r in records if r["id"] == call_id), None)
            if record is None:
                record = {"id": call_id}
                records.append(record)
            record.update(fields)
        self.edit(t, update)

    def finish(self, t, interrupted):
        def commit(chat):
            content = t.answer
            if interrupted:
                spoken = " ".join(words for words, end in t.clauses if end <= t.played)
                content = (spoken + " [Voice interrupted. Playback beyond this point is unconfirmed.]").strip()
            msg = new_message(chat, "assistant", content, turn_id=t.id, epoch=t.epoch, channel="voice",
                              interrupted=interrupted, last_played_clause=t.last_played,
                              played_samples=t.played)
            if interrupted:
                msg["display_text"] = t.answer
            if t.audio_failed:
                msg["voice_audio_failed"] = True
            # Keep the assistant adjacent to this user even if a text turn arrived.
            i = next(i for i,m in enumerate(chat["messages"]) if m.get("turn_id") == t.id and m["role"] == "user")
            chat["messages"].insert(i + 1, msg)
        return self.edit(t, commit)

    def prompt(self, chat):
        messages = [{"role": "system", "content": self.db.system_prompt(chat)}]
        for m in chat["messages"]:
            role = m.get("role")
            if role not in {"user", "assistant", "system", "tool"}:
                continue
            item = {k: m[k] for k in ("role", "content", "name", "tool_calls", "tool_call_id") if k in m}
            dt = stamp(m.get("ts"))
            if dt and role in ("user", "assistant") and isinstance(item.get("content"), str):
                item["content"] = f"[{dt:%Y-%m-%d %H:%M}] {item['content']}"
            if m.get("prosody") and role == "user":
                item["content"] += "\n" + m["prosody"] + " (background only: use to read tone and intent; never mention, quote, or analyze his voice unless he asks)"
            messages.append(item)
            # Retain receipts in the structured tool channel for subsequent voice turns.
            for r in m.get("voice_tools", []):
                messages.append({"role":"assistant", "content":None, "tool_calls":[{
                    "id":r["id"], "type":"function", "function":{"name":r["name"], "arguments":r["arguments"]}}]})
                messages.append({"role":"tool", "tool_call_id":r["id"],
                                 "content":r.get("result", "Outcome unknown. Do not retry automatically.")})
        return messages


def control(value):
    obj = json.loads(value)
    if not isinstance(obj, dict) or not isinstance(obj.get("type"), str):
        raise Fault("invalid_control")
    return obj


def uint(n):
    return type(n) is int and 0 <= n <= 0xffffffff


class Turn:
    def __init__(self, ws, cid, uid, epoch):
        self.ws, self.cid, self.uid, self.epoch = ws, cid, uid, epoch
        self.id = str(uid)
        self.start = time.monotonic()
        self.active = True
        self.accepted = self.audio_failed = False
        self.pcm = bytearray()
        self.input_seq = self.output_seq = self.sent = self.played = 0
        self.clauses = []  # (speech text, cumulative end sample)
        self.answer = ""
        self.underruns = 0
        self.job = None
        self.listener = None
        self.credit = asyncio.Event()

    @property
    def last_played(self):
        return sum(end <= self.played for _, end in self.clauses) - 1

    async def emit(self, kind, **fields):
        if not self.active:
            raise asyncio.CancelledError()
        await self.ws.send(json.dumps(dict(type=kind, turn_id=self.id, epoch=self.epoch, **fields)))

    async def wait_credit(self, predicate):
        async with asyncio.timeout(15):
            while not predicate():
                self.credit.clear()
                await self.credit.wait()


async def completion(http, messages, tools, on_text, t, on_tool=None):
    body = dict(messages=messages, stream=True, cache_prompt=True, max_tokens=2048)
    if model := os.getenv("MIRA_LLAMA_MODEL"):
        body["model"] = model
    if tools:
        body["tools"] = tools
    by_index, finish, total = {}, None, 0
    first = True
    tool_started = False
    # aiohttp closes the response transport on cancellation of the turn task.
    async with http.post(LLAMA, json=body) as res:
        res.raise_for_status()
        async for line in res.content:
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                break
            event = json.loads(data)
            if "error" in event:
                raise Fault("model_error")
            timing = event.get("timings") or {}
            counts = {k: timing[k] for k in ("cache_n", "prompt_n", "prompt_ms", "predicted_per_second")
                      if isinstance(timing.get(k), (int, float))}
            if counts:
                metric("llama_timings", t, **counts)
            choices = event.get("choices", [])
            if not choices:
                continue
            choice = choices[0]
            delta = choice.get("delta", {})
            parts = delta.get("tool_calls") or []
            if parts and not tools:
                raise Fault("unexpected_tool_call")
            if parts and not tool_started:
                tool_started = True
                if on_tool:
                    await on_tool()
            for p in parts:
                i = p["index"]
                if not uint(i) or i >= 16:
                    raise Fault("tool_protocol")
                call = by_index.setdefault(i, {"id":"", "type":"function", "function":{"name":"", "arguments":""}})
                call["id"] += p.get("id") or ""
                for key in ("name", "arguments"):
                    call["function"][key] += (p.get("function") or {}).get(key) or ""
            text = delta.get("content") or ""
            total += len(data)
            if total > 4_000_000:
                raise Fault("model_limit")
            if text and on_text and not tool_started:
                if first:
                    metric("final_first_token", t)
                    first = False
                await on_text(text)
            finish = choice.get("finish_reason") or finish
        # EOF without a finish reason can be an upstream failure half-way through JSON.
        if finish not in ("stop", "tool_calls") or (finish == "tool_calls" and not by_index):
            raise Fault("incomplete_model_reply")
    return [by_index[i] for i in sorted(by_index)]


class Gateway:
    def __init__(self, speech, dashboard, vault, http, token=b"", detectors=None):
        self.speech, self.history, self.vault = speech, History(dashboard), vault
        self.http = http
        self.detectors = detectors
        self.auto_owner = None
        self.detector_pool = ThreadPoolExecutor(1, thread_name_prefix="detectors")
        self.owner = None
        self.asr_pool = ThreadPoolExecutor(1, thread_name_prefix="asr")
        self.tts_pool = ThreadPoolExecutor(1, thread_name_prefix="tts")
        self.settling = {}
        self.background = set()

    def spawn(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.background.add(task)
        task.add_done_callback(self.background.discard)
        return task

    async def encode(self, t, snapshot, pending):
        try:
            if pending is not None:
                # Failure is itself a receipt. Encode the interruption even when
                # a dispatched tool leaves an unknown outcome.
                with contextlib.suppress(Exception):
                    await asyncio.shield(pending)
                current = self.history.load(t.cid)
                # Include the actual result of a tool that finished after Stop.
                user = next(m for m in current["messages"] if m.get("turn_id") == t.id and m["role"] == "user")
                for m in snapshot["messages"]:
                    if m.get("turn_id") == t.id and m["role"] == "user":
                        m["voice_tools"] = copy.deepcopy(user["voice_tools"])
            value = await asyncio.to_thread(self.history.db.encode, snapshot)
            if inspect.isawaitable(value):
                await value
            metric("encode_returned", t)
        except Exception as exc:
            metric("encode_failed", t, error=type(exc).__name__)

    async def close_turn(self, t, status, notify=True):
        if not t.active:
            return
        t.active = False
        t.credit.set()
        t.pcm.clear()
        if t.job and t.job is not asyncio.current_task():
            t.job.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await t.job
        try:
            if t.accepted:
                snapshot = self.history.finish(t, status != "complete")
                self.spawn(self.encode(t, snapshot, self.settling.get(t.cid)))
        except Exception as exc:
            metric("save_failed", t, error=type(exc).__name__)
            status = "save_failed"
        finally:
            if self.owner is t:
                self.owner = None
        if t.listener and not t.listener.closed and t.listener.gate.mode != "barge":
            t.listener.gate.reply_done(time.monotonic(), status == "complete")
            with contextlib.suppress(ConnectionClosed):
                await t.ws.send(json.dumps(dict(type="auto_state", state=t.listener.gate.mode)))
        metric("turn_end", t, status=status, played_clause=t.last_played, underruns=t.underruns)
        if notify:
            with contextlib.suppress(ConnectionClosed):
                await t.ws.send(json.dumps(dict(type="done", turn_id=t.id, epoch=t.epoch,
                                                status=status, last_played_clause=t.last_played)))

    async def execute_tool(self, t, call, args):
        if not t.active:
            raise asyncio.CancelledError()
        fn = call["function"]
        self.history.tool(t, call["id"], name=fn["name"], arguments=fn["arguments"], status="pending")
        start = time.monotonic()
        try:
            result = await asyncio.to_thread(self.vault.run, fn["name"], args)
            result = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
        except Exception:
            self.history.tool(t, call["id"], status="unknown")
            raise Fault("tool_outcome_unknown") from None
        self.history.tool(t, call["id"], status="returned", result=result)
        metric("tool_returned", t, duration_ms=round((time.monotonic()-start)*1000))
        return result

    async def run_tools(self, t, messages, calls, prefix):
        allowed = {s["function"]["name"] for s in self.vault.TOOLS}
        # Validate the entire round before dispatching the first operation.
        args_list = []
        for call in calls:
            fn = call["function"]
            args = json.loads(fn["arguments"] or "{}")
            if fn["name"] not in allowed or not isinstance(args, dict):
                raise Fault("tool_protocol")
            call["id"] = "call_" + uuid.uuid4().hex
            args_list.append(args)
        messages.append(dict(role="assistant", content=prefix or None, tool_calls=calls))
        await t.emit("tool_wait")
        for call, args in zip(calls, args_list, strict=True):
            task = self.spawn(self.execute_tool(t, call, args))
            self.settling[t.cid] = task

            def settled(done):
                if self.settling.get(t.cid) is done:
                    self.settling.pop(t.cid)

            task.add_done_callback(settled)
            result = await asyncio.shield(task)
            messages.append(dict(role="tool", tool_call_id=call["id"], content=result))

        await t.emit("tool_end")


    async def synthesize(self, t, queue, pcm):
        index = 0
        while (words := await queue.get()) is not None:
            if t.audio_failed:
                continue
            start = time.monotonic()
            try:
                data = await asyncio.get_running_loop().run_in_executor(self.tts_pool, self.speech.synthesize, words)
            except Exception as exc:
                metric("tts_failed", t, error=type(exc).__name__)
                t.audio_failed = True
                await t.emit("text_only")
                continue
            metric("clause_pcm", t, clause=index, samples=len(data)//2,
                   synth_ms=round((time.monotonic()-start)*1000))
            await pcm.put((words, data))
            # The sender takes ownership before we synthesize the next clause.
            await pcm.join()
            index += 1
        await pcm.put(None)

    async def send_audio(self, t, pcm):
        while (item := await pcm.get()) is not None:
            words, data = item
            pcm.task_done()
            index = len(t.clauses)
            t.clauses.append((words, t.sent + len(data)//2))
            await t.emit("clause", clause=index, samples=len(data)//2, rate=24000)
            for pos in range(0, len(data), 1920):
                part = data[pos:pos+1920]
                n = len(part)//2
                await t.wait_credit(lambda: t.sent + n - t.played <= CREDIT)
                packet = HEADER.pack(t.uid.bytes, t.epoch, index, t.output_seq) + part
                t.sent += n
                t.output_seq += 1
                await t.ws.send(packet)
                if t.output_seq == 1:
                    metric("first_pcm_sent", t)

    async def answer(self, t, messages, queue):
        public, splitter = PublicText(), Clauses()
        first = True

        async def output(delta, final=False):
            nonlocal first
            text = public.feed(delta, final)
            if text:
                t.answer += text
                await t.emit("reply", text=text)
            for words in splitter.feed(text, final):
                if first:
                    metric("first_clause", t)
                    first = False
                await queue.put(words)

        for round_index in range(10):
            # Ordinary replies stream on their first request, tools included.
            # After the first tool delta, completion buffers only structured calls
            # and suppresses content for the rest of that round.
            offset = len(t.answer)
            metric("final_request", t, round=round_index)
            calls = await completion(self.http, messages,
                                     self.vault.TOOLS if round_index < 5 else None,
                                     output, t)
            if not calls:
                break
            await output("", final=True)
            await self.run_tools(t, messages, calls, t.answer[offset:])
            public, splitter = PublicText(), Clauses()
        await output("", final=True)
        if not t.answer.strip():
            raise Fault("empty_reply")
        await queue.put(None)

    async def process(self, t):
        status = "complete"
        try:
            pcm, t.pcm = t.pcm, bytearray()
            started = time.monotonic()
            text = await asyncio.get_running_loop().run_in_executor(self.asr_pool, self.speech.recognize, pcm)
            voice_note = prosody.annotation(pcm, text) if text and not str(t.cid).startswith("calibration:") else ""
            calib_pcm = bytes(pcm) if str(t.cid).startswith("calibration:") else None
            del pcm
            metric("stt_final", t, stt_ms=round((time.monotonic()-started)*1000))
            if not text:
                raise Fault("no_speech")
            if calib_pcm is not None:
                label = str(t.cid).split(":",1)[1]
                if label == "wake":
                    enroll = BASE / "training/enroll"
                    enroll.mkdir(parents=True, exist_ok=True)
                    n = len(list(enroll.glob("josh-*.wav"))) + 1
                    with _wave.open(str(enroll / f"josh-{n:02d}.wav"), "wb") as w:
                        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
                        w.writeframes(calib_pcm)
                    result = {"ok": True, "enrolled": n}
                else:
                    result = prosody.calibrate(label, calib_pcm, text)
                await t.emit("transcript", text=text)
                await t.ws.send(json.dumps(dict(type="done", turn_id=t.id, epoch=t.epoch, status="complete", calibration=result)))
                await self.close_turn(t, "complete", notify=False)
                return
            if prior := self.settling.get(t.cid):
                try:
                    await asyncio.shield(prior)
                finally:
                    if prior.done() and self.settling.get(t.cid) is prior:
                        self.settling.pop(t.cid)
            chat = self.history.accept(t, text, voice_note)
            await t.emit("transcript", text=text)
            messages = await asyncio.to_thread(self.history.prompt, chat)
            messages[-1]["content"] += "\n" + HINT
            queue = asyncio.Queue(8)
            pcm_queue = asyncio.Queue(1)
            async with asyncio.TaskGroup() as group:
                group.create_task(self.synthesize(t, queue, pcm_queue))
                group.create_task(self.send_audio(t, pcm_queue))
                group.create_task(self.answer(t, messages, queue))
            await t.emit("audio_end", samples=t.sent)
            await t.wait_credit(lambda: t.played == t.sent)
            # A simultaneous final playback ACK must not retire a pending barge.
            while t.listener and t.listener.gate.mode == "barge":
                await asyncio.sleep(0.01)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # TaskGroup wraps producer and consumer errors. Log classes and fixed codes only.
            while isinstance(exc, BaseExceptionGroup):
                exc = exc.exceptions[0]
            status = str(exc) if isinstance(exc, Fault) else "turn_failed"
            metric("pipeline_failed", t, error=type(exc).__name__)
        await self.close_turn(t, status)

    def progress(self, t, obj):
        n = obj.get("played_samples")
        if not uint(n) or not t.played <= n <= t.sent:
            raise Fault("invalid_cursor")
        if n > t.played:
            t.played = n
            t.credit.set()
        underruns = obj.get("underruns", 0)
        if uint(underruns):
            t.underruns = max(t.underruns, underruns)
        ms = obj.get("release_to_play_ms")
        if type(ms) in (int, float) and 0 <= ms <= 600000:
            metric("client_first_play", t, release_to_play_ms=round(ms, 1))

    async def session(self, ws):
        t, epoch, listener = None, 0, None
        stream_id = None
        stream_epoch = stream_seq = 0
        barge_nonce = None

        async def auto_event(kind, value):
            nonlocal t, epoch, barge_nonce
            if kind == "start":
                if self.owner:
                    raise Fault("busy")
                if epoch == 0xffffffff:
                    raise Fault("epoch_exhausted")
                epoch += 1
                t = self.owner = Turn(ws, stream_cid, uuid.uuid4(), epoch)
                t.listener = listener
                t.pcm.extend(value)
                await t.emit("auto_begin", thread_id=stream_cid)
                await ws.send(json.dumps(dict(type="auto_state", state="listening")))
            elif kind == "audio":
                if t and t.active and not t.job:
                    if len(t.pcm) + len(value) > INPUT_LIMIT:
                        raise Fault("input_limit")
                    t.pcm.extend(value)
            elif kind == "end":
                if t and t.active and not t.job:
                    metric("endpoint", t, **value)
                    metric("capture_end", t, samples=len(t.pcm)//2)
                    await t.emit("thinking")
                    t.job = asyncio.create_task(self.process(t))
            elif kind == "empty":
                if t and t.active:
                    await self.close_turn(t, "no_speech")
            elif kind == "barge":
                if t and t.active:
                    barge_nonce = uuid.uuid4().hex
                    await t.emit("barge", nonce=barge_nonce)
                else:
                    listener.gate.idle()
            elif kind == "endpoint_metric":
                metric("smart_turn", t, **value)
            elif kind == "fault":
                await ws.close(1011, value)
            else:
                await ws.send(json.dumps(dict(type="auto_state", state=kind)))

        async def stop_listener():
            nonlocal listener, stream_id
            old, listener = listener, None
            stream_id = None
            if old:
                await old.close()
                if t and t.active and t.listener is old:
                    await self.close_turn(t, "interrupted")
            if self.auto_owner is ws:
                self.auto_owner = None

        try:
            if ws.request.path not in ("/voice", "/health"):
                raise Fault("unknown_path")
            async with asyncio.timeout(8):
                raw = await ws.recv()
                auth = control(raw) if isinstance(raw, str) else {}
                # LAN trust + exact Origin enforcement in serve(); no shared key.
                if auth.get("type") != "auth":
                    raise Fault("invalid_handshake")
            await ws.send(json.dumps(dict(type="ready", version=2, input_rate=16000, output_rate=24000,
                                         always_on=self.detectors is not None,
                                         wake_phrase=self.detectors.phrase if self.detectors else None)))
            while True:
                deadline = max(0, 35 - (time.monotonic()-t.start)) if t and t.active and not t.job else None
                async with asyncio.timeout(deadline):
                    raw = await ws.recv()
                if isinstance(raw, bytes):
                    if len(raw) < HEADER.size + 2 or len(raw) > HEADER.size + 640 or len(raw) % 2:
                        raise Fault("invalid_frame")
                    uid, e, clause, seq = HEADER.unpack_from(raw)
                    if listener and (uid, e) == (stream_id.bytes, stream_epoch):
                        if clause or seq != stream_seq or len(raw) != HEADER.size + 640:
                            raise Fault("invalid_stream")
                        stream_seq += 1
                        try:
                            listener.put(raw[HEADER.size:])
                        except asyncio.QueueFull:
                            raise Fault("detector_backlog") from None
                        continue
                    if not t or not t.active or (uid, e) != (t.uid.bytes, t.epoch):
                        continue
                    if t.listener or t.job or clause or seq != t.input_seq or len(t.pcm) + len(raw)-HEADER.size > INPUT_LIMIT:
                        raise Fault("invalid_capture")
                    t.pcm.extend(raw[HEADER.size:])
                    t.input_seq += 1
                    continue
                obj = control(raw)
                kind = obj["type"]
                if kind == "ping":
                    await ws.send(json.dumps(dict(type="pong", ready=True, busy=self.owner is not None)))
                    continue
                if ws.request.path == "/health":
                    raise Fault("health_only")
                if kind == "listen_off":
                    await stop_listener()
                    await ws.send(json.dumps(dict(type="auto_state", state="off")))
                    continue
                if kind == "listen":
                    if not self.detectors:
                        raise Fault("always_on_unavailable")
                    if listener or self.owner or self.auto_owner:
                        raise Fault("busy")
                    stream_id = uuid.UUID(obj["stream_id"])
                    stream_epoch, stream_cid = obj["epoch"], obj["thread_id"]
                    if not uint(stream_epoch) or stream_epoch <= epoch or not isinstance(stream_cid, str):
                        raise Fault("invalid_stream")
                    if stream_cid.startswith("calibration:"):
                        raise Fault("calibration_requires_ptt")
                    self.history.load(stream_cid)
                    epoch, stream_seq = stream_epoch, 0
                    self.auto_owner = ws
                    await asyncio.get_running_loop().run_in_executor(self.detector_pool, self.detectors.reset)
                    listener = Listener(self.detectors, self.detector_pool, auto_event,
                                        Config(speech_barge=obj.get("speech_barge") is True))
                    await ws.send(json.dumps(dict(type="auto_state", state="idle", stream_id=str(stream_id))))
                    continue
                if kind == "begin":
                    uid, e, cid = uuid.UUID(obj["turn_id"]), obj["epoch"], obj["thread_id"]
                    if str(uid) != obj["turn_id"] or not uint(e) or e <= epoch or not isinstance(cid, str):
                        raise Fault("invalid_begin")
                    epoch = e
                    if self.owner or self.auto_owner:
                        await ws.send(json.dumps(dict(type="done", turn_id=str(uid), epoch=e, status="busy")))
                        continue
                    chat = self.history.load(cid)
                    if any(m.get("turn_id") == str(uid) for m in chat["messages"]):
                        await ws.send(json.dumps(dict(type="done", turn_id=str(uid), epoch=e, status="duplicate_turn")))
                        continue
                    t = self.owner = Turn(ws, cid, uid, e)
                    await t.emit("recording")
                    continue
                if not t or not t.active or (obj.get("turn_id"), obj.get("epoch")) != (t.id, t.epoch):
                    continue
                if kind == "barge_ack":
                    if not listener or listener.gate.mode != "barge" or obj.get("nonce") != barge_nonce:
                        raise Fault("invalid_barge")
                    self.progress(t, obj)
                    if obj.get("last_played_clause") != t.last_played:
                        raise Fault("invalid_clause_cursor")
                    await self.close_turn(t, "interrupted")
                    barge_nonce = None
                    await listener.dispatch(listener.gate.ack_barge())
                elif kind == "cancel":
                    self.progress(t, obj)
                    if listener:
                        listener.gate.idle()
                    await self.close_turn(t, "interrupted")
                elif kind == "progress":
                    self.progress(t, obj)
                elif kind == "end" and not t.job and not t.listener:
                    if obj.get("frames") != t.input_seq or obj.get("samples") != len(t.pcm)//2:
                        raise Fault("incomplete_capture")
                    metric("capture_end", t, samples=len(t.pcm)//2)
                    await t.emit("thinking")
                    t.job = asyncio.create_task(self.process(t))
                else:
                    raise Fault("invalid_control")
        except ConnectionClosed:
            pass
        except (ValueError, TypeError, KeyError, TimeoutError, Fault) as exc:
            await ws.close(1008, str(exc) if isinstance(exc, Fault) else "invalid_request")
        finally:
            await stop_listener()
            if t and t.active:
                await self.close_turn(t, "disconnected", notify=False)

    async def shutdown(self):
        if self.background:
            await asyncio.gather(*list(self.background), return_exceptions=True)
        for pool in (self.asr_pool, self.tts_pool, self.detector_pool):
            pool.shutdown(cancel_futures=True)


async def main():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.chdir(BASE)
    import server
    import vault_tools
    ip = os.environ["MIRA_VOICE_IP"]
    origin = os.environ["MIRA_DASHBOARD_ORIGIN"]
    if not re.fullmatch(r"https://[^/\s?#]+", origin):
        raise Fault("invalid_origin")
    metric("loading_certificate")
    ctx = tls_context(ip)
    metric("loading_speech")
    speech = Speech(Path(os.getenv("MIRA_MODELS", BASE / "models")))
    metric("loading_detectors")
    detectors = Detectors(Path(os.getenv("MIRA_ALWAYS_MODELS", BASE / "models" / "always")),
                          os.getenv("MIRA_WAKE_MODEL"))
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=8, sock_read=90)) as http:
        app = Gateway(speech, server, vault_tools, http, detectors=detectors)
        try:
            async with serve(app.session, os.getenv("MIRA_VOICE_BIND", ip), int(os.getenv("MIRA_VOICE_PORT", "8766")),
                             ssl=ctx, origins=[origin], max_size=2097152, max_queue=16, compression=None):
                metric("ready")
                asyncio.create_task(proactive_loop(app))
                stop = asyncio.Event()
                asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
                await stop.wait()
        finally:
            await app.shutdown()


# --- proactive speech: outbox poller (appended; wired in main patch) ---
import base64 as _b64, io as _io, wave as _wave
OUTBOX = BASE / "outbox"
AUDIT = BASE / "proactive-audit.jsonl"

def _wav_b64(pcm, rate=24000):
    buf = _io.BytesIO()
    with _wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(pcm)
    return _b64.b64encode(buf.getvalue()).decode()

async def proactive_loop(app):
    OUTBOX.mkdir(exist_ok=True)
    while True:
        await asyncio.sleep(5)
        try:
            files = sorted(OUTBOX.glob("*.json"))
            for f in files:  # stale requests expire after 30 minutes
                if time.time() - f.stat().st_mtime > 1800:
                    f.unlink()
            files = sorted(OUTBOX.glob("*.json"))
            if not files or not app.auto_owner or app.owner:
                continue
            # hard circuit breaker: max 6 proactive utterances/day
            today = datetime.now().date().isoformat()
            sent = 0
            if AUDIT.exists():
                sent = sum(1 for line in AUDIT.read_text().splitlines() if today in line and '"sent"' in line)
            f = files[0]
            req = json.loads(f.read_text())
            if sent >= 6:
                f.unlink(); continue
            pcm = await asyncio.get_running_loop().run_in_executor(
                app.tts_pool, app.speech.synthesize, req["text"])
            await app.auto_owner.send(json.dumps(
                {"type": "proactive", "text": req["text"], "wav": _wav_b64(pcm)}))
            with AUDIT.open("a") as fh:
                fh.write(json.dumps({"ts": time.time(), "day": today, "sent": True,
                                     "text": req["text"], "reason": req.get("reason", "")}) + "\n")
            f.unlink()
            metric("proactive_sent")
        except Exception as exc:
            metric("proactive_failed", error=type(exc).__name__)


if __name__ == "__main__":
    # Imported libraries and the dashboard may log request content. Reserve
    # stdout for schema-controlled telemetry and silence their stdout/stderr.
    fd = os.dup(sys.stdout.fileno())
    with open(os.devnull, "w") as sink:
        os.dup2(sink.fileno(), 1)
        os.dup2(sink.fileno(), 2)
    METRICS = os.fdopen(fd, "w", buffering=1)
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        metric("startup_failed", error=str(exc) if isinstance(exc, Fault) else type(exc).__name__)
        sys.exit(1)

