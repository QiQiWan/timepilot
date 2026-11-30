"""Deterministic time-window/categorical and source-integrity fixtures for v0.41.2.

Only synthetic observations. Values are not empirical model performance.
"""
from __future__ import annotations
import argparse
import csv
import hashlib
import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path


def write_csv(path, records):
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('w',encoding='utf-8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(records[0]));writer.writeheader();writer.writerows(records)
    return {'rows':len(records),'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
            'bytes':path.stat().st_size}


def generate(output):
    root=Path(output)
    start=datetime(2026,1,1,tzinfo=timezone.utc)
    observations=[];devices=[];events=[]
    for dev in range(1,5):
        device_id=f'device-{dev:02d}'
        devices.append({'row_id':f'catalog-{dev:02d}','device_id':device_id,
            'valid_from':start.isoformat(), 'valid_to':(start+timedelta(days=365)).isoformat(),
            'known_at':(start-timedelta(days=3)).isoformat(),'rated_capacity':100+10*dev})
        for hour in range(96):
            at=start+timedelta(hours=hour)
            known=at+timedelta(minutes=2)
            decision=at+timedelta(minutes=5)
            shift=['A','B','C'][((hour//8)+dev)%3]
            temp=round(35+dev*1.8+5*math.sin(hour/9)+.05*hour,4)
            next_temp=round(35+dev*1.8+5*math.sin((hour+1)/9)+.05*(hour+1),4)
            observations.append({'record_id':f'{device_id}-{hour:04d}',
                'device_id':device_id,'event_time':at.isoformat(),
                'decision_at':decision.isoformat(),'known_at':known.isoformat(),
                'temperature':temp,'load':round(45+dev*3+7*math.cos(hour/7),4),
                'shift':shift,'target_next_temp':next_temp,
                'label_mature_at':(at+timedelta(hours=1,minutes=5)).isoformat()})
            if hour in (15,50,75):
                events.append({'event_id':f'maint-{dev}-{hour}','device_id':device_id,
                    'event_time':at.isoformat(),
                    'known_at':(at+timedelta(minutes=10)).isoformat(),
                    'event_kind':'maintenance'})
    files={}
    files['device_observations.csv']=write_csv(root/'device_observations.csv',observations)
    files['device_dimension.csv']=write_csv(root/'device_dimension.csv',devices)
    files['maintenance_events.csv']=write_csv(root/'maintenance_events.csv',events)
    bad=[dict(x) for x in observations[:8]]
    bad[1]['known_at']=(start+timedelta(days=5)).isoformat()
    files['negative_future_publication.csv']=write_csv(root/'negative_future_publication.csv',bad)
    duplicates=[dict(x) for x in observations[:8]]
    duplicates[2]['record_id']=duplicates[1]['record_id']
    files['negative_duplicate_identity.csv']=write_csv(root/'negative_duplicate_identity.csv',duplicates)
    manifest={'kind':'synthetic_not_empirical','seed':'deterministic_sine-v1',
        'note':'Truth is a deterministic future sensor value, not a fitted prediction',
        'files':files}
    (root/'MANIFEST.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return manifest


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args();print(json.dumps(generate(args.out),ensure_ascii=False,indent=2))

if __name__=='__main__':main()
