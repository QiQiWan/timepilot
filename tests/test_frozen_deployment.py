import json
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import FoundationError,content_sha
from timepilot.data_foundation.model_assets import ModelAssets,FreezeRidge,PredictFrozen
from timepilot.data_foundation.deployments import Deployments,ValidateFrozen,ApproveFrozen,ChangeDeployment,DeploymentBatch,MonitorInput
from timepilot.model_adapters.tabular import fit_predict_tabular
from timepilot.model_adapters.frozen_tabular import export_state,predict
from test_sequence_forecast import setup,t

@pytest.mark.parametrize('kind',['regression','binary_classification'])
@pytest.mark.parametrize('family,recipe',[('linear','default'),('linear','robust'),('linear','yeo_johnson'),('linear','pca95'),('forest','default')])
def test_numeric_tabular_state_round_trip(kind,family,recipe,monkeypatch):
    rng=np.random.default_rng(42);a=rng.lognormal(size=(180,4))-2;a[:,3]=a[:,0]*.97+rng.normal(0,.03,len(a));y=2*a[:,0]-a[:,1]
    if kind=='binary_classification':y=(y>np.median(y)).astype(int)
    a[::11,1]=np.nan;v=a[140:].copy();v[::3,0]=np.nan;names=['a','b','c','d']
    p,m=fit_predict_tabular(a[:140],y[:140],v,kind,family,return_model=True,preprocessing=recipe)
    state=json.loads(json.dumps(export_state(m,kind,family,recipe,names,a[:140],y[:140]),allow_nan=False))
    from sklearn.base import BaseEstimator
    # No estimator object is accepted by predict; direct numeric evaluation.
    monkeypatch.setattr(type(m[-1]),'fit',lambda *a,**k:pytest.fail('Inference refit'))
    np.testing.assert_allclose(predict(state,v,names),p,rtol=1e-9,atol=1e-9)
    with pytest.raises(ValueError,match='order'):predict(state,v,list(reversed(names)))
    with pytest.raises(ValueError):predict(state,[[float('inf'),0,1,0]],names)
    if family=='forest':
        state['estimator']['trees'][0]['left'][0]=0
        with pytest.raises(ValueError,match='topology'):predict(state,v,names)


def candidate(f,q,origin):
    req=q.model_copy(update={'mode':'future_inference','models':['multioutput_ridge'],'origins':[t(origin).isoformat()],'evaluation_as_of':None,'confirm_development_only':False})
    return ModelAssets(f).fit('a','actual','v1',FreezeRidge(request=req,confirm=True)),req


def submission(req):return PredictFrozen(asset_id='actual',version_id='v1',request=req)


def validation(req,max_mae=2.):
    q=req.model_copy(update={'mode':'development_backtest','origins':[t(63).isoformat(),t(65).isoformat()],'evaluation_as_of':t(79).isoformat(),'confirm_development_only':True})
    return ValidateFrozen(prediction=submission(q),max_mae=max_mae,confirm_internal_evaluation=True)


def approve(d,mid,req):
    v=d.validate('a',mid,validation(req));assert v['state']=='validated',v
    return d.approve('a',mid,ApproveFrozen(validation_sha256=v['validation']['validation_sha256'],confirm_internal_pilot=True,note='Synthetic internal pilot review'))


def change(d,mid,revision):return d.change('a','daily',ChangeDeployment(expected_revision=revision,model_id=mid,confirm_internal_pilot=True,note='Synthetic revision review'))


