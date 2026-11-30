"""Actual signed source to pinned forecasts, worker schedule, recovery and monitoring."""
import csv, io, json
from datetime import timedelta
from fastapi import FastAPI
from fastapi.testclient import TestClient
import numpy as np
import pytest
from timepilot.data_foundation import partition_training as pt, partitioned_views as pv, partition_model_results as pm, partition_forecasts as pf
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import FeatureRule, FoundationError
from timepilot.data_foundation.service import hash_file
from test_release_v04220 import build_scale
from generate_scale_data import START, stable_row, FIELDS
from accept_industrial_scale import ScaleSource


def fixture(tmp_path, n=401, history=False, shifted=False, multi=False):
    f,s=build_scale(tmp_path,21000)
    if shifted:
        from timepilot.data_foundation.contracts import DatasetBundleInput
        old=f.bundle('factory',s.bundle_id);b=old['assets'][0];sem,_,_=f.semantic('factory',b['asset_id'],b['version_id'],b['semantic_sha256'])
        sig=f.register_semantic('factory',sem.model_copy(update={'record_mode':'observed'}))['semantic_sha256']
        new=f.create_bundle('factory',DatasetBundleInput.model_validate({'name':'Shifted observations','assets':[{**b,'semantic_sha256':sig}],'relations':[],'confirm':True}))
        s=s.model_copy(update={'bundle_id':new['bundle_id']})
    features=s.features
    if multi:
        from timepilot.data_foundation.contracts import AssetSemantic, FieldRule, AssetBinding, DatasetBundleInput, RelationRule
        dim=tmp_path/'dim.csv';cols=['dim_id','device_id','valid_from','valid_to','known_at','capacity'];clock=lambda i:(START+timedelta(minutes=i)).isoformat()
        devices=sorted({stable_row(i)['device_id'] for i in range(64)})
        with dim.open('w',newline='') as stream:
            w=csv.DictWriter(stream,fieldnames=cols);w.writeheader()
            for k,device in enumerate(devices):
                for v,(a,b) in enumerate(((-100,21500),(21500,23000),(23000,2000000))):
                    w.writerow(dict(dim_id=f'{device}-{v}',device_id=device,valid_from=clock(a),valid_to=clock(b),known_at=clock(a if v!=2 else a+500),capacity=100+k+100*v))
        adapter=ScaleSource(dim,'dim',cols,len(devices)*3,hash_file(dim));old=f.platform._physical
        f.platform._physical=lambda pid,aid,ver,adapter=adapter,old=old:adapter._physical(pid,aid,ver) if aid=='dim' else old(pid,aid,ver)
        sem=AssetSemantic(asset_id='dim',version_id='v1',shapes=['entity'],grain='effective device capacity',fields=[FieldRule(source_column=k,status='confirmed',semantic_type='time' if k in ('valid_from','valid_to','known_at') else 'measurement' if k=='capacity' else 'identifier',physical_type='float' if k=='capacity' else 'string',nullable=False) for k in cols],primary_key=['dim_id'],entity_key='device_id',entity_namespace='synthetic_device',known_at='known_at',valid_from='valid_from',valid_to='valid_to',time_zone='UTC',availability='known_time',confirmed=True,review_note='Synthetic effective dimension')
        sig=f.register_semantic('factory',sem)['semantic_sha256'];b=f.bundle('factory',s.bundle_id)
        d=f.create_bundle('factory',DatasetBundleInput.model_validate({'name':'Multi-source forecast','assets':[*b['assets'],AssetBinding(alias='dim',asset_id='dim',version_id='v1',semantic_sha256=sig).model_dump(mode='json')],'relations':[RelationRule(name='device_dim',left_alias='source',right_alias='dim',left_key='device_id',right_key='device_id',cardinality='many_to_one',temporal_join='asof_valid').model_dump(mode='json')],'confirm':True}))
        s=s.model_copy(update={'bundle_id':d['bundle_id']});features=[*features,FeatureRule(name='capacity_x',source_alias='dim',operation='dimension_lookup',relation='device_dim',column='capacity')]
    if history:features=features+[FeatureRule(name='past_x',source_alias='source',operation='history_last',column='temperature_c',lookback_seconds=64*60)]
    s=s.model_copy(update={'training_cutoff':stable_row(20999)['label_mature_at'],'target_at':None if shifted else 'decision_at','forecast_horizon_seconds':3840 if shifted else None,'features':features})
    d=pv.create(f,'factory',pv.PartitionedViewInput(specification=s,partition_rows=3000))
    req=pt.PartitionTrainRequest(manifest_sha256=d['manifest_sha256'],features=[x.name for x in features],train_before=(START+timedelta(minutes=12600)).isoformat(),final_from=(START+timedelta(minutes=16800)).isoformat(),mode='auto',confirm=True)
    q=pt.PartitionTraining(f);j=q.submit('factory',d['partitioned_view_id'],req)['job_id'];assert q.work_once();dev=q.get('factory',j);assert dev['status']=='development_ready',dev
    q.confirm_final('factory',j,pt.PartitionTrainFinal(development_sha256=dev['development_sha256'],confirm=True));assert q.work_once();assert q.get('factory',j)['status']=='completed'
    m=pm.manifest(f,'factory',j);old=f.platform._physical
    first=22000;path=tmp_path/'next.csv'
    with path.open('w',newline='') as stream:
        w=csv.DictWriter(stream,fieldnames=FIELDS);w.writeheader()
        for i in range(first-64 if history else first,first+n):
            r=stable_row(i)
            if i>=first:r.update(produced_units='',label_mature_at='')
            w.writerow(r)
    adapter=ScaleSource(path,'next',list(FIELDS),n+(64 if history else 0),hash_file(path))
    f.platform._physical=lambda pid,aid,ver,adapter=adapter,old=old:adapter._physical(pid,aid,ver) if aid=='next' else old(pid,aid,ver)
    a=FastAPI();a.include_router(create_data_foundation_router(f));c=TestClient(a);root='/api/v1/projects/factory/data-foundation'
    review=c.post(root+'/partition-forecast-models/'+j+'/review-source',json={'asset_id':'next','version_id':'v1','review_note':'Independent future raw source version','confirm':True});assert review.status_code==201,review.text
    b=review.json();clock=lambda i:(START+timedelta(minutes=i)).isoformat()
    payload=dict(model_job_id=j,model_sha256=m['model_sha256'],bundle_id=b['bundle_id'],replacement_reviews=b['replacement_reviews'],decision_from=clock(first),decision_before=clock(first+n),as_of=clock(first+n),partition_rows=100,confirm=True)
    return f,c,root,payload,j,first,path


