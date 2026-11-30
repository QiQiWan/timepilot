"""Actual numerical fits and versioned input contracts, not model-name mocks."""
from __future__ import annotations
import csv
import hashlib
import json
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.model_adapters import MODELS, catalog, predict_context, fit_ridge, save_ridge_state, predict_ridge, validate_sequence
from timepilot.model_adapters.foundation import verify_checkpoint
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import FoundationError
from timepilot.data_foundation.model_assets import ModelAssets, FreezeRidge, PredictFrozen
from timepilot.data_foundation.sequence_forecast import SequenceRequest, run
from test_sequence_forecast import setup,t,y


def test_statistical_adapters_independent_statsmodels():
    from statsmodels.tsa.exponential_smoothing.ets import ETSModel
    from statsmodels.tsa.statespace.sarimax import SARIMAX
    x=20+3*np.sin(np.arange(36)*2*np.pi/7)+.14*np.arange(36)+np.random.default_rng(123).normal(0,.4,36)
    hs=[7,1,3]
    ets=ETSModel(x,error='add',trend='add',seasonal='add',seasonal_periods=7,initialization_method='estimated').fit(maxiter=300,disp=False)
    sarima=SARIMAX(x,order=(1,1,0),seasonal_order=(1,0,0,7),enforce_stationarity=True,enforce_invertibility=True).fit(maxiter=150,disp=False)
    for name,fit in [('ets_additive',ets),('sarima',sarima)]:
        assert fit.mle_retvals['converged']
        assert predict_context(name,x,hs,7)==pytest.approx(fit.forecast(7)[np.array(hs)-1])
        with pytest.raises(ValueError,match='complete cycles'):predict_context(name,x[:19],hs,7)
        with pytest.raises(ValueError,match='constant'):predict_context(name,np.ones(36),hs,7)
        with pytest.raises(ValueError,match='Invalid numeric'):predict_context(name,np.r_[x[:35],np.nan],hs,7)


def test_numeric_state_contract():
    rng=np.random.default_rng(3);X=rng.normal(size=(40,6));Y=np.c_[X[:,0]+2*X[:,1],X[:,2]]
    ridge,scale=fit_ridge(X,Y);state=save_ridge_state(ridge,scale)
    assert predict_ridge(X[0],[1,3],frozen=state)==pytest.approx(predict_ridge(X[0],[1,3],fitted=(ridge,scale)))
    with pytest.raises(ValueError,match='dimensions'):predict_ridge(X[0],[1],frozen=state)
    with pytest.raises(ValueError,match='format'):predict_ridge(X[0],[1,3],frozen={**state,'format':'pickle'})
    with pytest.raises(ValueError):predict_ridge(X[0],[1,3],frozen={**state,'scale':[0.]*6})


def test_api_new_models_and_real_backtest(tmp_path):
    f,q,s=setup(tmp_path);sem,_,_=f.semantic('a','actual','v1',q.semantic_sha256)
    rng=np.random.default_rng(321);rows=[]
    for e in range(2):
        for i in range(80):rows.append(dict(entity=f'00{e}',event=t(i).isoformat(),known=t(i,1).isoformat(),mature=t(i,2).isoformat(),value=str(y(i,e)+rng.normal(0,.5))))
    s.add('noisy',rows);sig=f.register_semantic('a',sem.model_copy(update={'asset_id':'noisy'}))['semantic_sha256']
    q=SequenceRequest.model_validate({**q.model_dump(mode='json'),'semantic_sha256':sig,'context_steps':36,'models':['last_value','ets_additive','sarima'],'future':None})
    app=FastAPI();app.include_router(create_data_foundation_router(f));c=TestClient(app);base='/api/v1/projects/a/data-foundation';path=base+'/assets/noisy/versions/v1/sequence-forecast'
    caps=c.get(base+'/model-adapters').json()['models'];assert {v['id'] for v in caps}=={v['id'] for v in catalog()}
    assert all(not v['available'] for v in caps if v['id'] in ('chronos2','tirex2'))
    assert all(v['execution_path']=='model_task_worker' for v in caps if v['id'].startswith('tabular_'))
    r=c.post(path,json=q.model_dump(mode='json'));assert r.status_code==200,r.text
    out=r.json();assert len(out['forecasts'])==36 and len(out['metrics'])==9
    ref={(a['entity'],a['origin_at'],a['target_at'],a['actual_source_row']) for a in out['forecasts'] if a['model']=='last_value'}
    for m in q.models:
        assert {(a['entity'],a['origin_at'],a['target_at'],a['actual_source_row']) for a in out['forecasts'] if a['model']==m}==ref
    assert c.post(path,json={**q.model_dump(mode='json'),'context_steps':10}).status_code==422
    assert c.post(path,json={**q.model_dump(mode='json'),'models':['chronos2']}).status_code==422
    assert c.get(base.replace('/a/','/c/')+'/model-adapters').status_code==404
    m=ModelAssets(f);rid=m.save_result('a','sequence',out);assert m.rows('a','sequence',rid,0,200)['total']==36


