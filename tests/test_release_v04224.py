"""Automatic partition training: actual signed pipeline, oracle and isolation gates."""
from datetime import timedelta
from pathlib import Path
import json
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.data_foundation import partitioned_views as pv, partition_training as pt, partition_auto_training as auto
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import FeatureRule,content_sha,FoundationError
from timepilot.llm import ModelGateway
from test_release_v04220 import build_scale
from generate_scale_data import START,stable_row


def fixture(tmp_path,with_missing=False):
    n=21000;f,spec=build_scale(tmp_path,n)
    features=spec.features
    if with_missing:
        features=features+[
            FeatureRule(name='past_y',source_alias='source',operation='history_last',column='produced_units',lookback_seconds=192*60),
            FeatureRule(name='empty_history',source_alias='source',operation='history_last',column='temperature_c',lookback_seconds=60),
            FeatureRule(name='constant_x',source_alias='source',operation='direct_zero_indicator',column='temperature_c')]
    spec=spec.model_copy(update={'training_cutoff':stable_row(n-1)['label_mature_at'],'features':features})
    d=pv.create(f,'factory',pv.PartitionedViewInput(specification=spec,partition_rows=3000));aid=d['partitioned_view_id']
    req=pt.PartitionTrainRequest(manifest_sha256=d['manifest_sha256'],features=[x.name for x in features],train_before=(START+timedelta(minutes=12600)).isoformat(),final_from=(START+timedelta(minutes=16800)).isoformat(),mode='auto',confirm=True)
    return f,d,aid,req


def test_auto_actual_missing_stats_frozen_and_legacy(tmp_path,monkeypatch):
    f,d,aid,req=fixture(tmp_path,True);queue=pt.PartitionTraining(f)
    app=FastAPI();app.include_router(create_data_foundation_router(f));c=TestClient(app);root='/api/v1/projects/factory/data-foundation'
    payload=req.model_dump(mode='json');r=c.post(root+'/partitioned-task-views/'+aid+'/training',json=payload);assert r.status_code==202,r.text
    jid=r.json()['job_id'];url=root+'/partition-training/'+jid
    # Trace actual phase reads. Final target values must not be parsed or scored
    # by development, even though asset integrity and metadata are validated.
    actual=auto.batches;phases=[]
    def trace(*a,**kw):phases.append(a[4]);return actual(*a,**kw)
    monkeypatch.setattr(auto,'batches',trace)
    assert queue.work_once();state=c.get(url).json();assert state['status']=='development_ready',state
    assert phases==['train','train','train','validation'] and 'result' not in state
    dev=state['development'];assert dev['method']==auto.METHOD and not dev['final_labels_scored']
    assert dev['membership']=={'train':12481,'validation':4081,'final':4200,'embargo_train':119,'embargo_validation':119}
    diag={row['feature']:row for row in dev['diagnostics']}
    assert diag['past_y']['missing_rows']==128 and diag['empty_history']['missing_rows']==12481
    assert diag['empty_history']['exclusion_reason']=='all_missing' and diag['constant_x']['exclusion_reason']=='constant_after_imputation'
    assert 'empty_history' not in dev['ranking'] and 'constant_x' not in dev['ranking']
    x=np.array([float(stable_row(i-128)['produced_units']) for i in range(128,12481)])
    assert diag['past_y']['observed_mean']==pytest.approx(x.mean()) and diag['past_y']['observed_std']==pytest.approx(x.std())
    assert diag['past_y']['sample_quantiles']['median']==pytest.approx(np.median(x))
    assert dev['diagnostic_sample_rows']==12481 and len(dev['feature_comparison'])==3
    assert len(dev['candidates'])==9 and all(m['validation']['rows']==4081 for m in dev['candidates'])
    assert dev['winner']['validation']['mae']<=dev['validation_mean_baseline']['mae']
    assert c.post(root+'/partitioned-task-views/'+aid+'/training',json={**payload,'mode':'ridge'}).status_code==422
    # Explicit development receipt, then final. Freeze is immutable and retry
    # reuses existing result; no fitting calls during final.
    assert c.post(url+'/final',json={'development_sha256':'0'*64,'confirm':True}).status_code==422
    confirm={'development_sha256':state['development_sha256'],'confirm':True};assert c.post(url+'/final',json=confirm).status_code==202
    assert queue.work_once();state=c.get(url).json();assert state['status']=='completed',state
    assert phases[-1]=='final' and len(phases)==5 and state['result']['final']['rows']==4200
    assert c.post(url+'/final',json=confirm).json()==state and not queue.work_once()
    # Original v0.42.23 request format lacks mode. Parsing normalizes it to
    # ridge for idempotent replay, without rewriting its historical digest.
    old=pt.PartitionTrainRequest.model_validate({k:v for k,v in payload.items() if k!='mode'});assert old.mode=='ridge'


