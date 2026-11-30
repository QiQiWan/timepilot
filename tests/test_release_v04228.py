"""Integrated workbench, explicit model-use revisions and paired monitoring."""
import json
import sqlite3
from contextlib import closing
from datetime import timedelta,timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from test_release_v04227 import fixture
from generate_scale_data import START
from timepilot.data_foundation import partition_forecasts as pf, partition_training as pt, partition_model_results as pm, partitioned_views as pv
from timepilot.data_foundation.forecast_workbench import BusinessActualBatch, ModelUseChange, resolve_actuals, Metrics
from timepilot.data_foundation.contracts import TaskViewInput, FoundationError


def test_workbench_model_use_and_business_actuals(tmp_path):
    f,c,root,payload,j,first,path=fixture(tmp_path,n=401)
    slots=root+'/forecast-model-use';forecast=root+'/partition-forecasts'
    note='Reviewed model version for test use';change=dict(name='demand',expected_revision=0,model_job_id=j,model_sha256=payload['model_sha256'],note=note,confirm=True)
    assert c.get(slots).json()['items']==[]
    assert c.post(slots,json={**change,'confirm':False}).status_code==422
    assert c.post(slots,json={**change,'model_sha256':'0'*64}).status_code==422
    assert c.post(slots,json=change).json()['revision']==1
    assert c.post(slots,json=change).status_code==409
    assert c.post(slots,json={**change,'expected_revision':1}).json()['revision']==1
    assert c.get(slots.replace('/factory/','/other/')).json()['items']==[]
    assert c.post(slots.replace('/factory/','/other/'),json=change).status_code==404
    req=c.post(forecast,json=payload);assert req.status_code==202,req.text;jid=req.json()['job_id'];url=forecast+'/'+jid
    # A second genuinely fitted model from a different feature recipe, same
    # target/time semantics. No reopening of the original recipe's holdout.
    _,m=pm._load(f,'factory',j);model=json.loads(pm.download(f,'factory',j,'model'))
    _,source=pv._manifest(f,'factory',model['asset_id']);spec=TaskViewInput.model_validate(source['identity']['request']['specification']);spec=spec.model_copy(update={'features':spec.features[:1]})
    d=pv.create(f,'factory',pv.PartitionedViewInput(specification=spec,partition_rows=4000));train=pt.PartitionTraining(f)
    r=pt.PartitionTrainRequest(manifest_sha256=d['manifest_sha256'],features=[spec.features[0].name],train_before=(START+timedelta(minutes=12600)).isoformat(),final_from=(START+timedelta(minutes=16800)).isoformat(),confirm=True)
    j2=train.submit('factory',d['partitioned_view_id'],r)['job_id'];assert train.work_once();dev=train.get('factory',j2);assert dev['status']=='development_ready',dev
    train.confirm_final('factory',j2,pt.PartitionTrainFinal(development_sha256=dev['development_sha256'],confirm=True));assert train.work_once();assert train.get('factory',j2)['status']=='completed'
    m2=pm.manifest(f,'factory',j2)
    switch=c.post(slots,json={**change,'expected_revision':1,'model_job_id':j2,'model_sha256':m2['model_sha256']});assert switch.status_code==200,switch.text;assert switch.json()['revision']==2
    assert c.get(url).json()['request']['model_job_id']==j
    rollback=c.post(slots,json={**change,'expected_revision':2});assert rollback.status_code==200,rollback.text;assert rollback.json()['revision']==3
    h=c.get(slots+'/demand/history').json();assert [x['model_job_id'] for x in h['items']]==[j,j2,j] and [x['revision'] for x in h['items']]==[3,2,1]
    assert h['items'][1]['previous_model_job_id']==j and h['items'][0]['previous_model_job_id']==j2
    q=pf.PartitionForecasts(f);assert q.work_once();published=q.get('factory',jid);assert published['status']=='succeeded',published
    manifest=q.manifest('factory',jid);assert manifest['identity']['model_sha256']==payload['model_sha256']
    page=q.query('factory',jid,0,200);rows=page['items'];a=rows[:3];cutoff=(START+timedelta(minutes=first+1000)).isoformat()
    # Non-UTC equivalent target time must match the canonical UTC target.
    offset=timezone(timedelta(hours=8));items=[{'entity_id':r['entity_id'],'target_at':pf._clock(r['target_at']).astimezone(offset).isoformat(),'actual':r['prediction']+i+1,'available_at':cutoff} for i,r in enumerate(a)]
    data={'manifest_sha256':manifest['manifest_sha256'],'evaluation_as_of':cutoff,'source_reference':'Verified external monitoring batch','items':items,'confirm':False}
    ep=url+'/business-actuals';report=c.post(ep+'/preflight',json=data);assert report.status_code==200,report.text;assert report.json()['ready'] and report.json()['matched_rows']==3 and report.json()['writes_performed']==0
    assert q.query('factory',jid)['monitoring']['matched']==0
    unmatched={**data,'items':[items[0],{**items[1],'entity_id':'UNKNOWN'}],'confirm':True};assert c.post(ep+'/preflight',json=unmatched).json()['unmatched_rows']==1;assert c.post(ep,json=unmatched).status_code==422
    assert q.query('factory',jid)['monitoring']['matched']==0
    assert c.post(ep,json=data).status_code==422
    done=c.post(ep,json={**data,'confirm':True});assert done.status_code==200,done.text;assert done.json()['inserted']==3 and done.json()['monitoring']['mae']==pytest.approx(2)
    assert c.post(ep,json={**data,'confirm':True}).json()['inserted']==0
    conflict={**data,'items':[{**items[0],'actual':0}],'confirm':True};assert not c.post(ep+'/preflight',json=conflict).json()['ready'];assert c.post(ep,json=conflict).status_code==422
    # Complete prediction aggregation uses all 401 rows, not just page size.
    t=c.get(url+'/trend?bucket=day');assert t.status_code==200,t.text;t=t.json();assert t['summary']['rows']==401 and t['summary']['matched']==3 and t['summary']['mae']==pytest.approx(2)
    assert t['summary']['mean_actual']==pytest.approx(np.mean([i['actual'] for i in items]));assert t['summary']['mean_paired_prediction']==pytest.approx(np.mean([r['prediction'] for r in a]));assert sum(x['rows'] for x in t['items'])==401
    selected=c.get(url+'/trend',params={'entity':a[0]['entity_id'],'start':a[0]['target_at'],'end':(pf._clock(a[0]['target_at'])+timedelta(minutes=1)).isoformat(),'axis':'target','bucket':'day'}).json();assert selected['summary']['rows']==1 and selected['summary']['matched']==1 and selected['summary']['mae']==pytest.approx(1)
    assert c.get(url+'/trend?axis=untrusted').status_code==422
    final=c.get(root+'/partition-training/'+j+'/prediction-asset/trend?bucket=day');assert final.status_code==200,final.text;summary=final.json()['summary'];assert summary['rows']==m['rows'] and summary['matched']==m['rows'];assert summary['mae']==pytest.approx(m['evaluation']['final']['mae'])
    sums=c.get(url+'/trend',params={'axis':'target','bucket':'day','aggregation':'sum'});assert sums.status_code==200,sums.text
    summ=sums.json()['summary'];assert summ['sum_prediction']==pytest.approx(sum(float(r['prediction']) for p in manifest['parts'] for r in __import__('csv').DictReader(__import__('io').StringIO(c.get(url+f"/parts/{p['partition']}/data").text))))
    assert summ['sum_paired_prediction']==pytest.approx(summ['mean_paired_prediction']*summ['matched'])
    assert summ['sum_actual']==pytest.approx(summ['mean_actual']*summ['matched'])
    assert c.get(url+'/trend',params={'axis':'decision','aggregation':'sum'}).status_code==422
    assert c.get(url.replace('/factory/','/other/')+'/trend').status_code==404
    # Unified result directory uses the verified forecast manifest, not the
    # old bounded result-slice reader. Exact lookup supports older versions.
    entries=c.get(root+'/result-directory').json()['items'];assert any(x['kind']=='partition_forecast' and x['reference']==jid and x['version_ref']==manifest['manifest_sha256'] for x in entries)
    opts=c.get(root+'/result-options',params={'kind':'partition_forecast','reference':jid,'version_ref':manifest['manifest_sha256']});assert opts.status_code==200,opts.text;assert opts.json()['reader']=='partition_forecast_asset'
    assert c.get(root+'/result-options',params={'kind':'partition_forecast','reference':jid,'version_ref':'0'*64}).status_code==422
    assert c.get(root+'/partition-forecast-models/'+j).json()['model_sha256']==payload['model_sha256']
    assert c.get(root.replace('/factory/','/other/')+'/partition-forecast-models/'+j).status_code==404
    # Arrow endpoint recomputes the signed aggregate, rejects stale digests,
    # and requires actual native dependencies. This branch never substitutes CSV.
    params={'bucket':'day','expected_sha256':t['trend_sha256']}
    assert c.get(url+'/trend/arrow',params={**params,'expected_sha256':'0'*64}).status_code==409
    from timepilot.data_foundation.result_workbench import _native_dependencies
    try: _,pa,_=_native_dependencies()
    except FoundationError:
        blocked=c.get(url+'/trend/arrow',params=params);assert blocked.status_code==422 and 'Native result' in blocked.text
    else:
        arrow=c.get(url+'/trend/arrow',params=params);assert arrow.status_code==200,arrow.text;assert arrow.headers['X-Trend-SHA256']==t['trend_sha256'];assert pa.ipc.open_stream(arrow.content).read_all().to_pylist()==t['items']
    extra={**items[2],'entity_id':rows[3]['entity_id'],'target_at':rows[3]['target_at']};assert c.post(ep,json={**data,'items':[extra],'confirm':True}).status_code==200
    assert c.get(url+'/trend/arrow',params=params).status_code==409

    # Corruption is detected in version metadata, not silently loaded.
    with f.catalog._db() as db:db.execute("UPDATE df_forecast_model_use SET digest=? WHERE name='demand' AND revision=3",('0'*64,))
    assert c.get(slots).status_code==422


