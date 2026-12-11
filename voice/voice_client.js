/* Dashboard integration: window.mountthe agentVoice({mount, url, getThreadId, onMessage}).
   onMessage receives display events only. See BUILD.md for a complete splice. */
(() => {
  "use strict";

  // AudioWorkletGlobalScope. Integrate source samples over each output interval.
  // Fractional phase and partial frames survive render-quantum boundaries.
  function captureModule() {
    class Capture extends AudioWorkletProcessor {
      constructor() {
        super();
        this.id = 0;
        this.port.onmessage = ({data}) => {
          if (data.start) {
            this.id = data.start;
            this.continuous = Boolean(data.continuous);
            this.frame = new Int16Array(320);
            this.pos = this.count = this.area = this.fill = 0;
          } else if (data.id === this.id && this.id) {
            if (data.flush) this.finish();
            else this.id = 0;
          }
        };
      }
      emit() {
        const pcm = this.frame.slice(0, this.pos);
        this.port.postMessage({id: this.id, pcm}, [pcm.buffer]);
        this.pos = 0;
      }
      finish() {
        if (this.pos) this.emit();
        this.port.postMessage({id: this.id, end: true});
        this.id = 0;
      }
      process(inputs) {
        const channels = inputs[0];
        if (!this.id || !channels?.length) return true;
        for (let i = 0; i < channels[0].length && this.id; i++) {
          let sample = 0;
          for (const ch of channels) sample += ch[i];
          sample /= channels.length;
          // Integer phase units avoid accumulating clock error at 44.1 kHz.
          let remaining = 16000;
          while (remaining > 0 && this.id) {
            const take = Math.min(remaining, sampleRate - this.fill);
            this.area += sample * take;
            this.fill += take;
            remaining -= take;
            if (this.fill === sampleRate) {
              const x = Math.max(-1, Math.min(1, this.area / sampleRate));
              this.frame[this.pos++] = Math.round(x * (x < 0 ? 32768 : 32767));
              this.area = this.fill = 0;
              this.count++;
              if (this.pos === 320) this.emit();
              if (!this.continuous && this.count === 480000) this.finish();
            }
          }
        }
        return true;
      }
    }
    registerProcessor("mira-capture", Capture);
  }

  const HEADER = 28;
  function uuidBytes(id) {
    return Uint8Array.from(id.replaceAll("-", "").match(/../g), h => parseInt(h, 16));
  }

  window.mountthe agentVoice = function ({mount, url, getThreadId, onMessage, token}) {
    if (!mount || typeof getThreadId !== "function" || typeof onMessage !== "function") {
      throw new TypeError("Voice needs a mount, current thread getter and chat display callback.");
    }
    const endpoint = new URL(url, location.href);
    if (endpoint.protocol !== "wss:") throw new TypeError("Voice requires WSS.");
    const panel = document.createElement("div");
    panel.innerHTML = '<button type="button">Enable voice</button> ' +
      '<button type="button" disabled aria-pressed="false">Always-on: off</button> ' +
      '<button type="button" disabled>Mute microphone</button> ' +
      '<button type="button" disabled>Hold to talk</button> ' +
      '<button type="button" disabled>Stop reply</button> ' +
      '<label><input type="checkbox"> Headphones: interrupt on speech</label> ' +
      '<output role="status" aria-live="polite"></output>';
    mount.append(panel);
    const [enable, always, mute, ptt, stop] = panel.querySelectorAll("button");
    const headset = panel.querySelector("input");
    const status = panel.querySelector("output");
    ptt.style.touchAction = "none";
    let ws, ctx, stream, capture, mic, silent, current, ready = false;
    let epoch = 0, run = 0, disposed = false, pressed = null;
    let autoStream = null, autoState = "idle", wakePhrase = "Hey Jarvis";
    const listeners = new AbortController();
    const listen = (el, event, fn) => el.addEventListener(event, fn, {signal: listeners.signal});
    const state = (s) => { status.value = s; panel.dataset.state = s.split(" ")[0].toLowerCase(); };
    state("Voice off");

    function send(obj) {
      if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify(obj));
    }
    function control(t, type, fields = {}) {
      send({type, turn_id: t.id, epoch: t.epoch, ...fields});
    }
    function display(t, type, fields = {}) {
      try { onMessage({type, thread_id: t.cid, turn_id: t.id, ...fields}); }
      catch { state("Chat display unavailable"); }
    }
    function outputClock() {
      const stamp = ctx.getOutputTimestamp?.();
      if (stamp && stamp.performanceTime > 0) return stamp;
      return {contextTime: Math.max(0, ctx.currentTime - (ctx.outputLatency || ctx.baseLatency || 0)),
              performanceTime: performance.now()};
    }
    function cursor(t) {
      const stamp = outputClock();
      while (t.timeline.length) {
        const part = t.timeline[0];
        const played = Math.max(0, Math.min(part.n, Math.floor((stamp.contextTime - part.at) * 24000)));
        t.played = Math.max(t.played, part.offset + played);
        if (played > 0 && !t.timed) {
          t.timed = true;
          t.firstMs = Math.max(0, stamp.performanceTime + (part.at - stamp.contextTime)*1000 - t.release);
          state("Speaking");
        }
        if (played < part.n) break;
        t.timeline.shift();
      }
      return t.played;
    }
    function progress(t, type) {
      const n = cursor(t);
      const fields = {played_samples: n, underruns: t.underruns};
      if (t.firstMs !== undefined) {
        fields.release_to_play_ms = t.firstMs;
        delete t.firstMs;
      }
      if (type === "cancel" || n !== t.reported) {
        control(t, type, fields);
        t.reported = n;
      }
    }
    function finish(t, reason) {
      if (current !== t) return;
      current = null; // Fence queued postMessage events and late network frames first.
      pressed = null;
      clearTimeout(t.tail);
      clearTimeout(t.toolTimer);
      if (!t.automatic) capture?.port.postMessage({id: t.epoch});
      for (const node of t.nodes) {
        node.onended = null;
        node.stop();
        node.disconnect();
      }
      t.nodes.clear();
      t.timeline.length = 0;
      stop.disabled = true;
      state(autoStream ? autoLabel() : (reason === "complete" || reason === "interrupted" ? "Ready" : reason.replaceAll("_", " ")));
      display(t, "done", {status: reason});
    }
    function cancel(reason = "interrupted") {
      const t = current;
      if (!t) return;
      progress(t, "cancel");
      finish(t, reason);
    }
    function disconnect(reason) {
      ++run;
      if (autoStream) send({type: "listen_off"});
      autoStream = null;
      always.setAttribute("aria-pressed", "false");
      always.textContent = "Always-on: off";
      headset.disabled = false;
      ready = false;
      if (current) cancel(reason);
      const socket = ws;
      ws = null;
      socket?.close();
      stream?.getTracks().forEach(track => track.stop());
      stream = null;
      capture?.disconnect();
      mic?.disconnect();
      silent?.disconnect();
      ctx?.close().catch(() => {});
      ctx = capture = mic = silent = null;
      pressed = null;
      enable.disabled = false;
      enable.hidden = false;
      always.disabled = mute.disabled = true;
      stop.disabled = ptt.disabled = true;
      state(reason.replaceAll("_", " "));
    }
    function begin(source) {
      if (!ready || pressed !== null || ctx.state !== "running") return;
      const cid = getThreadId();
      if (!cid) { state("Select a saved chat"); return; }
      if (current) cancel();
      if (autoStream) {
        capture.port.postMessage({id: autoStream.epoch});
        send({type: "listen_off"});
        autoStream = null;
        always.setAttribute("aria-pressed", "false");
        always.textContent = "Always-on: off";
        headset.disabled = false;
      }
      pressed = source;
      const id = crypto.randomUUID();
      const t = {id, bytes: uuidBytes(id), cid: String(cid), epoch: ++epoch,
        inputSeq: 0, outputSeq: 0, samples: 0, received: 0, played: 0, reported: 0,
        nodes: new Set(), timeline: [], clauseEnds: [], next: 0, clause: -1, remaining: 0, underruns: 0, recording: true};
      current = t;
      stop.disabled = false;
      state("Recording");
      control(t, "begin", {thread_id: t.cid});
      capture.port.postMessage({start: t.epoch});
    }
    function release(source) {
      if (pressed !== source) return;
      pressed = null;
      const t = current;
      if (!t?.recording) return;
      t.release = performance.now();
      t.tail = setTimeout(() => {
        if (current === t) capture.port.postMessage({id: t.epoch, flush: true});
      }, 100);
    }
    function captured({data}) {
      const t = autoStream && autoStream.epoch === data.id ? autoStream : current;
      if (!t?.recording || t.epoch !== data.id) return;
      if (data.end) {
        clearTimeout(t.tail);
        t.release ??= performance.now();
        t.recording = false;
        pressed = null;
        control(t, "end", {frames: t.inputSeq, samples: t.samples});
        state("Thinking");
        return;
      }
      if (ws.bufferedAmount > 17000) { disconnect("Upload congested · microphone muted"); return; }
      const packet = new ArrayBuffer(HEADER + data.pcm.length * 2);
      const v = new DataView(packet);
      new Uint8Array(packet).set(t.bytes);
      v.setUint32(16, t.epoch, true);
      v.setUint32(24, t.inputSeq++, true);
      for (let i = 0; i < data.pcm.length; i++) v.setInt16(HEADER + i*2, data.pcm[i], true);
      t.samples += data.pcm.length;
      ws.send(packet);
    }
    function audio(t, packet) {
      if (packet.byteLength <= HEADER || (packet.byteLength - HEADER) % 2) throw Error();
      const v = new DataView(packet);
      if (v.getUint32(16, true) !== t.epoch || !t.bytes.every((b,i) => v.getUint8(i) === b)) return;
      const n = (packet.byteLength - HEADER) / 2;
      if (ctx.state !== "running" || v.getUint32(20, true) !== t.clause ||
          v.getUint32(24, true) !== t.outputSeq++ || n > t.remaining) throw Error();
      t.remaining -= n;
      const buf = ctx.createBuffer(1, n, 24000);
      const channel = buf.getChannelData(0);
      for (let i = 0; i < n; i++) channel[i] = v.getInt16(HEADER + i*2, true) / 32768;
      const src = ctx.createBufferSource();
      src.buffer = buf;
      src.connect(ctx.destination);
      if (t.next > 0 && t.next < ctx.currentTime) t.underruns++;
      const at = t.next >= ctx.currentTime && t.next > 0 ? t.next : ctx.currentTime + 0.06;
      t.timeline.push({at, n, offset: t.received});
      t.received += n;
      t.next = at + n / 24000;
      t.nodes.add(src);
      src.onended = () => { t.nodes.delete(src); src.disconnect(); };
      src.start(at);
    }
    function autoLabel() {
      return {idle: `Idle · say “${wakePhrase}”`, wake: "Wake · ready",
        listening: "Listening", followup: "Listening · follow-up window",
        speaking: "Speaking", thinking: "Thinking"}[autoState] || "Idle";
    }
    function startAlways() {
      if (!ready || autoStream) return;
      const cid = String(getThreadId() || "");
      if (!cid || cid.startsWith("calibration:")) { state("Select a saved chat for always-on"); return; }
      if (current) cancel();
      const id = crypto.randomUUID();
      autoStream = {id, bytes: uuidBytes(id), cid, epoch: ++epoch, inputSeq: 0, samples: 0, recording: true};
      autoState = "idle";
      send({type: "listen", stream_id: id, epoch, thread_id: cid, speech_barge: headset.checked});
      capture.port.postMessage({start: epoch, continuous: true});
      always.setAttribute("aria-pressed", "true");
      always.textContent = "Always-on: on";
      headset.disabled = true;
      state(autoLabel());
    }
    function incoming(data, generation) {
      if (run !== generation) return;
      const t = current;
      if (data instanceof ArrayBuffer) {
        if (t) audio(t, data);
        return;
      }
      const m = JSON.parse(data);
      if (m.type === "ready") {
        if (m.version !== 2 || m.input_rate !== 16000 || m.output_rate !== 24000) throw Error();
        ready = true;
        ctx.onstatechange = () => {
          if (run === generation && ctx.state !== "running") disconnect("Voice audio suspended");
        };
        ptt.disabled = false;
        enable.hidden = true;
        always.disabled = !m.always_on;
        mute.disabled = false;
        wakePhrase = m.wake_phrase || "the agent";
        state("Ready");
        return;
      }
      if (m.type === "proactive") {
        state("the agent");
        if (onMessage) onMessage({type: "reply", text: m.text, proactive: true});
        const audio = new Audio("data:audio/wav;base64," + m.wav);
        audio.play().catch(() => {});
        audio.onended = () => state(autoStream ? autoLabel() : "Ready");
        return;
      }
      if (m.type === "auto_state") {
        if (autoStream) { autoState = m.state; state(autoLabel()); }
        return;
      }
      if (m.type === "auto_begin") {
        if (!autoStream || m.thread_id !== autoStream.cid || !Number.isSafeInteger(m.epoch) || m.epoch <= epoch) return;
        if (current) finish(current, "interrupted");
        epoch = m.epoch;
        current = {id: m.turn_id, bytes: uuidBytes(m.turn_id), cid: m.thread_id, epoch: m.epoch,
          automatic: true, inputSeq: 0, outputSeq: 0, samples: 0, received: 0, played: 0, reported: 0,
          nodes: new Set(), timeline: [], clauseEnds: [], next: 0, clause: -1, remaining: 0,
          underruns: 0, recording: false};
        stop.disabled = false;
        return;
      }
      if (!t || m.turn_id !== t.id || m.epoch !== t.epoch) return;
      if (m.type === "barge") {
        const played = cursor(t);
        const last = t.clauseEnds.filter(end => end <= played).length - 1;
        finish(t, "interrupted"); // Stop scheduled sources before ACK, retain final cursor.
        control(t, "barge_ack", {nonce: m.nonce, played_samples: played,
          last_played_clause: last, underruns: t.underruns});
        return;
      }
      if (m.type === "thinking") {
        t.release ??= performance.now();
        autoState = "thinking";
        state("Thinking");
        return;
      }
      if (m.type === "transcript" || m.type === "reply") display(t, m.type, {text: m.text});
      else if (m.type === "tool_wait") {
        state("Thinking · checking the vault");
        t.toolTimer = setTimeout(() => {
          if (current !== t || t.chimed) return;
          t.chimed = true;
          const tone = ctx.createOscillator(), gain = ctx.createGain();
          const start = ctx.currentTime;
          tone.frequency.value = 440;
          gain.gain.setValueAtTime(0, start);
          gain.gain.linearRampToValueAtTime(0.035, start + 0.015);
          gain.gain.linearRampToValueAtTime(0, start + 0.13);
          tone.connect(gain).connect(ctx.destination);
          t.nodes.add(tone);
          tone.onended = () => { t.nodes.delete(tone); tone.disconnect(); gain.disconnect(); };
          tone.start(start);
          tone.stop(start + 0.14);
        }, 600);
      } else if (m.type === "tool_end") {
        clearTimeout(t.toolTimer);
        state("Thinking");
      }
      else if (m.type === "text_only") state("Speech unavailable · reply in chat");
      else if (m.type === "clause") {
        if (t.remaining || m.clause !== t.clause+1 || m.rate !== 24000 ||
            !Number.isSafeInteger(m.samples) || m.samples <= 0) throw Error();
        t.clause = m.clause;
        t.clauseEnds.push((t.clauseEnds.at(-1) || 0) + m.samples);
        t.remaining = m.samples;
      } else if (m.type === "audio_end") {
        if (t.remaining || m.samples !== t.received) throw Error();
        progress(t, "progress");
      } else if (m.type === "done") finish(t, m.status);
    }

    async function connect() {
      if (enable.disabled || disposed) return;
      const generation = ++run;
      enable.disabled = true;
      state("Connecting");
      let moduleUrl;
      try {
        if (!window.isSecureContext || !navigator.mediaDevices) throw Error();
        ctx = new AudioContext({latencyHint: "interactive"});
        await ctx.resume();
        if (run !== generation) return;
        const media = await navigator.mediaDevices.getUserMedia({audio: {channelCount: 1,
          echoCancellation: true, noiseSuppression: true, autoGainControl: true}, video: false});
        if (run !== generation) { media.getTracks().forEach(track => track.stop()); return; }
        stream = media;
        const track = media.getAudioTracks()[0];
        track.onended = () => { if (run === generation) disconnect("Microphone disconnected"); };
        moduleUrl = URL.createObjectURL(new Blob(["(", captureModule.toString(), ")()"],
                                                 {type: "text/javascript"}));
        await ctx.audioWorklet.addModule(moduleUrl);
        if (run !== generation) return;
        capture = new AudioWorkletNode(ctx, "mira-capture");
        capture.port.onmessage = captured;
        capture.onprocessorerror = () => { if (run === generation) disconnect("Microphone processing failed"); };
        mic = ctx.createMediaStreamSource(media);
        silent = ctx.createGain();
        silent.gain.value = 0;
        mic.connect(capture).connect(silent).connect(ctx.destination);
        const socket = new WebSocket(endpoint);
        ws = socket;
        socket.binaryType = "arraybuffer";
        socket.onopen = () => { if (run === generation) send({type: "auth"}); };
        socket.onmessage = event => {
          try { incoming(event.data, generation); }
          catch { if (run === generation) disconnect("Voice connection error"); }
        };
        socket.onclose = event => {
          if (run === generation) disconnect(event.reason || "Voice disconnected");
        };
      } catch {
        if (run === generation) disconnect("Check microphone permission, HTTPS and WSS");
      } finally {
        if (moduleUrl) URL.revokeObjectURL(moduleUrl);
      }
    }

    listen(enable, "click", connect);
    listen(stop, "click", () => cancel());
    listen(mute, "click", () => disconnect("Muted · microphone stopped"));
    listen(always, "click", () => autoStream ? disconnect("Voice off") : startAlways());
    listen(ptt, "pointerdown", e => {
      if (e.button !== 0 || !e.isPrimary) return;
      e.preventDefault();
      ptt.setPointerCapture(e.pointerId);
      begin(e.pointerId);
    });
    listen(ptt, "pointerup", e => release(e.pointerId));
    for (const name of ["pointercancel", "lostpointercapture"]) {
      listen(ptt, name, e => { if (pressed === e.pointerId) cancel(); });
    }
    listen(ptt, "contextmenu", e => e.preventDefault());
    listen(window, "keydown", e => {
      if (!ready || e.code !== "Space" || e.ctrlKey || e.metaKey || e.altKey ||
          e.target.isContentEditable || (e.target !== ptt && e.target.closest?.("input,textarea,select,button,a"))) return;
      e.preventDefault();
      if (!e.repeat) begin("space");
    });
    listen(window, "keyup", e => { if (e.code === "Space") release("space"); });
    listen(window, "blur", () => { if (!autoStream) cancel(); });
    listen(document, "visibilitychange", () => { document.title = document.hidden && autoStream ? "the agent listening" : document.title.replace(/^the agent listening$/, "the agent"); });
    listen(window, "pagehide", () => disconnect("Voice off"));
    const ticker = setInterval(() => {
      if (autoStream && String(getThreadId()) !== autoStream.cid) { disconnect("Thread changed · microphone muted"); return; }
      if (!current) return;
      if (String(getThreadId()) !== current.cid || ctx.state !== "running") cancel();
      else if (current.received) progress(current, "progress");
    }, 35);
    return {
      cancel() { if (autoStream) disconnect("Thread changed · microphone muted"); else cancel(); },
      mute() { disconnect("Muted · microphone stopped"); },
      destroy() {
        disposed = true;
        clearInterval(ticker);
        listeners.abort();
        disconnect("Voice off");
        panel.remove();
      }
    };
  };
})();
