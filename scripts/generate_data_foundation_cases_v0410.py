"""Deterministic, auditable multi-shape industrial CSV fixtures.

Synthetic values test data contracts and PIT joins, not model accuracy.
No external downloads or native DuckDB/Perspective dependencies.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE=datetime(2026,1,1,tzinfo=timezone.utc)


def at(day: int, hour=0):
    return (BASE+timedelta(days=day,hours=hour)).isoformat().replace('+00:00','Z')


def write(path:Path,rows):
    if not rows:raise ValueError('Empty fixture')
    with path.open('w',encoding='utf-8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    return {'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
            'rows':len(rows),'fields':list(rows[0])}


def build(output:Path):
    output.mkdir(parents=True,exist_ok=True)
    data={}
    def save(name,rows,shape,expected):
        doc=write(output/(name+'.csv'),rows)
        data[name]={**doc,'shapes':shape,'expected':expected}
    records=[]
    for i in range(120):
        dev=f'd{i%6:02d}'
        decision=3+i//6
        records.append({'order_id':f'wo{i:04d}','device_id':dev,
                'decision_at':at(decision,8),'known_at':at(decision-1,8),
                'temperature_c':str(20+(i%12)),'pressure_kpa':str(100+i%9),
                'defect_label':str(int(i%17==0)),
                'label_mature_at':at(decision+2,8)})
    save('orders',records,['table','label'],{'primary_key':['order_id'],
         'entity_namespace':'equipment','availability':'known_time','label_mature_at':'label_mature_at'})
    dim=[]
    for dev in range(6):
        dim.append({'revision_id':f'r{dev}a','device_id':f'd{dev:02d}',
               'known_at':at(0),'valid_from':at(0),'valid_to':at(15),
               'rated_kw':str(100+dev*10)})
        dim.append({'revision_id':f'r{dev}b','device_id':f'd{dev:02d}',
               'known_at':at(15),'valid_from':at(15),'valid_to':at(90),
               'rated_kw':str(120+dev*10)})
    save('device_dimension',dim,['entity'],{'join':'asof_valid','primary_key':['revision_id']})
    sensor=[]
    for i in range(600):
        sensor.append({'observation_id':f's{i:05d}','device_id':f'd{i%6:02d}',
             'event_time':at(2+i//72,i%24),'known_at':at(2+i//72,i%24),
             'vibration_mms':str(round(1.2+(i%14)*.2,2)),'temperature_c':str(24+i%12)})
    save('sensor_panel',sensor,['panel'],{'entity_key':'device_id','time':'event_time'})
    events=[]
    for i in range(22):
        event_day=2+i
        events.append({'event_id':f'e{i:03d}','device_id':f'd{i%6:02d}',
           'event_time':at(event_day),'known_at':at(event_day+(3 if i%5==0 else 0)),
           'event_type':'repair' if i%3 else 'inspection','intensity':'1'})
    save('maintenance_events',events,['event'],{'PIT':'known_at<=decision_at'})
    edges=[]
    for i in range(6):
        edges.append({'edge_id':f'edge{i}','src_id':f'd{i:02d}',
            'dst_id':f'd{(i+1)%6:02d}','relation_type':'upstream',
            'known_at':at(2),'valid_from':at(2),'valid_to':at(80)})
    save('topology_edges',edges,['edge'],{'directed':True,'temporal':True})
    external=[]
    for day in range(30):
        external.append({'forecast_id':f'weather-{day}', 'region_id':'factory-a',
            'valid_at':at(day+3),'known_at':at(day+1),
            'predicted_temp_c':str(15+day%9),'record_mode':'forecast'})
    save('external_forecast',external,['external'],{'record_mode':'forecast','known_at':'known_at'})
    hierarchy=[{'rel_id':f'h{i}','parent_id':'plant-a','child_id':f'line-{i}',
                'known_at':at(0)} for i in range(3)]
    save('hierarchy',hierarchy,['hierarchy'],{'parent':'parent_id','child':'child_id'})
    scenarios=[{'scenario_id':'what-if-stop-8h','entity_id':'d01','decision_at':at(12),
                'known_at':at(12),'duration_hours':'8','record_mode':'scenario'}]
    save('hypothetical_scenarios',scenarios,['external'],{'no_real_world_causal_claim':True})
    # Negative controls: separate files, never co-mingled with training input.
    save('negative_future_x',[{'sample_id':'future','decision_at':at(12),
         'known_at':at(13),'value':'99'}],['table'],{'should_reject':'future_x'})
    save('negative_duplicate_key',[{'record_id':'dupe','value':'1'},
         {'record_id':'dupe','value':'2'}],['table'],{'should_reject':'duplicate_primary_key'})
    save('negative_late_event',[{'event_id':'late','device_id':'d01','event_time':at(5),
         'known_at':at(15),'event_type':'repair'}],['event'],{'exclude_before':at(15)})
    manifest={'schema_version':'tp-fixtures-1.0','generator':'deterministic-v0410',
              'actual_training_performed':False,'assets':data,
              'note':'Synthetic contracts only; benchmark metrics are not model accuracy claims'}
    (output/'manifest.json').write_text(json.dumps(manifest,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
    return manifest


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',default='reports/v0410/synthetic_data')
    args=parser.parse_args()
    result=build(Path(args.out))
    print(json.dumps({'out':args.out,'assets':len(result['assets']),
                      'rows':sum(a['rows'] for a in result['assets'].values())},ensure_ascii=False))
