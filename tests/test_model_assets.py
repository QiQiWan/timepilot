import csv
import io
import json
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sklearn.linear_model import Ridge
from sklearn.preprocessing import StandardScaler
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.model_assets import ModelAssets,FreezeRidge,PredictFrozen
from timepilot.data_foundation.contracts import FoundationError
from timepilot.data_foundation.sequence_forecast import run
from test_sequence_forecast import setup,t


def test_frozen_weights_and_immutable_registry(tmp_path,monkeypatch):
    f,q,s=setup(tmp_path);q=q.model_copy(update=dict(mode='future_inference',origins=[t(56).isoformat()],models=['multioutput_ridge'],evaluation_as_of=None,confirm_development_only=False))
    m=ModelAssets(f);fit=m.fit('a','actual','v1',FreezeRidge(request=q,confirm=True));mid=fit['model_id']
    assert fit['model']['state']['fit']['train_windows']>20
    # Independent inference reconstruction using persisted coefficients.
    import numpy as np
    from test_sequence_forecast import y,x
    state=fit['model']['state'];v=np.array([y(i,0) for i in range(55,65)]+[x(64+h) for h in (1,3,7)])
    expected=np.array(state['coef'])@((v-state['mean'])/state['scale'])+state['intercept']
    # Fitting must be impossible in this process during inference.
    def nofit(*a,**kw):raise AssertionError('Inference fitted an estimator')
    monkeypatch.setattr(Ridge,'fit',nofit);monkeypatch.setattr(StandardScaler,'fit',nofit)
    q2=q.model_copy(update={'origins':[t(64).isoformat()]})
    out=ModelAssets(f).predict('a',mid,PredictFrozen(asset_id='actual',version_id='v1',request=q2))
    assert [r['prediction'] for r in out['result']['forecasts'] if r['entity']=='000']==pytest.approx(expected)
    assert out['result']['model_execution']=='frozen_weights_no_refit' and out['result']['fits']==[]
    assert all('actual' not in r for r in out['result']['forecasts'])
    rid=out['result_id'];page=m.rows('a','sequence',rid,0,2)
    assert page['total']==6 and page['next_offset']==2 and page['items'][0]['actual'] is None
    assert len(list(csv.DictReader(io.StringIO(m.csv('a',rid)))))==6
    assert len(m.list('a')['models'])==1 and len(m.list('a')['results'])==2
    with pytest.raises(KeyError):m.model('b',mid)
    with pytest.raises(KeyError):m.result('b',rid)
    with pytest.raises(FoundationError,match='precedes'):m.predict('a',mid,PredictFrozen(asset_id='actual',version_id='v1',request=q2.model_copy(update={'origins':[t(55).isoformat()]})))
    with pytest.raises(FoundationError,match='contract'):m.predict('a',mid,PredictFrozen(asset_id='actual',version_id='v1',request=q2.model_copy(update={'context_steps':11})))
    with f.catalog._db() as db:
        doc=fit['model'];doc['state']['coef'][0][0]+=1;db.execute('UPDATE df_model_artifacts SET document=? WHERE model_id=?',(json.dumps(doc),mid))
    with pytest.raises(FoundationError,match='checksum'):m.model('a',mid)
    with pytest.raises(FoundationError,match='checksum'):m.result('a',rid)


def test_api_registry_and_source_tampering(tmp_path):
    f,q,s=setup(tmp_path,inference=True);a=FastAPI();a.include_router(create_data_foundation_router(f));c=TestClient(a)
    root='/api/v1/projects/a/data-foundation';path=root+'/assets/actual/versions/v1/'
    p={'request':q.model_dump(mode='json'),'confirm':False};assert c.post(path+'freeze-ridge',json=p).status_code==422
    p['confirm']=True;r=c.post(path+'freeze-ridge',json=p);assert r.status_code==200,r.text;mid=r.json()['model_id']
    pred=c.post(root+'/model-assets/'+mid+'/predict',json={'asset_id':'actual','version_id':'v1','request':p['request']});assert pred.status_code==200,pred.text
    rid=pred.json()['result_id'];assert c.get(root+'/model-results/'+rid).status_code==200
    assert c.get(root+'/model-result-rows',params={'kind':'sequence','reference':rid,'limit':3}).json()['next_offset']==3
    assert c.get(root+'/model-results/'+rid+'/csv').status_code==200
    assert c.get(root.replace('/a/','/b/')+'/model-results/'+rid).status_code==404
    s.files['actual'][0].write_text('tampered')
    assert c.get(root+'/model-assets/'+mid).status_code==422
    assert c.get(root+'/model-results/'+rid).status_code==422