def test_ambiguous_business_origins_and_refined_keys(tmp_path):
    path=tmp_path/'index.sqlite';db=sqlite3.connect(path);db.execute('CREATE TABLE predictions(sample_id TEXT,entity_id TEXT,business_key TEXT,decision_at TEXT,target_at TEXT)');target='2025-01-03T00:00:00+00:00';first='2025-01-01T00:00:00+00:00';second='2025-01-02T00:00:00+00:00';db.executemany('INSERT INTO predictions VALUES(?,?,?,?,?)',[('a'*32,'X','A',first,target),('b'*32,'X','B',second,target)]);db.commit();db.close()
    catpath=tmp_path/'cat.sqlite';db=sqlite3.connect(catpath);db.execute('CREATE TABLE df_forecast_actuals(job_id TEXT,sample_id TEXT,actual REAL,available_at TEXT,source_reference TEXT)');db.commit();db.close()
    def conn(p):
        c=sqlite3.connect(p);c.row_factory=sqlite3.Row;return c
    queue=SimpleNamespace(_asset=lambda *_:(tmp_path,{'manifest_sha256':'c'*64}),_index=lambda *_:conn(path),catalog=SimpleNamespace(_db=lambda:conn(catpath)))
    item=dict(entity_id='X',target_at=target,actual=10,available_at=target);batch=dict(manifest_sha256='c'*64,evaluation_as_of='2025-01-04T00:00:00Z',source_reference='synthetic oracle',items=[item])
    report,resolved=resolve_actuals(queue,'p','j',BusinessActualBatch.model_validate(batch));assert not report['ready'] and report['ambiguous_rows']==1 and resolved==[]
    report,resolved=resolve_actuals(queue,'p','j',BusinessActualBatch.model_validate({**batch,'items':[{**item,'decision_at':first}]}));assert report['ready'] and resolved[0].sample_id=='a'*32
    report,resolved=resolve_actuals(queue,'p','j',BusinessActualBatch.model_validate({**batch,'items':[{**item,'business_key':'B'}]}));assert report['ready'] and resolved[0].sample_id=='b'*32
    report,_=resolve_actuals(queue,'p','j',BusinessActualBatch.model_validate({**batch,'items':[{**item,'decision_at':first},{**item,'business_key':'A'}]}));assert not report['ready']
    with pytest.raises(FoundationError,match='Duplicate'):resolve_actuals(queue,'p','j',BusinessActualBatch.model_validate({**batch,'items':[item,item]}))


