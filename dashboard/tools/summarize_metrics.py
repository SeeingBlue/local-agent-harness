"""Summarize content-free gateway JSONL. Does not contact a service.
Auto browser timings begin at endpoint receipt; include endpointing separately.
Acoustic speech-end -> first audible word needs the explicit acoustic CSV option.
"""
import argparse,csv,json,statistics
from collections import defaultdict


def report(values):
    values=sorted(values)
    if not values:return {'n':0,'status':'unmeasured'}
    # Linear interpolation, same definition as NumPy percentile's default.
    i=(len(values)-1)*.95;lo=int(i);hi=min(lo+1,len(values)-1)
    return {'n':len(values),'median_ms':statistics.median(values),'p95_ms':values[lo]+(values[hi]-values[lo])*(i-lo)}


def main():
    p=argparse.ArgumentParser();p.add_argument('jsonl');p.add_argument('--acoustic-csv')
    args=p.parse_args();turns=defaultdict(dict);client=[];smart=[];requests=defaultdict(int)
    with open(args.jsonl) as f:
        for line in f:
            e=json.loads(line);key=(e.get('turn_id'),e.get('epoch'));event=e['event']
            if 'elapsed_ms' in e:turns[key][event]=e['elapsed_ms']
            if event=='client_first_play':client.append(e['release_to_play_ms'])
            if event=='smart_turn':smart.append(e['inference_ms'])
            if event=='final_request':requests[key]+=1
    first=[t['first_pcm_sent']-t['capture_end'] for t in turns.values() if 'first_pcm_sent' in t and 'capture_end' in t]
    result={'capture_end_to_first_pcm':report(first),'client_release_or_endpoint_receipt_to_play':report(client),
            'smart_turn_compute':report(smart),'requests_per_turn':list(requests.values())}
    if args.acoustic_csv:
        with open(args.acoustic_csv) as f:
            acoustic=[float(r['first_audible_word_ms'])-float(r['speech_end_ms']) for r in csv.DictReader(f)]
        result['acoustic_speech_end_to_first_word']=report(acoustic)
        r=result['acoustic_speech_end_to_first_word']
        result['latency_target_pass']=len(acoustic)>=100 and r['median_ms']<=1500 and r['p95_ms']<=3000
    print(json.dumps(result,indent=2))
if __name__=='__main__':main()
