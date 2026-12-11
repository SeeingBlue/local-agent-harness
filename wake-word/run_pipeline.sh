#!/bin/bash
set -e
cd ~/agent-dashboard
export PYTHONPATH="$PWD" OPENBLAS_NUM_THREADS=2 OMP_NUM_THREADS=2 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
curl -fL -C - --retry 5 https://www.openslr.org/resources/12/dev-clean.tar.gz -o training/data/dev-clean.tar.gz
curl -fL -C - --retry 5 https://www.openslr.org/resources/12/train-clean-100.tar.gz -o training/data/train-clean-100.tar.gz
echo DOWNLOADS-DONE
.venv-voice-v2/bin/python training/build_dataset.py --models models --negative-tar training/data/train-clean-100.tar.gz --variants 100 --max-negative-files 5000 --output training/runs/train.npz
echo TRAIN-DATA-DONE
.venv-voice-v2/bin/python training/build_dataset.py --models models --negative-tar training/data/dev-clean.tar.gz --validation --variants 25 --max-negative-files 1000 --output training/runs/validation.npz
echo VAL-DATA-DONE
.venv-voice-v2/bin/python training/train_mira.py --train training/runs/train.npz --validation training/runs/validation.npz --epochs 40 --output training/runs/mira.onnx
echo PIPELINE-DONE