def test_deployment_validation_switch_batch_and_actuals(tmp_path,monkeypatch):
    f,q,_=setup(tmp_path);a,q1=candidate(f,q,51);b,q2=candidate(f,q,55);a_id=a['model_id'];b_id=b['model_id']
    d=Deployments(f)
    assert d.status('a',a_id)['state']=='candidate'
    with pytest.raises(FoundationError,match='not approved'):change(d,a_id,0)
    from sklearn.linear_model import Ridge
    from sklearn.preprocessing import StandardScaler
    def nofit(*args,**kw):pytest.fail('Frozen validation or inference refitted')
    monkeypatch.setattr(Ridge,'fit',nofit);monkeypatch.setattr(StandardScaler,'fit',nofit)
    assert approve(d,a_id,q1)['production_eligible'] is False
    v=approve(d,b_id,q2);assert v['state']=='approved_for_internal_pilot'
    rid=v['validation']['result_id'];val=d.registry.result('a',rid)['document'];assert len(val['forecasts'])==12 and not val['fits']
    assert d.registry.rows('a','sequence',rid)['items'][0]['scope']=='frozen_internal_validation'
    with pytest.raises(FoundationError,match='already'):d.validate('a',a_id,validation(q1))
    assert change(d,a_id,0)['revision']==1
    with pytest.raises(FoundationError,match='revision changed'):change(d,b_id,0)
    assert change(d,b_id,1)['active']['model_id']==b_id
    reqs=[submission(q2.model_copy(update={'origins':[t(i).isoformat()]})) for i in (65,66)]
    batch=DeploymentBatch(expected_revision=2,requests=reqs)
    # Fresh service instance (persistent store) and numerical no-refit execution.
    d=Deployments(f);out=d.predict('a','daily',batch);assert out['predictions']==12 and out['model_id']==b_id
    rid=out['result_ids'][0];before=d.registry.result('a',rid);assert all('actual' not in x for x in before['document']['forecasts'])
    partial=d.monitor('a','daily',MonitorInput(result_id=rid,version_id='v1',semantic_sha256=q.semantic_sha256,as_of=t(67).isoformat()))
    assert sum(m['matched'] for m in partial['metrics'])==2
    complete=d.monitor('a','daily',MonitorInput(result_id=rid,version_id='v1',semantic_sha256=q.semantic_sha256,as_of=t(79).isoformat()))
    assert sum(m['matched'] for m in complete['metrics'])==6 and all(m['coverage']==1 for m in complete['metrics'])
    for m in complete['metrics']:
        e=[abs(x['prediction']-x['actual']) for x in complete['items'] if x['horizon']==m['horizon']];assert m['mae']==pytest.approx(np.mean(e))
    assert d.monitor_read('a','daily',partial['monitor_sha256'])==partial
    assert d.batch_read('a','daily',out['batch_sha256'])==out
    assert d.receipts('a','daily')['total']==3
    assert d.registry.result('a',rid)==before
    # Rollback to an already approved compatible state, without deleting prior results.
    assert change(d,a_id,2)['active']['model_id']==a_id
    with pytest.raises(FoundationError,match='revision changed'):d.predict('a','daily',batch)
    assert d.registry.result('a',rid)==before
    assert change(d,None,3)['active'] is None
    assert len(d.get('a','daily')['history'])==4
    with pytest.raises(FoundationError,match='inactive'):d.predict('a','daily',batch.model_copy(update={'expected_revision':4}))
    with pytest.raises(KeyError):d.status('b',a_id)
    with pytest.raises(KeyError):d.monitor_read('b','daily',partial['monitor_sha256'])


def test_failed_validation_and_atomic_batch(tmp_path,monkeypatch):
    f,q,_=setup(tmp_path);a,q1=candidate(f,q,51);b,q2=candidate(f,q,55);d=Deployments(f)
    failed=d.validate('a',a['model_id'],validation(q1,1e-12));assert failed['state']=='validation_failed'
    with pytest.raises(FoundationError,match='Passing'):d.approve('a',a['model_id'],ApproveFrozen(validation_sha256=failed['validation']['validation_sha256'],confirm_internal_pilot=True,note='Attempt invalid approval'))
    approve(d,b['model_id'],q2);change(d,b['model_id'],0)
    first=submission(q2.model_copy(update={'origins':[t(65).isoformat()]}));bad=submission(q2.model_copy(update={'origins':[t(66).isoformat()],'context_steps':11}))
    count=len(d.registry.list('a')['results'])
    with pytest.raises(FoundationError,match='contract'):d.predict('a','daily',DeploymentBatch(expected_revision=1,requests=[first,bad]))
    assert len(d.registry.list('a')['results'])==count
    orig=d.registry._predict_document
    def racing(*a,**kw):
        r=orig(*a,**kw);change(d,None,1);return r
    monkeypatch.setattr(d.registry,'_predict_document',racing)
    with pytest.raises(FoundationError,match='changed during batch'):d.predict('a','daily',DeploymentBatch(expected_revision=1,requests=[first]))
    assert len(d.registry.list('a')['results'])==count


