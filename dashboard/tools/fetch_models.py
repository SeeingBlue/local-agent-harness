"""Public download step only; gateway runtime never downloads assets."""
import argparse
import hashlib
import json
from pathlib import Path
import urllib.request


def main():
    p=argparse.ArgumentParser();p.add_argument('--directory',type=Path,default=Path('models'))
    p.add_argument('--speech',action='store_true',help='Also fetch V1 ASR/TTS assets')
    args=p.parse_args()
    for item in json.loads((Path(__file__).resolve().parents[1]/'models.lock.json').read_text()):
        if not args.speech and not item['path'].startswith('always/'):continue
        target=args.directory/item['path'];target.parent.mkdir(parents=True,exist_ok=True)
        if target.exists() and hashlib.file_digest(target.open('rb'),'sha256').hexdigest()==item['sha256']:
            print('verified',item['path']);continue
        partial=target.with_suffix(target.suffix+'.partial')
        try:
            with urllib.request.urlopen(item['url'],timeout=120) as response, partial.open('wb') as out:
                while chunk:=response.read(1024*1024):out.write(chunk)
            if hashlib.file_digest(partial.open('rb'),'sha256').hexdigest()!=item['sha256']:
                raise RuntimeError('model_checksum_mismatch: '+item['path'])
            partial.replace(target)
        finally:partial.unlink(missing_ok=True)
        print('downloaded and verified',item['path'])
if __name__=='__main__':main()