def test_end_to_end(tmp_path,monkeypatch):
    f,c,root,payload,j,first,path=fixture(tmp_path,history=True)
    models=c.get(root+'/partition-forecast-models').json()['items'];assert models[0]['model_job_id']==j and models[0]['has_target_clock']
    endpoint=root+'/partition-forecasts';queue=pf.PartitionForecasts(f)
    assert c.post(endpoint,json={**payload,'model_sha256':'0'*64}).status_code==422
    preview=c.post(endpoint+'/preflight',json={**payload,'confirm':False});assert preview.status_code==200,preview.text;assert preview.json()['selected_rows']==401 and preview.json()['writes_performed']==0
    assert c.get(endpoint).json()['items']==[]
    r=c.post(endpoint,json=payload);assert r.status_code==202,r.text;jid=r.json()['job_id'];url=endpoint+'/'+jid
    assert c.post(endpoint,json=payload).json()['job_id']==jid
    assert c.get(url+'/manifest').status_code==422 and c.get(url.replace('/factory/','/other/')).status_code==404
    # Actual publish-before-receipt crash; replay must verify and reuse asset.
    real=pf._compile
    class Crash(BaseException):pass
    def crash(*a,**kw):real(*a,**kw);raise Crash()
    monkeypatch.setattr(pf,'_compile',crash)
    with pytest.raises(Crash):queue.work_once()
    assert queue.get('factory',jid)['status']=='running' and c.get(url+'/manifest').status_code==422
    monkeypatch.setattr(pf,'_compile',real);assert queue.work_once();state=queue.get('factory',jid);assert state['status']=='succeeded',state
    d=c.get(url+'/manifest').json();assert d['rows']==401 and len(d['parts'])==5
    rows=[];links=[]
    for part in d['parts']:
        p=part['partition'];r=c.get(url+f'/parts/{p}/data');assert r.status_code==200 and __import__('hashlib').sha256(r.content).hexdigest()==part['sha256'];rows.extend(csv.DictReader(io.StringIO(r.text)))
        l=c.get(url+f'/parts/{p}/lineage');assert l.status_code==200;links.extend(l.json())
    model=json.loads(pm.download(f,'factory',j,'model'));x=np.array([[float(stable_row(i)['temperature_c']),float(stable_row(i)['load_kw']),float(stable_row(i-64)['temperature_c'])] for i in range(first,first+401)])
    # All history uses actual previous same-device source rows, including prior partition.
    np.testing.assert_allclose([float(r['prediction']) for r in rows],pm.predict(model,x),rtol=1e-12)
    assert all(r['sample_id']==l['sample_id'] for r,l in zip(rows,links)) and 'actual' not in rows[0]
    assert any(s['source_row']==101 for s in links[100]['source_rows'] if s['alias']=='source')
    assert any(x['kind']=='partition_forecast' and x['task_id']==jid for x in c.get(root+'/task-index').json()['items'])
    q=c.get(url+'/query').json();assert q['monitoring']['pending']==401
    selected=rows[:3];items=[{'sample_id':r['sample_id'],'actual':float(r['prediction'])+i+1,'available_at':(START+timedelta(minutes=first+1000)).isoformat()} for i,r in enumerate(selected)]
    actual=dict(manifest_sha256=d['manifest_sha256'],evaluation_as_of=(START+timedelta(minutes=first+1100)).isoformat(),source_reference='Signed business source reference',items=items,confirm=True)
    assert c.post(url+'/actuals',json={**actual,'items':[items[0],{**items[1],'sample_id':'0'*32}]}).status_code==422
    assert c.get(url+'/query').json()['monitoring']['matched']==0
    r=c.post(url+'/actuals',json=actual);assert r.status_code==200,r.text;assert r.json()['inserted']==3 and r.json()['monitoring']['mae']==pytest.approx(2)
    assert c.post(url+'/actuals',json=actual).json()['inserted']==0
    assert c.post(url+'/actuals',json={**actual,'items':[{**items[0],'actual':99}]}).status_code==422
    assert c.post(url+'/actuals',json={**actual,'items':[{**items[0],'available_at':START.isoformat()}]}).status_code==422
    assert c.get(url+'/manifest').json()==d
    assert c.get(url+'/query').json()['items'][0]['actual']==items[0]['actual']
    # Future one-shot schedule does not run early; cancellation supported.
    future={**payload,'run_at':'2099-01-01T00:00:00Z'};r=c.post(endpoint,json=future);assert r.status_code==202,r.text
    futureurl=endpoint+'/'+r.json()['job_id'];assert not queue.work_once();assert c.post(futureurl+'/cancel').json()['status']=='cancelled'
    # Overlap and changed source fail closed.
    bad=c.post(endpoint,json={**payload,'decision_from':START.isoformat()}).json()['job_id'];assert queue.work_once();assert 'overlaps' in queue.get('factory',bad)['error']
    p=pf._root(f,'factory')/jid/'00001.csv';p.write_bytes(p.read_bytes()+b'\n');assert c.get(url+'/manifest').status_code==422