def test_train_only_profile_and_ranking_and_baseline(monkeypatch):
    n=200;req=pt.PartitionTrainRequest(manifest_sha256='a'*64,features=['x','noise','constant','missing'],train_before='2025-01-02T00:00:00Z',final_from='2025-01-03T00:00:00Z',mode='auto')
    rng=np.random.default_rng(7);xt=np.column_stack((np.arange(n,dtype=float),rng.normal(size=n),np.ones(n),np.full(n,np.nan)));xt[::10,0]=np.nan
    yt=np.arange(n)*2.;counts={'train':n,'validation':40,'final':40,'embargo_train':0,'embargo_validation':0}
    def run(shift):
        calls=[]
        def stream(service,pid,aid,request,phase,progress):
            calls.append(phase);assert phase!='final'
            if phase=='train':x,y=xt,yt
            else:x,y=np.column_stack((np.full(40,shift),rng.normal(size=40),np.full(40,shift),np.full(40,shift))),np.full(40,yt.mean())
            for i in range(0,len(y),31):yield x[i:i+31],y[i:i+31],None
            yield None,None,{'counts':counts,'membership_sha256':phase,'rows_scanned':280,'partition_count':10}
        monkeypatch.setattr(auto,'batches',stream)
        d=auto.develop_auto(None,'p','a',req,lambda *a:None);assert calls==['train','train','train','validation'];return d
    a,b=run(1),run(100000)
    assert a['diagnostics']==b['diagnostics'] and a['ranking']==b['ranking'] and a['train_mean_x']==b['train_mean_x']
    assert a['winner']['model']['kind']==b['winner']['model']['kind']=='mean'
    assert a['diagnostics'][0]['missing_rows']==20
    # Every candidate and diagnostic is independent of validation inputs; only
    # candidate evaluation/selection uses validation. No final pass at all.
    assert [c['model'] for c in a['candidates']]==[c['model'] for c in b['candidates']]


def test_metadata_only_gateway_whitelist_and_fallback(tmp_path,monkeypatch):
    import httpx
    f,d,aid,req=fixture(tmp_path)
    # Exercise the actual gateway's protocol implementation with a mocked HTTP
    # transport. No remote provider account or credentials required.
    gateway=ModelGateway(None,None);monkeypatch.setattr(gateway,'config',lambda:{'enabled':True,'provider_id':'openai','model':'mock','base_url':'https://llm.example/v1'})
    monkeypatch.setattr(gateway,'_key',lambda:'example-token');monkeypatch.setattr(gateway,'general',lambda:{'assistant_mode':'on'})
    seen=[];answers=[{'mode':'ridge'},{'mode':'auto','tool':'shell'}]
    def handler(request):
        body=json.loads(request.content);seen.append(body)
        assert json.loads(body['messages'][1]['content'])=={'rows':21000,'feature_count':2,'preferred_mode':'auto'}
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps(answers.pop(0))}}]})
    gateway._http_client_factory=lambda **kwargs:httpx.Client(transport=httpx.MockTransport(handler),**kwargs)
    app=FastAPI();app.include_router(create_data_foundation_router(f,model_gateway=gateway));c=TestClient(app)
    url='/api/v1/projects/factory/data-foundation/partitioned-task-views/'+aid+'/training-plan';payload={'request':req.model_dump(mode='json'),'use_llm':True}
    assert c.post(url.replace('/factory/','/other/'),json=payload).status_code==404 and not seen
    plain=c.post(url,json={**payload,'use_llm':False}).json();assert plain['plan']['source']=='deterministic' and not seen
    result=c.post(url,json=payload).json();assert result['plan']['source']=='llm' and result['plan']['request']['mode']=='ridge' and not result['plan']['request']['confirm']
    assert result['plan_sha256']==content_sha(result['plan']) and len(seen)==1
    result=c.post(url,json=payload).json();assert result['plan']['source']=='fallback' and result['plan']['request']['mode']=='auto' and len(seen)==2
    assert 'shell' not in str(result)
    assert pt.PartitionTraining(f).list('factory')['items']==[]
    # Existing stored ridge request compatibility, including original receipt.
    old=req.model_copy(update={'mode':'ridge'});q=pt.PartitionTraining(f);jid=q.submit('factory',aid,old)['job_id']
    doc=old.model_dump(mode='json');doc.pop('mode')
    with f.catalog._db() as db:db.execute('UPDATE df_partition_training SET request=?,request_sha256=? WHERE job_id=?',(json.dumps(doc),content_sha(doc),jid))
    assert q.submit('factory',aid,old)['job_id']==jid
    assert q.work_once() and q.get('factory',jid)['development']['method']=='streamed_centered_ridge_v1'


def test_frozen_tree_numeric_replay():
    from sklearn.tree import DecisionTreeRegressor
    x=np.arange(500,dtype=float).reshape(-1,1);y=np.where(x[:,0]<200,1.,5.);tree=DecisionTreeRegressor(max_depth=3,min_samples_leaf=20).fit(x,y);t=tree.tree_
    m={'kind':'tree','indices':[0],'max_depth':3,'tree':{'left':t.children_left.tolist(),'right':t.children_right.tolist(),'feature':t.feature.tolist(),'threshold':t.threshold.tolist(),'value':t.value[:,0,0].tolist()}}
    np.testing.assert_allclose(auto.predict_model(m,x,np.zeros(1),np.ones(1)),tree.predict(x))


def test_exact_schemas():
    root=Path(__file__).resolve().parents[1]/'contracts/data_foundation'
    for name,cls in [('partition_train_request',pt.PartitionTrainRequest),('partition_train_plan',pt.PartitionTrainPlan),('partition_train_final',pt.PartitionTrainFinal)]:
        assert json.loads((root/(name+'.schema.json')).read_text())==cls.model_json_schema()