def test_api_lifecycle_and_invalid_sources(tmp_path):
    f,q,s=setup(tmp_path);a,req=candidate(f,q,51);mid=a['model_id'];app=FastAPI();app.include_router(create_data_foundation_router(f));c=TestClient(app);base='/api/v1/projects/a/data-foundation'
    path=base+'/model-assets/'+mid
    assert c.get(path+'/lifecycle').json()['state']=='candidate'
    v=c.post(path+'/validate',json=validation(req).model_dump(mode='json'));assert v.status_code==200,v.text
    a=c.post(path+'/approve-pilot',json={'validation_sha256':v.json()['validation']['validation_sha256'],'note':'Synthetic pilot review','confirm_internal_pilot':True});assert a.status_code==200,a.text
    d=c.post(base+'/deployments/daily',json={'expected_revision':0,'model_id':mid,'note':'Synthetic pilot deployment','confirm_internal_pilot':True});assert d.status_code==200,d.text
    assert c.get(base+'/deployments').json()['items'][0]['slot']=='daily'
    assert c.get(path.replace('/a/','/b/')+'/lifecycle').status_code==404
    s.files['actual'][0].write_text('tampered source')
    assert c.get(base+'/deployments/daily').status_code==422
    # Emergency retirement remains possible even if underlying source is broken.
    d=c.post(base+'/deployments/daily',json={'expected_revision':1,'model_id':None,'note':'Source invalid emergency retirement','confirm_internal_pilot':True});assert d.status_code==200,d.text


