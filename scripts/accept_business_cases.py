"""Repeatable synthetic business fixtures and real application sequence acceptance.

Sales, procurement price, intermittent demand and device temperature use the actual HTTP app and
legacy import pipeline. Device classification is covered separately by
standardized model/frozen-inference tests (explicit native catalog test double).
No real-business efficacy, independent source or production approval is claimed.
"""
from __future__ import annotations
import argparse
import csv
import hashlib
import json
import math
import tempfile
from datetime import datetime,timedelta,timezone
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT/'src'),str(ROOT/'scripts')]
from accept_model_deployment import application
from accept_industrial_scale import write_json

CASES={
 'vehicle_sales':{'steps':96,'cadence':'month_start','period':12,'context':24,'origins':[60,72,84],'horizons':[1,3,6],'unit':'vehicle','delay_seconds':86400},
 'material_price':{'steps':115,'cadence':'fixed_seconds','period':7,'context':14,'origins':[60,80,100],'horizons':[1,3,7],'unit':'CNY/pc','delay_seconds':7200},
 'work_order_demand':{'steps':115,'cadence':'fixed_seconds','period':7,'context':14,'origins':[60,80,100],'horizons':[1,3,7],'unit':'pc','delay_seconds':7200},
 'equipment_temperature':{'steps':168,'cadence':'fixed_seconds','step_seconds':3600,'period':24,'context':24,'origins':[96,120,144],'horizons':[1,6,12],'unit':'degC','delay_seconds':600},
}