def test_comparison_result_round_trip(tmp_path):
    from timepilot.data_foundation.sequence_planning import plan,compare,SequencePlanRequest,SequenceComparisonRequest
    f,q,_=setup(tmp_path);q=q.model_copy(update={'models':['last_value','multioutput_ridge'],'future':None,'seasonal_period':None})
    p=SequencePlanRequest(template=q,calibration_as_of=t(55,3).isoformat());preview=plan(f,'a','actual','v1',p)
    r=compare(f,'a','actual','v1',SequenceComparisonRequest(plan=p,expected_plan_sha256=preview['plan_sha256']))
    m=ModelAssets(f);rid=m.save_result('a','comparison',r);page=m.rows('a','comparison',rid,0,200)
    assert page['total']==sum(len(v['result']['forecasts']) for v in r['runs'] if v['status']=='computed')
    assert all(x['scope']=='development_backtest' and x['variant'] for x in page['items'])
    assert m.save_result('a','comparison',r)==rid
    from timepilot.data_foundation.result_workbench import ResultSelection, page as slice_page, lineage
    sel=ResultSelection(kind='comparison',reference=rid)
    result=slice_page(m,'a',sel);assert result['manifest']['rows']==sum(len(v['result']['forecasts']) for v in r['runs'] if v['status']=='computed')
    assert all(g['variant'] for g in result['groups'])
    assert lineage(m,'a',sel,result['items'][0]['prediction_id'])['lineage']['prediction']['prediction']==result['items'][0]['prediction']



def test_browser_freeze_and_reuse(tmp_path):
    import shutil
    from pathlib import Path
    playwright=pytest.importorskip('playwright.sync_api');binary=shutil.which('chromium') or shutil.which('chromium-browser')
    if not binary:pytest.skip('System Chromium absent')
    f,q,_=setup(tmp_path,inference=True);q=q.model_copy(update={'future':None});app=FastAPI();app.include_router(create_data_foundation_router(f));client=TestClient(app)
    base='/api/v1/projects/a/data-foundation';end=base+'/assets/actual/versions/v1/'
    def response(r):
        assert r.is_success,r.text
        return r.json()
    with playwright.sync_playwright() as p:
        b=p.chromium.launch(executable_path=binary,headless=True,args=['--no-sandbox','--disable-dev-shm-usage'])
        try:
            page=b.new_page();page.set_default_timeout(10000);page.set_content('<main id="seq"></main>')
            page.expose_binding('models',lambda _:response(client.get(base+'/sequence-models')))
            page.expose_binding('context',lambda _:response(client.get(end+'sequence-context')))
            page.expose_binding('freeze',lambda _,a:response(client.post(end+'freeze-ridge',json=a)))
            page.expose_binding('preflight',lambda _,a:response(client.post(end+'sequence-preflight',json=a)))
            page.expose_binding('listModels',lambda _:response(client.get(base+'/model-assets')))
            page.expose_binding('getModel',lambda _,i:response(client.get(base+'/model-assets/'+i)))
            page.expose_binding('predict',lambda _,i,a:response(client.post(base+'/model-assets/'+i+'/predict',json={'asset_id':'actual','version_id':'v1','request':a})))
            page.expose_binding('rows',lambda _,k,i:response(client.get(base+'/model-result-rows',params={'kind':k,'reference':i,'limit':20})))
            page.add_script_tag(content=(Path(__file__).resolve().parents[1]/'src/timepilot/static/sequence-forecast-ui.js').read_text())
            page.evaluate("TimePilotSequenceForecast.mount(document.querySelector('#seq'),()=>models(),()=>context(),()=>{},()=>{},()=>{},null,null,{preflight:a=>preflight(a),list:()=>listModels(),model:i=>getModel(i),freeze:a=>freeze(a),predict:(i,a)=>predict(i,a),rows:(k,i)=>rows(k,i)})")
            page.locator('[data-seq-open]').click();page.locator('[data-seq-mode]').select_option('future_inference');page.locator('[data-seq-entities]').fill('000,001');page.locator('[data-seq-start]').fill(q.history_start_at);page.locator('[data-seq-origins]').fill(q.origins[0]);page.locator('[data-seq-delay]').fill('7200');page.locator('[data-seq-window]').fill('10');page.locator('[data-seq-horizons]').fill('1,3,7');page.locator('[data-seq-model][value=last_value]').uncheck();page.locator('[data-seq-model][value=multioutput_ridge]').check()
            page.locator('[data-seq-preview]').click();page.wait_for_function("document.querySelector('[data-seq-result]').textContent.includes('输入预检通过')")
            page.get_by_text('模型版本与历史结果',exact=True).click();page.locator('[data-seq-freeze-confirm]').check();page.locator('[data-seq-freeze]').click();page.wait_for_function("document.querySelector('[data-seq-frozen]').value.length===64")
            page.locator('[data-seq-predict-frozen]').click();page.wait_for_function("document.querySelector('[data-seq-result]').textContent.includes('无重新拟合')")
            page.locator('[data-seq-registry]').click();page.wait_for_function("document.querySelector('[data-seq-saved-result]').options.length===3")
            page.locator('[data-seq-saved-result]').select_option(index=1);page.locator('[data-seq-read-result]').click();page.wait_for_function("document.querySelectorAll('[data-seq-registry-result] tbody tr').length===6")
        finally:b.close()
