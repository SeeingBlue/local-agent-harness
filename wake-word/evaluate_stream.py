"""Evaluate existing labelled WAV/FLAC files with the actual streaming model.
JSONL rows: {path,label: positive|negative,group}. Audio is read, never recorded.
No data uploads; output has aggregates and file hashes, never transcript/audio.
"""
import argparse,hashlib,json,math
from pathlib import Path
import numpy as np
import soundfile as sf
from scipy.signal import resample_poly
from always_on import Detectors


def main():
    p=argparse.ArgumentParser();p.add_argument('--models',type=Path,required=True)
    p.add_argument('--wake-model',type=Path,required=True);p.add_argument('--manifest',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--threshold',type=float,default=.5)
    args=p.parse_args();model=Detectors(args.models/'always',args.wake_model)
    trials=[];seconds=0;false_events=0;positive=hits=0
    for line in args.manifest.read_text().splitlines():
        row=json.loads(line);path=(args.manifest.parent/row['path']).resolve()
        x,sr=sf.read(path,dtype='float32');x=x.mean(axis=1) if x.ndim==2 else x
        g=math.gcd(sr,16000);x=resample_poly(x,16000//g,sr//g)
        model.reset();events=0;cooldown=0;maximum=0
        padded=np.pad(x,(16000,16000));padded=np.pad(padded,(0,(-len(padded))%1280))
        for i in range(0,len(padded),1280):
            score,_=model.feed(np.rint(np.clip(padded[i:i+1280],-1,1)*32767).astype('<i2').tobytes())
            maximum=max(maximum,score)
            if score>=args.threshold and i/16000>=cooldown:events+=1;cooldown=i/16000+2
        if row['label']=='positive':positive+=1;hits+=events>0
        elif row['label']=='negative':seconds+=len(x)/16000;false_events+=events
        else:raise ValueError('invalid_label')
        trials.append({'sha256':hashlib.file_digest(path.open('rb'),'sha256').hexdigest(),
                       'label':row['label'],'group':row['group'],'seconds':len(x)/16000,'events':events,'max_score':maximum})
    report={'positive_hits':hits,'positive_clips':positive,'recall':hits/positive if positive else None,
     'negative_seconds':seconds,'false_events':false_events,'false_events_per_hour':false_events*3600/seconds if seconds else None,
     'zero_event_poisson_95_upper_per_hour':-math.log(.05)*3600/seconds if seconds and false_events==0 else None,
     'threshold':args.threshold,'trials':trials}
    args.output.write_text(json.dumps(report,indent=2)+'\n');print(json.dumps({k:v for k,v in report.items() if k!='trials'},indent=2))
if __name__=='__main__':main()