def test_fixed_horizon_and_schedule_due(tmp_path,monkeypatch):
    f,c,root,payload,j,first,path=fixture(tmp_path,n=301,shifted=True)
    queue=pf.PartitionForecasts(f);endpoint=root+'/partition-forecasts'
    now=pf.utcnow();due='2099-01-01T00:00:00+00:00';r=c.post(endpoint,json={**payload,'run_at':due});assert r.status_code==202,r.text
    jid=r.json()['job_id'];url=endpoint+'/'+jid;assert not queue.work_once()
    monkeypatch.setattr(pf,'utcnow',lambda:due);assert queue.work_once();state=queue.get('factory',jid);assert state['status']=='succeeded',state
    d=c.get(url+'/manifest').json();assert d['rows']==301
    rows=[]
    for p in d['parts']:rows.extend(csv.DictReader(io.StringIO(c.get(url+f"/parts/{p['partition']}/data").text)))
    assert all(pf._clock(r['target_at'])-pf._clock(r['decision_at'])==timedelta(minutes=64) for r in rows)
    model=json.loads(pm.download(f,'factory',j,'model'));x=np.array([[float(stable_row(i)['temperature_c']),float(stable_row(i)['load_kw'])] for i in range(first,first+301)])
    np.testing.assert_allclose([float(r['prediction']) for r in rows],pm.predict(model,x),rtol=1e-12)
    # Degenerate actual denominator must not serialize an infinite WAPE.
    tiny={'manifest_sha256':d['manifest_sha256'],'evaluation_as_of':due,'source_reference':'Tiny denominator test','items':[{'sample_id':rows[0]['sample_id'],'actual':1e-320,'available_at':rows[0]['target_at']}],'confirm':True}
    r=c.post(url+'/actuals',json=tiny);assert r.status_code==200,r.text;assert r.json()['monitoring']['wape'] is None and r.json()['monitoring']['matched']==1
    # A changed source prevents a new schedule from silently producing results.
    bad=c.post(endpoint,json={**payload,'partition_rows':101}).json()['job_id'];path.write_bytes(path.read_bytes()+b'\n');assert queue.work_once();assert queue.get('factory',bad)['status']=='failed'


def test_contract_schemas():
    from pathlib import Path
    root=Path(__file__).resolve().parents[1]/'contracts'/'data_foundation'
    for name,cls in [('partition_forecast_request',pf.ForecastRequest),('partition_forecast_actuals',pf.ActualBatch),('partition_agent_plan',__import__('timepilot.data_foundation.partition_agent',fromlist=['PartitionAgentPlan']).PartitionAgentPlan)]:
        assert json.loads((root/(name+'.schema.json')).read_text())==cls.model_json_schema()