def test_task_index_new_kinds(tmp_path):
    from test_release_v04220 import build_scale
    from timepilot.data_foundation.standardization_jobs import StandardizationJobs
    from timepilot.data_foundation.partition_jobs import PartitionJobs
    from timepilot.data_foundation.task_index import list_tasks
    f,s=build_scale(tmp_path,100);StandardizationJobs(f);queue=PartitionJobs(f)
    part=queue.submit('factory',pv.PartitionedViewInput(specification=s,partition_rows=100));
    with f.catalog._db() as db:
        db.execute('INSERT INTO df_standardization_jobs(job_id,project_id,owner_id,kind,status,phase,asset_id,version_id,request,request_sha256,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',('s','factory','local','preview','queued','queued','scale','v1','{}','test','2025-01-01','2025-01-01'))
        db.execute('INSERT INTO df_standardization_jobs(job_id,project_id,owner_id,kind,status,phase,asset_id,version_id,request,request_sha256,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',('other','other','local','preview','queued','queued','scale','v1','{}','test','2025-01-01','2025-01-01'))
    got=list_tasks(f,'factory');assert {r['kind'] for r in got['items']}=={'standardization','partition_compile'};assert got['total']==2;assert list_tasks(f,'other')['total']==1;assert list_tasks(f,'factory',0,1)['total']==2


def test_contracts_and_metric_boundaries():
    root=Path(__file__).resolve().parents[1]/'contracts'/'data_foundation'
    for name,cls in [('forecast_model_use',ModelUseChange),('forecast_business_actuals',BusinessActualBatch)]:assert json.loads((root/(name+'.schema.json')).read_text())==cls.model_json_schema()
    m=Metrics();m.add(100,None);m.add(2,1);assert m.result()['mean_prediction']==51 and m.result()['mean_paired_prediction']==2 and m.result()['mean_actual']==1
    n=Metrics();n.add(10,1e-320);assert n.result()['wape'] is None