def instant(name,i):
    if name=='vehicle_sales':return datetime(2018+i//12,i%12+1,1,tzinfo=timezone.utc)
    return datetime(2025,1,1,tzinfo=timezone.utc)+timedelta(seconds=i*CASES[name].get('step_seconds',86400))


def value(name,e,i):
    if name=='vehicle_sales':return 500+200*e+8*i+35*(i%12)+(120 if i%12==10 else 0)
    if name=='material_price':return round(12+3*e+.02*i+.25*(i%7)+(1.5 if 75<=i<85 else 0),4)
    if name=='work_order_demand':return 0 if (i+e)%7 not in (1,4,5) else 20+5*e+i%11
    if name=='equipment_temperature':return round(25+4*e+5*math.sin(2*math.pi*i/24)+.025*i+(5 if i>=120 else 0),4)
    raise ValueError('Unknown business fixture')


def generate(out):
    out.mkdir(parents=True,exist_ok=True);manifest={'schema_version':'tp-synthetic-business-1','provenance':'deterministic formula data; all business names and values synthetic','cases':{}}
    for name,cfg in CASES.items():
        path=out/(name+'.csv')
        entity_column,target_column={'vehicle_sales':('vehicle_model_id','sales_qty'), 'material_price':('material_id','unit_price'), 'work_order_demand':('material_id','demand_qty'), 'equipment_temperature':('equipment_id','temperature_c')}[name]
        fields=['Time',entity_column,target_column,'available_at','source_name']
        if name=='vehicle_sales':fields+=['\u8f66\u578b','\u884c\u7c7b\u578b']
        with path.open('w',encoding='utf-8',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=fields);writer.writeheader()
            for e in range(2):
                for i in range(cfg['steps']):
                    t=instant(name,i);row={'Time':t.isoformat(),entity_column:f'{e+1:04}',target_column:value(name,e,i),'available_at':(t+timedelta(seconds=cfg['delay_seconds'])).isoformat(),'source_name':name}
                    if name=='vehicle_sales':row.update({'\u8f66\u578b':f'Model-{e+1}-'+('old' if i<48 else 'renamed'),'\u884c\u7c7b\u578b':'detail'})
                    writer.writerow(row)
            if name=='vehicle_sales':
                for i in range(cfg['steps']):
                    t=instant(name,i);writer.writerow({'Time':t.isoformat(),entity_column:'TOTAL',target_column:sum(value(name,e,i) for e in range(2)),'available_at':(t+timedelta(seconds=cfg['delay_seconds'])).isoformat(),'source_name':name,'\u8f66\u578b':'Total','\u884c\u7c7b\u578b':'total'})
        manifest['cases'][name]={**cfg,'file':path.name,'rows':2*cfg['steps'],'input_rows':(3 if name=='vehicle_sales' else 2)*cfg['steps'],'excluded_subtotals':cfg['steps'] if name=='vehicle_sales' else 0,'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'fields':fields,'target_column':target_column,'entity_column':entity_column,'target_business_meaning':name,'expected_zero_rows':sum(value(name,e,i)==0 for e in range(2) for i in range(cfg['steps']))}
    # Device labels are separate fixtures for the SCDC test. Timestamp and
    # outcome maturity are empty only on new missing-target records.
    path=out/'equipment_failure.csv';newpath=out/'equipment_failure_inference.csv'
    start=datetime(2026,1,1,tzinfo=timezone.utc)
    def equipment(i,missing):
        event=start+timedelta(hours=3*i)
        return dict(source_record_id=f'{i:05}',source_system='MES',equipment_id=f'E{i%3}',event_at=event.isoformat(),quality_label='' if missing else str(int(i%7>=4)),label_mature_at='' if missing else (event+timedelta(hours=2)).isoformat(),published_at=(event+timedelta(minutes=10)).isoformat(),ingested_at=(event+timedelta(minutes=20)).isoformat(),temperature_c=f'{20+i%7:.4f}')
    for p,n in [(path,144),(newpath,160)]:
        with p.open('w',encoding='utf-8',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=list(equipment(0,False)));writer.writeheader();writer.writerows(equipment(i,i>=144) for i in range(n))
    manifest['cases']['equipment_failure']={'files':[{'file':p.name,'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'rows':n} for p,n in [(path,144),(newpath,160)]],'unlabelled_rows':16,'entities':3,'target_column':'quality_label','target_business_meaning':'synthetic failure label','scope':'SCDC frozen classifier fixture; native publication is tested separately'}
    write_json(out/'MANIFEST.json',manifest);return manifest


def checked(response,code=200):
    if response.status_code!=code:raise AssertionError(f'HTTP {response.status_code} != {code}: {response.text[:800]}')
    return response.json()


def run_case(client,fixture,name,cfg):
    from timepilot.data_assets import asset_id_for
    from timepilot.smart_import import CSV_COLUMNS
    from timepilot.data_foundation.contracts import AssetSemantic,FieldRule
    from timepilot.data_foundation.sequence_forecast import SequenceRequest
    file=fixture/cfg['file'];assert hashlib.sha256(file.read_bytes()).hexdigest()==cfg['sha256']
    pid=checked(client.post('/api/v1/projects',json={'name':'Synthetic '+name}),201)['id'];project='/api/v1/projects/'+pid;base=project+'/data-foundation'
    upload=checked(client.post(project+'/imports',files=[('files',(file.name,file.read_bytes(),'text/csv'))]),201);iid=upload['import_id']
    candidates=checked(client.get(project+'/imports/'+iid))['candidates'];assert len(candidates)==1 and candidates[0]['kind']=='ordinary_timeseries',candidates
    raw=checked(client.post('/api/v1/smart-import/imports/'+iid+'/transform',json={'candidate_ids':[candidates[0]['candidate_id']],'field_mapping':{'series_id':cfg['entity_column'],'timestamp':'Time','target':cfg['target_column'],'available_at':'available_at','source_name':'source_name'},'canonical_entity_identity':True}),201)
    aid=asset_id_for(iid);vid=raw['version_id'];source='series:'+aid
    assert raw['counts']['output_rows']==cfg['rows']
    assert raw['series_count']==2
    checked(client.post(project+'/assets',json={'asset_id':aid,'version_id':vid}),201)
    path='/assets/'+source+'/versions/'+vid
    inspect=checked(client.get(base+path+'/inspect'));assert inspect['row_count']==cfg['rows'] and inspect['source_sha256']==raw['sha256']
    transformed=checked(client.get('/api/v1/smart-import/imports/'+iid+'/versions/'+vid+'/preview?limit=500'))['rows'];assert len(transformed)==cfg['rows']
    entities=sorted({x['series_id'] for x in transformed});assert len(entities)==2
    # Resolve opaque imported series IDs using full oracle trajectories; no
    # assumption that hashed identity ordering equals original entity order.
    def dt(x):return datetime.fromisoformat(x.replace('Z','+00:00'))
    entity_map={}
    for key in entities:
        rows=sorted((r for r in transformed if r['series_id']==key),key=lambda r:r['timestamp'])
        assert len(rows)==cfg['steps']
        matched=[e for e in range(2) if all(float(r['target'])==value(name,e,i) for i,r in enumerate(rows))]
        assert len(matched)==1
        entity_map[key]=matched[0]
        assert all(dt(r['timestamp'])==instant(name,i) and dt(r['available_at'])==instant(name,i)+timedelta(seconds=cfg['delay_seconds']) for i,r in enumerate(rows))
    assert set(entity_map.values())=={0,1}
    if name=='vehicle_sales':
        assert all(r['record_role']=='detail' for r in transformed)
        assert {r['vehicle'] for r in transformed}=={'Model-1-old','Model-1-renamed','Model-2-old','Model-2-renamed'}
    sem=AssetSemantic(asset_id=source,version_id=vid,shapes=['panel'],grain='one synthetic entity observation per cadence',record_mode='actual',primary_key=['series_id','timestamp'],entity_key='series_id',entity_namespace='synthetic.'+name,fields=[FieldRule(source_column=n,status='confirmed',physical_type='float' if n=='target' else 'string',semantic_type='label' if n=='target' else 'identifier' if n in ('series_id','entity_id') else 'time' if n in ('timestamp','available_at') else 'measurement',availability_role='postfact' if n=='target' else 'unspecified',unit=cfg['unit'] if n=='target' else None) for n in CSV_COLUMNS],event_time='timestamp',known_at='available_at',label_mature_at='available_at',time_zone='UTC',availability='known_time',confirmed=True,review_note='Synthetic known observation and maturity clocks')
    sig=checked(client.post(base+'/semantics',json=sem.model_dump(mode='json')),201)['semantic_sha256']
    req=SequenceRequest(semantic_sha256=sig,target='target',entities=entities,history_start_at=instant(name,0).isoformat(),origins=[instant(name,i).isoformat() for i in cfg['origins']],cadence=cfg['cadence'],step_seconds=None if cfg['cadence']=='month_start' else cfg.get('step_seconds',86400),decision_delay_seconds=cfg['delay_seconds'],context_steps=cfg['context'],horizons=cfg['horizons'],seasonal_period=cfg['period'],models=['last_value','seasonal_naive','multioutput_ridge']+(['croston_sba'] if name=='work_order_demand' else []),mode='development_backtest',evaluation_as_of=(instant(name,cfg['steps']-1)+timedelta(days=2)).isoformat(),confirm_development_only=True)
    result=checked(client.post(base+path+'/sequence-forecast?persist=true',json=req.model_dump(mode='json')))
    forecasts=result['forecasts'];expected=2*len(req.origins)*len(req.horizons)*len(req.models);assert len(forecasts)==expected
    positions={instant(name,i):i for i in cfg['origins']}
    for r in forecasts:
        j=positions[dt(r['origin_at'])];e=entity_map[r['entity']];h=r['horizon']
        assert dt(r['target_at'])==instant(name,j+h) and r['actual']==value(name,e,j+h)
        if r['model']=='last_value':assert r['prediction']==value(name,e,j)
        elif r['model']=='seasonal_naive':assert r['prediction']==value(name,e,j-cfg['period']+1+(h-1)%cfg['period'])
        assert all(dt(v['available_at'])<=dt(r['decision_at']) for v in r['context'])
    for total in result['panel_totals']:
        selected=[r for r in forecasts if (r['model'],r['origin_at'],r['horizon'])==(total['model'],total['origin_at'],total['horizon'])]
        assert len(selected)==2 and total['matched']==2 and total['entity_count']==2
        assert math.isclose(total['prediction_sum'],sum(r['prediction'] for r in selected),rel_tol=1e-12,abs_tol=1e-12)
        assert total['actual_sum']==sum(r['actual'] for r in selected)
    for m in result['metrics']:
        errors=[r['prediction']-r['actual'] for r in forecasts if r['model']==m['model'] and r['horizon']==m['horizon']]
        assert math.isclose(m['mae'],sum(map(abs,errors))/len(errors),rel_tol=1e-9,abs_tol=1e-9)
    select={'kind':'sequence','reference':result['result_sha256'],'expected_evidence_sha256':result['result_sha256']}
    page=checked(client.post(base+'/result-slice?limit=200',json=select));assert len(page['items'])==expected
    select['expected_slice_sha256']=page['manifest']['slice_sha256'];report=checked(client.post(base+'/result-slice/report',json=select));assert report['groups']==page['groups']
    output=client.post(base+'/result-slice/csv',json=select);assert output.status_code==200 and len(list(csv.DictReader(output.text.splitlines())))==expected
    future=SequenceRequest.model_validate({**req.model_dump(mode='json'),'origins':[instant(name,cfg['steps']-1).isoformat()],'models':['multioutput_ridge'],'mode':'future_inference','evaluation_as_of':None,'confirm_development_only':False})
    inference=checked(client.post(base+path+'/sequence-forecast?persist=true',json=future.model_dump(mode='json')))
    assert len(inference['forecasts'])==6 and not inference['metrics'] and all(r['actual_sum'] is None and r['matched']==0 for r in inference['panel_totals']) and all(r.get('actual') is None and dt(r['target_at'])>instant(name,cfg['steps']-1) for r in inference['forecasts'])
    return {'status':'passed','scope':'actual application HTTP smart import/semantic/sequence computation/results; no catalog/model mock','rows':cfg['rows'],'input_rows':cfg['input_rows'],'excluded_subtotals':cfg['excluded_subtotals'],'entity_column':cfg['entity_column'],'target_column':cfg['target_column'],'entities':2,'backtest_predictions':expected,'panel_total_cohorts':len(result['panel_totals']),'future_predictions_without_target_rows':6,'fit_count':len(result['fits']),'source_sha256':raw['sha256'],'result_sha256':result['result_sha256'],'slice_sha256':select['expected_slice_sha256'],'development_metrics':result['metrics'],'panel_totals':result['panel_totals'],'unit':cfg['unit'],'zero_actual_rows':cfg['expected_zero_rows']}


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--out',type=Path,required=True);parser.add_argument('--fixtures',type=Path,required=True);parser.add_argument('--generate-only',action='store_true');args=parser.parse_args()
    manifest=generate(args.fixtures)
    if args.generate_only:return 0
    result={'schema_version':'tp-synthetic-business-acceptance-1','provenance':'synthetic; no business effectiveness or production readiness claim','cases':{},'status':'in_progress'};write_json(args.out,result)
    with tempfile.TemporaryDirectory(prefix='tp-business-http-') as home:
        with application(Path(home)) as client:
            for name in CASES:
                try:stage=run_case(client,args.fixtures,name,manifest['cases'][name])
                except Exception as exc:stage={'status':'failed','reason':type(exc).__name__+': '+str(exc)[:1500]}
                result['cases'][name]=stage;write_json(args.out,result);print(name,stage['status'],stage.get('reason',''),flush=True)
    result['status']='failed' if any(x['status']!='passed' for x in result['cases'].values()) else 'passed';result['remaining_device_gate']='run test_standard_inference_scale.py, with explicit native publication test double; not included in HTTP pass';write_json(args.out,result);return 1 if result['status']=='failed' else 0

if __name__=='__main__':raise SystemExit(main())