def test_bounded_agent_http_and_budget(tmp_path,monkeypatch):
    import httpx
    from timepilot.llm import ModelGateway
    from timepilot.data_foundation.partition_agent import PartitionAgentPlan
    from test_release_v04224 import fixture as train_fixture
    from timepilot.data_foundation.contracts import content_sha
    f,d,aid,req=train_fixture(tmp_path)
    gateway=ModelGateway(None,None)
    monkeypatch.setattr(gateway,'config',lambda:{'enabled':True,'provider_id':'openai','model':'mock','base_url':'https://llm.example/v1'})
    monkeypatch.setattr(gateway,'_key',lambda:'example-token');monkeypatch.setattr(gateway,'general',lambda:{'assistant_mode':'on'})
    replies=[{'tool':'inspect_membership'},{'tool':'inspect_asset'},{'policy':'auto_pearson'},{'tool':'shell'}];seen=[]
    def handler(request):
        ctx=json.loads(json.loads(request.content)['messages'][1]['content']);seen.append(ctx)
        assert 'temperature_x' not in str(ctx) and '2025-' not in str(ctx) and 'sample_id' not in str(ctx)
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps(replies.pop(0))}}]})
    gateway._http_client_factory=lambda **kw:httpx.Client(transport=httpx.MockTransport(handler),**kw)
    app=FastAPI();app.include_router(create_data_foundation_router(f,model_gateway=gateway));c=TestClient(app)
    url='/api/v1/projects/factory/data-foundation/partitioned-task-views/'+aid
    payload={'request':req.model_dump(mode='json'),'max_candidate_evaluations':9,'use_llm':True}
    r=c.post(url+'/training-agent-plan',json=payload);assert r.status_code==200,r.text;doc=r.json();p=doc['plan']
    assert doc['plan_sha256']==content_sha(p) and p['source']=='llm' and p['policy']=='auto_pearson' and p['llm_calls']==3
    assert p['candidate_evaluation_upper_bound']==9 and p['request']['max_candidate_evaluations']==9 and p['writes_performed']==0 and not p['request']['confirm']
    assert [x['tool'] for x in p['trace']]==['inspect_membership','inspect_asset'] and len(seen)==3
    assert pt.PartitionTraining(f).list('factory')['items']==[]
    assert c.post(url+'/training',json={**p['request'],'max_candidate_evaluations':8,'confirm':True}).status_code==422
    fallback=c.post(url+'/training-agent-plan',json=payload).json()['plan'];assert fallback['source']=='deterministic' and fallback['fallback_reason']=='provider_unavailable_or_invalid_response' and fallback['llm_calls']==1
    assert c.post(url+'/training-agent-plan',json={**payload,'use_llm':False,'max_candidate_evaluations':1}).status_code==422
    assert c.post(url+'/training-agent-plan',json={**payload,'use_llm':False,'max_candidate_evaluations':3}).json()['plan']['request']['mode']=='ridge'
    r=c.post(url+'/training',json={**p['request'],'confirm':True});assert r.status_code==202,r.text
    q=pt.PartitionTraining(f);assert q.work_once();state=q.get('factory',r.json()['job_id']);assert state['status']=='development_ready' and len(state['development']['candidates'])<=9


def test_multisource_effective_dimension(tmp_path):
    f,c,root,payload,j,first,path=fixture(tmp_path,n=201,multi=True)
    q=pf.PartitionForecasts(f);jid=q.submit('factory',pf.ForecastRequest.model_validate(payload))['job_id'];assert q.work_once();state=q.get('factory',jid);assert state['status']=='succeeded',state
    d=q.manifest('factory',jid);assert d['rows']==201 and set(d['identity']['source_refs'])=={'source','dim'}
    model=json.loads(pm.download(f,'factory',j,'model'));devices=sorted({stable_row(i)['device_id'] for i in range(64)});x=[];pred=[]
    for part in d['parts']:
        rs=list(csv.DictReader(io.StringIO(q.download('factory',jid,part['partition'],'data').decode())));ls=json.loads(q.download('factory',jid,part['partition'],'lineage'))
        for r,l in zip(rs,ls,strict=True):
            i=first+int(r['source_row'])-1;v=stable_row(i);k=devices.index(v['device_id']);x.append([float(v['temperature_c']),float(v['load_kw']),200+k]);pred.append(float(r['prediction']))
            assert any(z['alias']=='dim' and z['source_row']==3*k+2 for z in l['source_rows'])
    np.testing.assert_allclose(pred,pm.predict(model,np.array(x)),rtol=1e-12)