def test_same_asset_new_version_frozen_inference(tmp_path,monkeypatch):
    # Real immutable CSV versions and SQLite semantic revisions; the physical
    # source provider is the test adapter, not production DuckDB/Arrow.
    f,q,s=setup(tmp_path,inference=True);q=q.model_copy(update={'future':None,'origins':[t(56).isoformat()]})
    registry=ModelAssets(f);first=registry.fit('a','actual','v1',FreezeRidge(request=q,confirm=True));sem,_,_=f.semantic('a','actual','v1',q.semantic_sha256)
    rows=[dict(entity=f'00{e}',event=t(i).isoformat(),known=t(i,1).isoformat(),mature=t(i,2).isoformat(),value=str(y(i,e))) for e in range(2) for i in range(72)]
    s.add('actual-v2',rows);old_physical=s._physical
    def physical(pid,aid,version):
        if aid=='actual' and version=='v2':
            a,v,m,path=old_physical(pid,'actual-v2','v1');return a,{**v,'version_id':'v2'},m,path
        return old_physical(pid,aid,version)
    monkeypatch.setattr(s,'_physical',physical)
    sig=f.register_semantic('a',sem.model_copy(update={'version_id':'v2'}))['semantic_sha256']
    request=q.model_copy(update={'semantic_sha256':sig,'origins':[t(71).isoformat()]})
    from sklearn.linear_model import Ridge
    def nofit(*a,**k):raise AssertionError('Should not refit')
    monkeypatch.setattr(Ridge,'fit',nofit)
    r=registry.predict('a',first['model_id'],PredictFrozen(asset_id='actual',version_id='v2',request=request))['result']
    assert r['source_sha256']!=first['result']['source_sha256'] and len(r['forecasts'])==6 and not r['fits']
    assert all('actual' not in a for a in r['forecasts'])
    field=[v.model_copy(update={'unit':'kg'}) if v.source_column=='value' else v for v in sem.fields]
    wrong=f.register_semantic('a',sem.model_copy(update={'version_id':'v2','fields':field}))['semantic_sha256']
    with pytest.raises(FoundationError,match='semantics incompatible'):registry.predict('a',first['model_id'],PredictFrozen(asset_id='actual',version_id='v2',request=request.model_copy(update={'semantic_sha256':wrong})))
    s.files['actual'][0].write_text('tampered original')
    with pytest.raises(FoundationError):registry.predict('a',first['model_id'],PredictFrozen(asset_id='actual',version_id='v2',request=request))


