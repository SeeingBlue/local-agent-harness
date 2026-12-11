"""CPU detectors and bounded, memory-only always-on audio gate.

Only Gate's start/audio events may enter ASR. Idle and wake-trigger blocks
never do. A wake phrase must be followed by the listening indicator.
"""
import asyncio
import contextlib
import os
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import onnxruntime as ort

RATE = 16000
BLOCK = 1280  # 80 ms, openWakeWord's native step


def session(path):
    opt = ort.SessionOptions()
    opt.intra_op_num_threads = opt.inter_op_num_threads = 1
    opt.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    opt.log_severity_level = 4
    return ort.InferenceSession(str(path), opt, providers=["CPUExecutionProvider"])


class Silero:
    """Silero v5.1.2 ONNX, 512 samples plus 64 context samples at 16 kHz."""
    def __init__(self, path):
        self.model = session(path)
        self.reset()

    def reset(self):
        self.state = np.zeros((2, 1, 128), np.float32)
        self.context = np.zeros((1, 64), np.float32)
        self.pending = np.empty(0, np.float32)

    def feed(self, pcm):
        self.pending = np.concatenate((self.pending, np.frombuffer(pcm, '<i2').astype(np.float32) / 32768))
        scores = []
        while len(self.pending) >= 512:
            x = np.concatenate((self.context, self.pending[:512][None]), axis=1)
            self.pending = self.pending[512:]
            out, self.state = self.model.run(None, {'input': x, 'state': self.state,
                                                   'sr': np.array(RATE, np.int64)})
            self.context = x[:, -64:].copy()
            scores.append(float(out.item()))
        return max(scores, default=0.0)


class SmartTurn:
    def __init__(self, path):
        # Construct locally; never from_pretrained / never contact a model hub.
        from transformers import WhisperFeatureExtractor
        self.extract = WhisperFeatureExtractor(chunk_length=8)
        self.model = session(path)

    def predict(self, pcm):
        x = np.frombuffer(pcm, '<i2').astype(np.float32) / 32768
        x = x[-8 * RATE:]
        x = np.pad(x, (8 * RATE - len(x), 0))
        features = self.extract(x, sampling_rate=RATE, return_tensors='np',
                                padding='max_length', max_length=8 * RATE,
                                truncation=True, do_normalize=True).input_features.astype(np.float32)
        return float(self.model.run(None, {'input_features': features})[0].reshape(-1)[0])


class Detectors:
    def __init__(self, directory, wake_model=None):
        from openwakeword.model import Model
        directory = Path(directory)
        wake_model = Path(wake_model or directory / 'hey_jarvis_v0.1.onnx')
        self.phrase = os.getenv('MIRA_WAKE_PHRASE', 'Hey Jarvis' if wake_model.name == 'hey_jarvis_v0.1.onnx' else 'the agent')
        self.wake = Model(wakeword_models=[str(wake_model)], inference_framework='onnx',
                          melspec_model_path=str(directory / 'melspectrogram.onnx'),
                          embedding_model_path=str(directory / 'embedding_model.onnx'), ncpu=1)
        # Upstream uses 10 s of raw PCM although streaming inference only needs
        # the last 1280+480 samples. Keep a conservative 2 s raw ring instead.
        self.wake.preprocessor.raw_data_buffer = deque(maxlen=2 * RATE)
        self.wake_enabled = True
        self.vad = Silero(directory / 'silero_vad.onnx')
        self.turn = SmartTurn(directory / 'smart-turn-v3.0.onnx')

    def reset(self):
        self.wake.reset()
        self.vad.reset()
        self.wake_enabled = True

    def feed(self, pcm, detect_wake=True):
        if detect_wake and not self.wake_enabled:
            self.wake.reset()
        self.wake_enabled = detect_wake
        score = max(self.wake.predict(np.frombuffer(pcm, '<i2')).values()) if detect_wake else 0.0
        return float(score), self.vad.feed(pcm)


@dataclass
class Config:
    wake_threshold: float = 0.5
    vad_threshold: float = 0.5
    speech_ms: int = 160
    barge_ms: int = 240
    soft_silence_ms: int = 400
    hard_silence_ms: int = 1200
    max_turn_ms: int = 30000
    no_speech_ms: int = 5000
    followup_s: float = 8.0
    echo_guard_s: float = 0.4
    speech_barge: bool = False  # Opt in only with headphones / tested AEC.