def test_browser_pilot_component(tmp_path):
    import shutil
    from pathlib import Path
    playwright=pytest.importorskip('playwright.sync_api');binary=shutil.which('chromium') or shutil.which('chromium-browser')
    if not binary:pytest.skip('System Chromium absent')
    f,q,_=setup(tmp_path);q=q.model_copy(update={'future':None,'seasonal_period':None});fit,req=candidate(f,q,51);mid=fit['model_id']
    app=FastAPI();app.include_router(create_data_foundation_router(f));c=TestClient(app);base='/api/v1/projects/a/data-foundation';asset=base+'/assets/actual/versions/v1/'
    def response(r):
        assert r.is_success,r.text
        return r.json()
    def api(_,method,path,body=None):return response(c.request(method,base+path,json=body))
    with playwright.sync_playwright() as p:
        b=p.chromium.launch(executable_path=binary,headless=True,args=['--no-sandbox','--disable-dev-shm-usage'])
        try:
            page=b.new_page();page.set_default_timeout(12000);page.set_content('<main id="seq"></main>');page.expose_binding('callApi',api)
            page.add_script_tag(content=(Path(__file__).resolve().parents[1]/'src/timepilot/static/sequence-forecast-ui.js').read_text())
            page.evaluate('''()=>{const get=p=>callApi('GET',p),post=(p,b)=>callApi('POST',p,b);const bind=request=>({asset_id:'actual',version_id:'v1',request});TimePilotSequenceForecast.mount(document.querySelector('#seq'),()=>get('/sequence-models'),()=>get('/assets/actual/versions/v1/sequence-context'),()=>{},()=>{},()=>{},null,null,{list:()=>get('/model-assets'),model:id=>get('/model-assets/'+id),freeze:()=>{},predict:()=>{},rows:()=>{},pilot:{status:id=>get('/model-assets/'+id+'/lifecycle'),validate:(id,request,max_mae,max_wape)=>post('/model-assets/'+id+'/validate',{prediction:bind(request),max_mae,max_wape,confirm_internal_evaluation:true}),approve:(id,validation_sha256,note)=>post('/model-assets/'+id+'/approve-pilot',{validation_sha256,note,confirm_internal_pilot:true}),get:s=>get('/deployments/'+s),receipts:s=>get('/deployments/'+s+'/receipts'),change:(s,r)=>post('/deployments/'+s,r),predict:(s,expected_revision,rs)=>post('/deployments/'+s+'/predict',{expected_revision,requests:rs.map(bind)}),monitor:(s,result_id,semantic_sha256,as_of)=>post('/deployments/'+s+'/monitor',{result_id,version_id:'v1',semantic_sha256,as_of})}})}''')
            page.locator('[data-seq-open]').click();page.locator('[data-seq-mode]').select_option('development_backtest');page.locator('[data-seq-entities]').fill('000,001');page.locator('[data-seq-start]').fill(req.history_start_at);page.locator('[data-seq-origins]').fill(','.join([t(63).isoformat(),t(65).isoformat()]));page.locator('[data-seq-delay]').fill('7200');page.locator('[data-seq-window]').fill('10');page.locator('[data-seq-horizons]').fill('1,3,7');page.locator('[data-seq-model][value=last_value]').uncheck();page.locator('[data-seq-model][value=multioutput_ridge]').check();page.locator('[data-seq-eval]').fill(t(79).isoformat());page.locator('[data-seq-confirm]').check()
            page.get_by_text('模型版本与历史结果',exact=True).click();page.locator('[data-seq-registry]').click();page.wait_for_function("document.querySelector('[data-seq-frozen]').options.length===2");page.locator('[data-seq-frozen]').select_option(mid)
            page.get_by_text('冻结模型内部试运行与监控',exact=True).click();page.locator('[data-seq-pilot-mae]').fill('2');page.locator('[data-seq-pilot-confirm]').check();page.locator('[data-seq-pilot-note]').fill('Synthetic review note');page.locator('[data-seq-pilot-slot]').fill('daily');page.locator('[data-seq-pilot-validate]').click();page.wait_for_function("document.querySelector('[data-seq-pilot-output]').textContent.includes('内部验证通过')")
            page.locator('[data-seq-pilot-approve]').click();page.wait_for_function("document.querySelector('[data-seq-pilot-output]').textContent.includes('已批准内部试运行')");page.locator('[data-seq-pilot-refresh]').click();page.wait_for_function("document.querySelector('[data-seq-pilot-output]').textContent.includes('版本 0')");page.locator('[data-seq-pilot-change]').click();page.wait_for_function("document.querySelector('[data-seq-pilot-output]').textContent.includes('版本 1')")
            page.locator('[data-seq-mode]').select_option('future_inference');page.locator('[data-seq-origins]').fill(','.join([t(65).isoformat(),t(66).isoformat()]));page.locator('[data-seq-pilot-batch]').click();page.wait_for_function("document.querySelector('[data-seq-pilot-output]').textContent.includes('实际保存 12 条')");page.locator('[data-seq-pilot-result]').select_option(index=1);page.locator('[data-seq-pilot-asof]').fill(t(79).isoformat());page.locator('[data-seq-pilot-monitor]').click();page.wait_for_function("document.querySelectorAll('[data-seq-pilot-output] tbody tr').length===3");page.locator('[data-seq-pilot-retire]').click();page.wait_for_function("document.querySelector('[data-seq-pilot-output]').textContent.includes('未启用')")
        finally:b.close()


def test_deployment_request_schemas_match():
    from pathlib import Path
    from timepilot.data_foundation.frozen_study import FrozenStudyInput
    root=Path(__file__).resolve().parents[1]/'contracts/data_foundation'
    for name,cls in {'validate_frozen':ValidateFrozen,'approve_frozen':ApproveFrozen,'change_deployment':ChangeDeployment,'deployment_batch':DeploymentBatch,'monitor_input':MonitorInput,'frozen_study_input':FrozenStudyInput}.items():
        assert json.loads((root/(name+'.schema.json')).read_text(encoding='utf-8'))==cls.model_json_schema()
