# Train the “the agent” replacement locally

The shipping wake phrase is **Hey Jarvis**. There is no validated the agent model in this delivery. This pipeline builds a custom classifier using openWakeWord's frozen ONNX frontend, Kokoro positives, synthetic acoustic variation, adversarial phrases, and standard LibriSpeech negatives. It uses CPU only. The full corpus preparation/training and human validation were not run on this bench. The ONNX export and inference equivalence are tested on a small generated feature fixture; that is an implementation test, not wake accuracy evidence.

## Preparation — Bluse

Work outside the running dashboard. Use Python 3.12 and the supplied pinned environment. From the delivered `out/` directory:

```bash
python3.12 -m venv .venv-train
.venv-train/bin/pip install --no-deps -r requirements.txt
.venv-train/bin/python tools/check_environment.py
.venv-train/bin/python tools/fetch_models.py --directory models --speech
mkdir -p training/data training/runs
curl -fL --retry 3 https://www.openslr.org/resources/12/train-clean-100.tar.gz -o training/data/train-clean-100.tar.gz
curl -fL --retry 3 https://www.openslr.org/resources/12/dev-clean.tar.gz -o training/data/dev-clean.tar.gz
printf '%s\n' \
 '2a93770f6d5c6c964bc36631d331a522  training/data/train-clean-100.tar.gz' \
 '42e2234ba48799c1f50f24a7926300a1  training/data/dev-clean.tar.gz' | md5sum -c -
export PYTHONPATH="$PWD" OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
```

[LibriSpeech](https://www.openslr.org/12) supplies the standard speech negatives, with separate train/dev speakers. Its train-clean-100 archive is approximately 6.3 GB and dev-clean is 337 MB. The script checks the [publisher's archive checksums](https://www.openslr.org/resources/12/md5sum.txt), and records SHA-256 hashes for individual audio members. The publisher uses MD5 for accidental corruption detection; these are not signatures. Corpus audio is public offline training data, not audio captured by the agent. Archive members are read in memory, never extracted by these scripts.

## Feature generation and CPU fitting — Bluse

```bash
.venv-train/bin/python training/build_dataset.py \
  --models models --negative-tar training/data/train-clean-100.tar.gz \
  --variants 100 --max-negative-files 5000 --output training/runs/train.npz
.venv-train/bin/python training/build_dataset.py \
  --models models --negative-tar training/data/dev-clean.tar.gz \
  --validation --variants 25 --max-negative-files 1000 --output training/runs/validation.npz
.venv-train/bin/python training/train_mira.py \
  --train training/runs/train.npz --validation training/runs/validation.npz \
  --epochs 40 --output training/runs/mira.onnx
```

The dataset builder keeps synthetic waveforms in memory, writes embeddings and provenance, and checks archive splits. Train voices are `af_heart`, `af_bella`, `af_nicole`, `af_sarah`, `am_adam`, `am_michael`, `bf_emma`, `bm_george`; validation voices are `af_sky`, `bf_isabella`, `bm_lewis`. Phrases include “the agent”, “the agent!”, and “Hey the agent”, at speeds 0.8/1/1.2 with random gain, noise and synthetic room impulses. Near-miss negatives include mirror, Mia, Nina and ordinary commands. “Meera road” is deliberately an adversarial phrase; review that label if the operator wants *any* mention of the name to activate rather than addressed wake usage.

The classifier is a 16×96 embedding window → 64-unit ReLU → sigmoid MLP. Training balances negatives with resampled positives, exports ONNX opset 17, and asserts numerical agreement with CPU inference. `mira.json` reports the held-out feature confusion matrix and explicitly labels the model experimental. No GPU, TensorFlow, Colab, or external inference service is used. Full-run duration and peak RAM are unmeasured. The first 5,000 archive clips are a bounded starting corpus, not a representative negative distribution; expand and diversify after error review.

## Independent evaluation — Bluse and the operator

Do not tune against the final test set. Supply an existing, explicitly consented offline evaluation corpus of WAV/FLAC clips and a JSONL manifest; **the gateway never records it**. Example rows, relative to the manifest directory:

```jsonl
{"path":"positive/operator-01.wav","label":"positive","group":"operator-test"}
{"path":"negative/room-tv-01.wav","label":"negative","group":"room-test"}
```

```bash
.venv-train/bin/python training/evaluate_stream.py \
  --models models --wake-model training/runs/mira.onnx \
  --manifest training/data/test.jsonl --threshold 0.5 \
  --output training/runs/streaming-test.json
```

Use at least 200 wake utterances across distances, rooms, accents and microphone levels, plus at least 30 hours of unrelated speech, TV, music and room noise. Include “mirror”, “mere”, “Mia”, and assistant speech at intended playback levels. These are proposed promotion gates, not achieved results: ≥95% positive clip detection and ≤0.1 false activation/hour. Zero events in 30 hours gives a one-sided Poisson 95% upper bound of approximately 0.10/hour; correlated room noise still limits that estimate. Use continuous long negatives, not only isolated short clips. `evaluate_stream.py` counts events with a 2-second refractory period and reports that rate separately from positive clip recall. It reads local files, emits hashes and counts, and never uploads audio.

For continuous multi-hour production-like replay, use the same `Detectors.feed` cadence and retain state across file boundaries. The provided evaluator resets at each clip; splitting a continuous recording changes detector history and can bias the rate. Human positives are not available in this bench run, so no “the agent” accuracy claim is made.

After independent acceptance, **Bluse** copies `mira.onnx` into the private model directory and changes only:

```bash
export MIRA_WAKE_MODEL="$PWD/models/always/mira.onnx"
export MIRA_WAKE_PHRASE=the agent
```

Restart the gateway under the existing service manager. The browser receives the active phrase in `ready`, so the dashboard label follows the model. Threshold 0.5 is fixed by the current runtime configuration; if validation selects a different value, change `Config.wake_threshold` and rerun the tests and evaluation together. Do not rename the pretrained Jarvis model to the agent.
