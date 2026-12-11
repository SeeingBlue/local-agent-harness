"""Kokoro positives / hard negatives and standard LibriSpeech negatives.
CPU only. Synthetic waveform is never written; only frozen audio embeddings.
Run with PYTHONPATH=. from out/. No training or downloads in the gateway.
"""
import argparse
import hashlib
import io
import json
import tarfile
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly, fftconvolve
from kokoro_onnx import Kokoro
from openwakeword.utils import AudioFeatures
from always_on import session

TRAIN_VOICES = ['af_heart','af_bella','af_nicole','af_sarah','am_adam','am_michael','bf_emma','bm_george']
VALID_VOICES = ['af_sky','bf_isabella','bm_lewis']
HARD = ['mirror','mere','Mia','Nina','near a','meera road','my radio','a miracle',
        'come here','hey Siri','hey Jarvis','look in the mirror','the meeting starts soon',
        'please check my calendar','there is more to do','turn on the light']
MD5 = {'train-clean-100.tar.gz':'2a93770f6d5c6c964bc36631d331a522',
       'dev-clean.tar.gz':'42e2234ba48799c1f50f24a7926300a1',
       'test-clean.tar.gz':'32fa31d27d2e1cad72775fee3f4849a9'}


def frontend(models):
    return AudioFeatures(melspec_model_path=str(models/'always/melspectrogram.onnx'),
                         embedding_model_path=str(models/'always/embedding_model.onnx'),
                         inference_framework='onnx', ncpu=1)


def windows(features,x,stride=5):
    """Use exactly the runtime's streaming frontend and 16 x 96 window."""
    features.reset()
    x=np.rint(np.clip(x,-1,1)*32767).astype(np.int16)
    x=np.pad(x,(0,(-len(x))%1280))
    for i in range(0,len(x),1280):
        features(x[i:i+1280])
        if i>=16000 and (i//1280)%stride==0:
            yield (i+1280)/16000,features.get_features(16)[0].copy()


def augment(x,rng):
    x=x*10**(rng.uniform(-12,2)/20)
    if rng.random()<.65:
        # Synthetic room impulse; no claim it covers the operator's actual room.
        n=int(rng.uniform(.03,.3)*16000)
        ir=rng.normal(0,1,n)*np.exp(-np.arange(n)/(n/5));ir[0]+=n*.03
        ir/=max(np.sum(np.abs(ir)),1e-6)
        x=fftconvolve(x,ir)[:len(x)]
        x/=max(np.max(np.abs(x)),1e-6)
        x*=rng.uniform(.15,.8)
    rms=np.sqrt(np.mean(x*x)+1e-12)
    x=x+rng.normal(0,rms/10**(rng.uniform(5,35)/20),len(x))
    return x.astype(np.float32)


def main():
    p=argparse.ArgumentParser();p.add_argument('--models',type=Path,required=True)
    p.add_argument('--negative-tar',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--validation',action='store_true');p.add_argument('--variants',type=int,default=100)
    p.add_argument('--max-negative-files',type=int,default=5000);p.add_argument('--seed',type=int,default=261210)
    args=p.parse_args();assert args.variants>0
    expected='dev-clean.tar.gz' if args.validation else 'train-clean-100.tar.gz'
    if args.negative_tar.name!=expected:raise ValueError(f'This split requires {expected}; never train on test-clean.')
    digest=hashlib.file_digest(args.negative_tar.open('rb'),'md5').hexdigest()
    if digest!=MD5[expected]:raise ValueError('LibriSpeech archive checksum mismatch')
    features=frontend(args.models);rng=np.random.default_rng(args.seed+int(args.validation))
    tts=Kokoro.from_session(session(args.models/'kokoro/kokoro-v1.0.onnx'),str(args.models/'kokoro/voices-v1.0.bin'))
    voices=VALID_VOICES if args.validation else TRAIN_VOICES
    X=[];Y=[];groups=[];sources=[]
    for voice in voices:
        for phrase in ['the agent.','the agent!','Hey the agent.']+HARD:
            for speed in [.8,1,1.2]:
                x,sr=tts.create(phrase,voice=voice,speed=speed,lang='en-us');assert sr==24000
                x=resample_poly(x,2,3)
                positive=phrase in ['the agent.','the agent!','Hey the agent.']
                for _ in range(args.variants if positive else max(1,args.variants//8)):
                    # Random alignment and acoustic augmentations; positive targets
                    # are windows 80–400 ms after the known synthetic phrase ends.
                    lead=int(rng.uniform(1.2,2.0)*16000)
                    audio=np.pad(augment(x,rng),(lead,8000))
                    end=(lead+len(x))/16000
                    for at,feat in windows(features,audio,stride=1 if positive else 5):
                        if positive and not end+.08<=at<=end+.4:continue
                        X.append(feat);Y.append(int(positive));groups.append(voice)
    with tarfile.open(args.negative_tar,'r:gz') as archive:
        for m in archive:
            if not m.isfile() or not m.name.endswith('.flac'):continue
            data=archive.extractfile(m).read();x,sr=sf.read(io.BytesIO(data),dtype='float32');assert sr==16000
            # All negative files in train/dev remain in their official split.
            # Review hard-negative labels if a recording actually contains the agent.
            for at,feat in windows(features,np.pad(x,(16000,8000))):
                X.append(feat);Y.append(0);groups.append(m.name.split('/')[-3])
            sources.append({'member':m.name,'sha256':hashlib.sha256(data).hexdigest()})
            if len(sources)>=args.max_negative_files:break
    args.output.parent.mkdir(parents=True,exist_ok=True)
    np.savez_compressed(args.output,X=np.asarray(X,dtype=np.float32),y=np.asarray(Y,dtype=np.int8),groups=np.asarray(groups))
    args.output.with_suffix('.json').write_text(json.dumps({'split':'validation' if args.validation else 'train',
      'seed':args.seed,'voices':voices,'variants':args.variants,'negative_archive_md5':digest,
      'archive':expected,'source_files':sources,'examples':len(Y),'positive_examples':sum(Y),
      'note':'Synthetic positives; no user mic audio collected.'},indent=2)+'\n')
    print('examples',len(Y),'positives',sum(Y),'standard negative files',len(sources))
if __name__=='__main__':main()