class Gate:
    """Deterministic state machine; time is monotonic, duration is audio time."""
    def __init__(self, config=None):
        self.cfg = config or Config()
        self.mode = 'idle'
        self.reset_buffers()
        self.follow_until = self.guard_until = self.barge_until = 0.0

    def reset_buffers(self):
        self.ring = bytearray()
        self.recent = bytearray()
        self.pending = bytearray()
        self.speech = self.silence = self.total = self.checked = 0
        self.voiced = False

    def idle(self):
        self.mode = 'idle'
        self.reset_buffers()

    def reply_done(self, now, complete):
        self.reset_buffers()
        self.mode = 'followup' if complete else 'idle'
        self.guard_until = now + self.cfg.echo_guard_s
        self.follow_until = self.guard_until + self.cfg.followup_s

    def activate(self, initial=b''):
        self.reset_buffers()
        self.mode = 'listening'
        self.recent.extend(initial)
        self.total = len(initial) * 1000 // (2 * RATE)
        return [('start', initial)]

    def ack_barge(self):
        if self.mode != 'barge':
            raise ValueError('no_barge_pending')
        return self.activate(bytes(self.pending))

    def tick(self, now):
        if self.mode == 'followup' and now >= self.follow_until:
            self.idle()
            return [('idle', None)]
        if self.mode == 'barge' and now >= self.barge_until:
            self.idle()
            return [('fault', 'barge_ack_timeout')]
        return []

    def feed(self, pcm, wake, vad, now):
        events = self.tick(now)
        if events and events[0][0] == 'fault':
            return events
        ms = len(pcm) * 1000 // (2 * RATE)
        high = vad >= self.cfg.vad_threshold
        if self.mode in ('idle', 'busy'):
            self.speech = self.speech + ms if high else 0
            hit = wake >= self.cfg.wake_threshold
            if self.mode == 'busy':
                if self.cfg.speech_barge:
                    self.ring.extend(pcm)
                    del self.ring[:-RATE * 2 * 320 // 1000]
                speech_hit = self.cfg.speech_barge and self.speech >= self.cfg.barge_ms
                if hit or speech_hit:
                    # Headset speech interruption retains onset; wake interruption
                    # deliberately excludes the trigger phrase and preceding audio.
                    onset = bytes(self.ring) if speech_hit and not hit else b''
                    self.reset_buffers()
                    self.pending.extend(onset)
                    self.mode = 'barge'
                    self.barge_until = now + 0.75
                    return events + [('barge', None)]
            elif hit:
                # Deliberately exclude every sample at/before wake detection.
                return events + [('wake', None)] + self.activate()
            return events
        if self.mode == 'barge':
            self.pending.extend(pcm)
            del self.pending[:-2 * RATE]  # 1 s upper bound, no ASR until ACK.
            return events
        if self.mode == 'followup':
            if now < self.guard_until:
                return events
            self.ring.extend(pcm)
            del self.ring[:-RATE * 2 * 320 // 1000]
            self.speech = self.speech + ms if high else 0
            if self.speech >= self.cfg.speech_ms:
                initial = bytes(self.ring)
                events += self.activate(initial)
                self.voiced = True
                self.speech = self.cfg.speech_ms
            return events
        if self.mode == 'listening':
            self.total += ms
            self.recent.extend(pcm)
            del self.recent[:-8 * RATE * 2]
            events.append(('audio', pcm))
            self.speech = self.speech + ms if high else 0
            self.voiced |= self.speech >= self.cfg.speech_ms
            self.silence = 0 if high else self.silence + ms
            if high:
                self.checked = 0
            if self.total >= self.cfg.max_turn_ms:
                return events + self.endpoint(1.0, forced=True)
            if not self.voiced and self.total >= self.cfg.no_speech_ms:
                self.idle()
                return events + [('empty', None)]
            if self.voiced and self.silence >= self.cfg.hard_silence_ms:
                return events + self.endpoint(1.0, forced=True)
            if self.voiced and self.silence >= self.cfg.soft_silence_ms and self.silence - self.checked >= 400:
                self.checked = self.silence
                events.append(('check', bytes(self.recent)))
        return events

    def endpoint(self, probability, forced=False):
        if self.mode == 'listening' and (probability >= 0.5 or forced):
            self.mode = 'busy'
            self.reset_buffers()
            return [('end', {'probability': probability, 'forced': forced})]
        return []


class Listener:
    """Bounded queue keeps detector inference off the WSS control receiver."""
    def __init__(self, models, pool, callback, config=None):
        self.models, self.pool, self.callback = models, pool, callback
        self.gate = Gate(config)
        self.queue = asyncio.Queue(12)  # 240 ms; overload fails closed.
        self.partial = bytearray()
        self.closed = False
        self.last_audio = time.monotonic()
        self.job = asyncio.create_task(self.run())

    def put(self, pcm):
        self.queue.put_nowait((time.monotonic(), pcm))

    async def dispatch(self, events):
        for kind, value in events:
            if kind == 'check':
                start = time.monotonic()
                p = await asyncio.get_running_loop().run_in_executor(self.pool, self.models.turn.predict, value)
                await self.callback('endpoint_metric', {'inference_ms': (time.monotonic() - start) * 1000, 'probability': p})
                await self.dispatch(self.gate.endpoint(p))
            else:
                await self.callback(kind, value)

    async def run(self):
        try:
            while not self.closed:
                try:
                    arrival, pcm = await asyncio.wait_for(self.queue.get(), 0.2)
                except TimeoutError:
                    if time.monotonic() - self.last_audio > 2.0:
                        raise RuntimeError("microphone_stalled")
                    await self.dispatch(self.gate.tick(time.monotonic()))
                    continue
                if time.monotonic() - arrival > 0.5:
                    raise RuntimeError('detector_backlog')
                self.last_audio = arrival
                self.partial.extend(pcm)
                if len(self.partial) < BLOCK * 2:
                    continue
                block = bytes(self.partial[:BLOCK * 2])
                del self.partial[:BLOCK * 2]
                scores = await asyncio.get_running_loop().run_in_executor(
                    self.pool, self.models.feed, block, self.gate.mode in ('idle', 'busy'))
                await self.dispatch(self.gate.feed(block, *scores, time.monotonic()))
        except asyncio.CancelledError:
            raise
        except Exception:
            await self.callback('fault', 'detector_failed')

    async def close(self):
        self.closed = True
        self.job.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self.job
        self.gate.idle()
        self.partial.clear()
        while not self.queue.empty():
            self.queue.get_nowait()
        # FIFO executor fence: native inference finishes before state reset.
        await asyncio.get_running_loop().run_in_executor(self.pool, self.models.reset)