def test_foundation_checkpoint_gate_no_pickle_or_unpinned_revision(tmp_path):
    # Digest gate only; dummy bytes never loaded and never treated as model acceptance.
    (tmp_path/'config.json').write_text('{}');(tmp_path/'model.safetensors').write_bytes(b'gate fixture, not a checkpoint')
    hashes={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in tmp_path.iterdir()}
    _,r=verify_checkpoint('chronos2',tmp_path,'a'*40,hashes,'2.3.2',True);assert r['expected_files']==hashes
    with pytest.raises(ValueError,match='commit'):verify_checkpoint('chronos2',tmp_path,'main',hashes,'2.3.2',True)
    with pytest.raises(ValueError,match='license'):verify_checkpoint('chronos2',tmp_path,'a'*40,hashes,'2.3.2',False)
    (tmp_path/'model.ckpt').write_bytes(b'forbidden');
    with pytest.raises(ValueError,match='no code'):verify_checkpoint('tirex2',tmp_path,'a'*40,hashes,'0.5.0',True)
    (tmp_path/'model.ckpt').unlink();(tmp_path/'model.safetensors').write_bytes(b'changed')
    with pytest.raises(ValueError,match='digest mismatch'):verify_checkpoint('chronos2',tmp_path,'a'*40,hashes,'2.3.2',True)


def test_preflight_same_members_no_fit(tmp_path,monkeypatch):
    f,q,_=setup(tmp_path);actual=run(f,'a','actual','v1',q)
    from sklearn.linear_model import Ridge
    from statsmodels.tsa.holtwinters import Holt
    def nofit(*a,**k):raise AssertionError('preflight invoked model fit')
    monkeypatch.setattr(Ridge,'fit',nofit);monkeypatch.setattr(Holt,'fit',nofit)
    preview=run(f,'a','actual','v1',q,preflight=True)
    assert preview['status']=='ready_to_fit' and preview['training_windows']==actual['fits']
    assert preview['prediction_count']==len(actual['forecasts'])
    assert all('actual' not in r and 'prediction' not in r for r in preview['prediction_members'])
    app=FastAPI();app.include_router(create_data_foundation_router(f));c=TestClient(app)
    path='/api/v1/projects/a/data-foundation/assets/actual/versions/v1/sequence-preflight'
    r=c.post(path,json=q.model_dump(mode='json'));assert r.status_code==200 and r.json()==preview


def test_tabular_adapter_train_only_preprocessing():
    from timepilot.model_adapters.tabular import fit_predict_tabular
    from timepilot.feature_evaluation import _fit_predict
    rng=np.random.default_rng(57);X=rng.normal(size=(100,3));Y=X[:,0]*2+X[:,1];X[0,0]=np.nan
    validation=rng.normal(size=(8,3));changed=validation.copy();changed[1:]+=100000
    for kind,y in [('regression',Y),('binary_classification',(Y>0).astype(int))]:
        for family in ('linear','forest'):
            a=fit_predict_tabular(X,y,validation,kind,family);b=_fit_predict(X,y,changed,kind,family)
            assert a[0]==pytest.approx(b[0])
            if kind=='binary_classification':assert np.all((a>=0)&(a<=1))
    with pytest.raises(ValueError,match='Unsupported'):fit_predict_tabular(X,Y,validation,'unknown')


def test_nonconvergence_fails_instead_of_fallback(monkeypatch):
    from statsmodels.tsa.exponential_smoothing.ets import ETSModel
    class FailedFit:
        mle_retvals={'converged':False}
        def forecast(self,*args):raise AssertionError('Unconverged fit must not predict')
    monkeypatch.setattr(ETSModel,'fit',lambda *a,**kw:FailedFit())
    with pytest.raises(ValueError,match='optimizer did not converge'):
        predict_context('ets_additive',np.sin(np.arange(36)),[1,3],7)


def test_current_sequence_schemas_match_executable_requests():
    from pathlib import Path
    from timepilot.data_foundation.sequence_planning import SequencePlanRequest,SequenceComparisonRequest
    root=Path(__file__).resolve().parents[1]/'contracts/data_foundation'
    for name,model in [('sequence_request',SequenceRequest),('sequence_plan_request',SequencePlanRequest),('sequence_comparison_request',SequenceComparisonRequest),('freeze_ridge',FreezeRidge),('predict_frozen',PredictFrozen)]:
        assert json.loads((root/(name+'.schema.json')).read_text())==model.model_json_schema()
