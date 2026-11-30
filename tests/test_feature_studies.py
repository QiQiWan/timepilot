import csv
import threading
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.data_foundation.contracts import FeatureRule,TaskViewInput,FoundationError
from timepilot.data_foundation.feature_studies import (FeatureStudies,StudyRequest,StudySubmission,FinalConfirmation,
    _source,_membership,_arrays,_select,make_plan,develop,evaluate_final)
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.model_bridge import TaskViewModelBridge
from timepilot.modeling_workflow import ModelingWorkbench
from timepilot.model_task_store import ModelTaskStore
from timepilot.model_task_execution import ModelTaskRunService
from test_fixed_horizon_v0423 import setup
from test_data_foundation_v0411 import linked


def build(tmp_path):
    f,catalog,rows,req,spec=setup(tmp_path)
    spec=TaskViewInput.model_validate({**spec.model_dump(),'features':[
        FeatureRule(name='x_now',source_alias='series',operation='direct',column='x'),
        FeatureRule(name='median_y',source_alias='series',operation='history_median',column='value',lookback_seconds=7*86400),
        FeatureRule(name='range_y',source_alias='series',operation='history_range',column='value',lookback_seconds=7*86400)]})
    vid=f.publish_view('a',spec)['view_id'];queue=FeatureStudies(f)
    return f,catalog,vid,queue


def request():
    return StudyRequest(baseline=['x_now'],candidates=['median_y','range_y'],ablation_groups={'variation':['range_y']},policy={'rank_method':'spearman','max_selected':1})


def test_split_frozen_and_purged(tmp_path):
    f,_,vid,q=build(tmp_path);r=request();preview=q.preview('a',vid,r)
    v,rows,ids=_source(f,'a',vid);info,dev,test,folds=_membership(v,rows,ids,r)
    assert info['mode']=='forward_time' and info['purged_unmatured']['rows']==2
    assert info['final_test']['rows']==26 and len(dev)==98
    for tr,va,c in folds:
        assert not(set(tr+va)&set(test));assert max(rows[i]['label_mature_at'] for i in tr)<=c
    assert preview['plan']['membership']==info
    # Values/labels are ignored when choosing the holdout and its inner folds.
    for i in test: rows[i]['target']='INVALID';rows[i]['median_y']='INVALID'
    assert _membership(v,rows,ids,r)[0]==info
    tr,va,_=folds[0];x,y=_arrays(rows,tr,r.baseline+r.candidates,r)
    assert _select(x,y,r)[1]['training_rows']==len(tr)
    with pytest.raises(FoundationError,match='Numeric target|numeric or missing'):_arrays(rows,test,r.baseline+r.candidates,r)
    with pytest.raises(FoundationError,match='nontechnical'):q.preview('a',vid,r.model_copy(update={'baseline':['target']}))


def test_real_durable_study_and_final(tmp_path,monkeypatch):
    f,catalog,vid,q=build(tmp_path);r=request()
    modeling=ModelingWorkbench.__new__(ModelingWorkbench);modeling.catalog=catalog;modeling.home=tmp_path/'modeling';modeling.home.mkdir();modeling._lock=threading.RLock();modeling.data_foundation=f
    tasks=ModelTaskStore(catalog,modeling);runs=ModelTaskRunService(tasks,modeling);bridge=TaskViewModelBridge(f,tasks,runs)
    app=FastAPI();app.include_router(create_data_foundation_router(f,bridge,feature_studies=q));c=TestClient(app)
    url=f'/api/v1/projects/a/data-foundation/task-views/{vid}/feature-study'
    res=c.post(url+'/preview',json=r.model_dump());assert res.status_code==200,res.text;p=res.json()
    assert c.post(url,json={'request':r.model_dump(),'plan_sha256':p['plan_sha256'],'confirm':True}).status_code==422
    payload={'request':r.model_dump(),'plan_sha256':p['plan_sha256'],'confirm':True,'confirm_test_not_used':True}
    response=c.post(url,json=payload);assert response.status_code==201,response.text;s=response.json();assert s['status']=='queued'
    assert c.post(url,json=payload).json()['study_id']==s['study_id']
    assert c.post(url+'/final',json={'development_sha256':'0'*64,'confirm':True}).status_code==422
    assert c.get(url.replace('/a/','/b/')).status_code==404
    # Guard the final partition: production development path must not parse its X/Y.
    from timepilot.data_foundation import feature_studies as mod
    orig=mod._arrays;v,rows,ids=_source(f,'a',vid);_,dev,test,_=_membership(v,rows,ids,r);test=set(test);access=[]
    def tracked(rows,indices,cols,req):
        access.append(set(indices));return orig(rows,indices,cols,req)
    monkeypatch.setattr(mod,'_arrays',tracked)
    # Reopen queue, exercise real isolated estimators and process-safe claim.
    assert FeatureStudies(f).work_once();s=c.get(url).json();assert s['status']=='development_ready',s
    assert all(not(test&i) for i in access);assert len(s['development']['variants'])==4
    assert all(len(v['folds'])==2 for v in s['development']['variants']);assert s['development']['final_test_evaluated'] is False
    assert 'final' not in s and s['done']==8
    e=c.get(url+'/evidence?variant_id=selected&fold=1&limit=200').json()
    assert e['total']==len(e['items']) and e['prediction_sha256']==s['development']['variants'][2]['folds'][0]['prediction_sha256']
    assert e['metrics']['mae']==pytest.approx(sum(abs(x['actual']-x['prediction']) for x in e['items'])/len(e['items']),abs=1e-6)
    assert not({x['sample_id'] for x in e['items']}&{ids[i] for i in test})
    from timepilot.data_foundation.model_assets import ModelAssets
    common=ModelAssets(f,bridge).rows('a','study_development',vid,variant='selected',fold=1)
    assert common['evidence_sha256']==e['prediction_sha256'] and common['items'][0]['actual']==e['items'][0]['actual']
    assert common['items'][0]['scope']=='study_development'
    with pytest.raises(KeyError):ModelAssets(f,bridge).rows('a','study_final',vid)
    assert c.post(url+'/final',json={'development_sha256':'0'*64,'confirm':True}).status_code==422
    confirm={'development_sha256':s['development_sha256'],'confirm':True}
    assert c.post(url+'/final',json=confirm).json()['status']=='final_queued'
    assert FeatureStudies(f).work_once();done=c.get(url).json();assert done['status']=='completed',done
    assert len(done['final']['predictions'])==26 and done['final']['features']==s['development']['frozen_features']
    # The actual final estimator state was produced by the same isolated fit,
    # then persisted atomically with its predictions. Reuse it without fitting.
    from timepilot.data_foundation.frozen_study import metadata, infer, FrozenStudyInput
    from timepilot.model_fit_isolation import fit_fold
    import timepilot.model_fit_isolation as isolation
    import numpy as np
    cols=done['final']['features'];indices={ids[i]:i for i in test};ordered=[indices[p['sample_id']] for p in done['final']['predictions']]
    xx,_=orig(rows,ordered,cols,r)
    meta=metadata(f,'a',vid);assert meta['state_sha256']==done['final']['model_state_sha256'] and 'model_state' not in done['final']
    monkeypatch.setattr(isolation,'fit_fold',lambda *a,**k:pytest.fail('Frozen preview fitted a model'))
    payload={'expected_state_sha256':meta['state_sha256'],'features':cols,'rows':[[None if np.isnan(v) else float(v) for v in x] for x in xx],'confirm_precomputed_features':True}
    response=c.post(f'/api/v1/projects/a/data-foundation/task-views/{vid}/frozen-study/predict',json=payload);assert response.status_code==200,response.text
    assert response.json()['predictions']==pytest.approx([p['prediction'] for p in done['final']['predictions']],abs=1e-9)
    assert response.json()['scope']=='precomputed_x_preview_not_pit_verified'
    assert c.post(f'/api/v1/projects/a/data-foundation/task-views/{vid}/frozen-study/predict',json={**payload,'expected_state_sha256':'0'*64}).status_code==422
    assert c.post(f'/api/v1/projects/a/data-foundation/task-views/{vid}/frozen-study/predict',json={**payload,'confirm_precomputed_features':False}).status_code==422
    assert c.get(f'/api/v1/projects/b/data-foundation/task-views/{vid}/frozen-study').status_code==404
    monkeypatch.setattr(isolation,'fit_fold',fit_fold)

    final_page=ModelAssets(f,bridge).rows('a','study_final',vid)
    assert final_page['total']==26 and final_page['evidence_sha256']==done['final']['predictions_sha256']
    assert final_page['items'][0]['scope']=='study_final'
    with pytest.raises(FoundationError,match='evidence changed'):ModelAssets(f,bridge).rows('a','study_final',vid,expected_evidence_sha256='0'*64)
    assert c.post(url+'/final',json=confirm).json()['final_sha256']==done['final_sha256'];assert not q.work_once()
    assert set(p['sample_id'] for p in done['final']['predictions'])=={ids[i] for i in test}
    assert done['final']['metrics']['mae']==pytest.approx(sum(abs(p['actual']-p['prediction']) for p in done['final']['predictions'])/26,abs=1e-6)
    r2=r.model_copy(update={'model':'forest'});p2=q.preview('a',vid,r2)
    with pytest.raises(FoundationError,match='frozen study'):q.submit('a',vid,StudySubmission(request=r2,plan_sha256=p2['plan_sha256'],confirm=True,confirm_test_not_used=True))


def test_group_partition_and_interrupted_final(tmp_path):
    # Metadata-only group partition: hold out whole groups with no Y inspection.
    r=request();rows=[{'entity_id':f'g{i//20}'} for i in range(200)];ids=[f'{i:032x}' for i in range(200)]
    info,dev,test,folds=_membership({'anchor_kind':'row_independent','group_key_confirmed':True},rows,ids,r)
    assert info['mode']=='heldout_entities';assert not ({rows[i]['entity_id'] for i in dev}&{rows[i]['entity_id'] for i in test})
    for tr,va,_ in folds: assert not ({rows[i]['entity_id'] for i in tr}&{rows[i]['entity_id'] for i in va})
    f,catalog,vid,q=build(tmp_path);p=q.preview('a',vid,r)
    q.submit('a',vid,StudySubmission(request=r,plan_sha256=p['plan_sha256'],confirm=True,confirm_test_not_used=True))
    with catalog._db() as db:db.execute("UPDATE df_feature_studies SET status='final_running'")
    assert not q.work_once();assert q.get('a',vid)['status']=='failed'
    assert 'cannot be repeated' in q.get('a',vid)['error']


def test_real_grouped_classification_study(linked):
    from test_data_foundation_v0417 import build_static
    f,_,_,spec=build_static(linked,n=240,label=True,grouped=True)
    vid=f.publish_view('a',spec)['view_id'];q=FeatureStudies(f)
    r=StudyRequest(baseline=['temp'],candidates=['pressure'],task_kind='tabular_classification',positive_label='1',negative_label='0',model='forest',policy={'rank_method':'f_score','max_selected':1})
    p=q.preview('a',vid,r);assert p['plan']['membership']['mode']=='heldout_entities'
    assert p['plan']['membership']['final_group_count']==1
    q.submit('a',vid,StudySubmission(request=r,plan_sha256=p['plan_sha256'],confirm=True,confirm_test_not_used=True))
    assert q.work_once();s=q.get('a',vid);assert s['status']=='development_ready',s
    q.confirm_final('a',vid,FinalConfirmation(development_sha256=s['development_sha256'],confirm=True));assert q.work_once();s=q.get('a',vid)
    assert s['status']=='completed',s
    from sklearn.metrics import average_precision_score
    records=s['final']['predictions'];assert len(records)==60
    from timepilot.data_foundation.model_assets import ModelAssets
    from timepilot.data_foundation.result_workbench import ResultSelection, directory, options, page, lineage
    registry=ModelAssets(f)
    assert {v['kind'] for v in directory(registry,'a')['items']}=={'study_development','study_final'}
    choices=options(registry,'a','study_final',vid,s['final_sha256'])['choices']
    sel=ResultSelection(kind='study_final',reference=vid,expected_evidence_sha256=choices[0]['evidence_sha256'])
    result=page(registry,'a',sel);assert result['manifest']['rows']==60
    assert result['groups'][0]['metrics']['average_precision']==pytest.approx(average_precision_score([x['actual'] for x in records],[x['prediction'] for x in records]))
    assert lineage(registry,'a',sel,result['items'][0]['prediction_id'])['lineage']['sample_lineage']['sample_id']==result['items'][0]['sample_id']

    assert s['final']['metrics']['average_precision']==pytest.approx(average_precision_score([x['actual'] for x in records],[x['prediction'] for x in records]),abs=1e-7)


def test_browser_study_plan_and_confirmation(tmp_path):
    import json,shutil
    from pathlib import Path
    from timepilot.data_foundation.contracts import WorkflowDraftInput
    playwright=pytest.importorskip('playwright.sync_api')
    binary=shutil.which('chromium') or shutil.which('chromium-browser')
    if not binary:pytest.skip('System Chromium absent')
    f,catalog,vid,q=build(tmp_path);v=f.view('a',vid);bundle=f.bundle('a',v['bundle_id'])
    f.save_workflow_draft('a',WorkflowDraftInput(reviewed=[{'binding':a,'label':a['alias']} for a in bundle['assets']],
        relations=[{**r,'selected':True} for r in bundle['relations']],bundle_id=bundle['bundle_id'],view_id=vid,stage=3))
    modeling=ModelingWorkbench.__new__(ModelingWorkbench);modeling.catalog=catalog;modeling.home=tmp_path/'modeling';modeling.home.mkdir();modeling._lock=threading.RLock();modeling.data_foundation=f
    tasks=ModelTaskStore(catalog,modeling);runs=ModelTaskRunService(tasks,modeling);bridge=TaskViewModelBridge(f,tasks,runs)
    app=FastAPI();app.include_router(create_data_foundation_router(f,bridge,feature_studies=q));client=TestClient(app)
    def dispatch(_source,url,opts):
        if url.endswith('/data-catalog'):return {'assets':[{'asset_id':a['asset_id'],'version_id':a['version_id'],'kind':'generic_table','name':a['alias']} for a in bundle['assets']]}
        body=json.loads(opts['body']) if opts.get('body') else None
        r=client.request(opts.get('method','GET'),'/api/v1'+url,json=body)
        return r.json() if r.is_success else {'_http_error':str(r.status_code)+' '+r.text}
    with playwright.sync_playwright() as p:
        browser=p.chromium.launch(executable_path=binary,headless=True,args=['--no-sandbox','--disable-dev-shm-usage'])
        try:
            page=browser.new_page(viewport={'width':1280,'height':900});page.set_default_timeout(8000)
            page.expose_binding('backend',dispatch);page.set_content('<!doctype html><main id="root"></main>')
            page.add_script_tag(content=(Path(__file__).resolve().parents[1]/'src/timepilot/static/data-foundation-ui.js').read_text())
            page.evaluate('''() => {const root=document.querySelector('#root');const api=window.TimePilotDataFoundation;root.addEventListener('click',e=>api.click(e));root.addEventListener('submit',e=>api.submit(e));root.addEventListener('change',e=>api.change(e));window.start=()=>api.render({root,req:async(url,opts={})=>{const r=await window.backend(url,opts);if(r._http_error)throw Error(r._http_error);return r;},toast(){}},'a');return window.start();}''')
            page.locator('.tp-df-study summary').click()
            page.locator('[data-study-col="x_now"] [data-study-role]').select_option('base')
            page.locator('[data-study-col="median_y"] [data-study-role]').select_option('candidate')
            page.locator('[data-study-col="range_y"] [data-study-role]').select_option('candidate')
            page.locator('[data-study-col="range_y"] [data-study-ablation]').select_option('组1')
            page.locator('[data-df="study-recommend"]').click()
            page.wait_for_function("document.querySelector('#tp-df-study-recommendation').textContent.includes('未拟合模型')")
            page.locator('[data-study-preprocessing][value=robust]').check()
            page.locator('[data-df="study-preview"]').click()
            page.locator('[data-df="study-submit"]').wait_for()
            assert '最终留出 26 行' in page.locator('#tp-df-study-preview').inner_text()
            assert 'preprocess_robust' in page.locator('#tp-df-study-preview').inner_text()
            page.locator('[data-df="study-submit"]').click()
            page.wait_for_function("document.querySelector('#tp-df-message').textContent.includes('人工确认')")
            assert q.get('a',vid)['status']=='not_created'
            page.locator('[data-study-confirm]').check();page.locator('[data-study-unseen]').check()
            page.locator('[data-df="study-submit"]').click()
            page.wait_for_function("document.querySelector('#tp-df-study-state').textContent.includes('排队')")
            assert q.get('a',vid)['status']=='queued';assert page.locator('#tp-df-study-config').is_hidden()
            page.evaluate('window.start()');page.locator('.tp-df-study summary').click();page.locator('[data-df="study-refresh"]').click()
            page.wait_for_function("document.querySelector('#tp-df-study-state').textContent.includes('排队')")
            assert page.locator('#tp-df-study-config').is_hidden()
            page.locator('[data-df="workspace-area"][data-area="overview"]').click()
            page.get_by_role('button',name='刷新任务目录',exact=True).click()
            page.wait_for_function("document.querySelector('#tp-df-task-index').textContent.includes('特征实验')")
        finally:browser.close()


def test_same_cohort_cannot_reopen_test(tmp_path):
    f,catalog,vid,q=build(tmp_path);r=request();p=q.preview('a',vid,r)
    q.submit('a',vid,StudySubmission(request=r,plan_sha256=p['plan_sha256'],confirm=True,confirm_test_not_used=True))
    import json
    with catalog._db() as db:doc=json.loads(db.execute('SELECT document FROM df_task_views WHERE view_id=?',(vid,)).fetchone()['document'])
    spec=TaskViewInput.model_validate(doc['identity']['spec']);spec=spec.model_copy(update={'features':list(reversed(spec.features))})
    other=f.publish_view('a',spec)['view_id'];assert other!=vid
    p2=q.preview('a',other,r);assert p2['plan']['cohort_sha256']==p['plan']['cohort_sha256']
    with pytest.raises(FoundationError,match='cohort already'):
        q.submit('a',other,StudySubmission(request=r,plan_sha256=p2['plan_sha256'],confirm=True,confirm_test_not_used=True))


@pytest.mark.parametrize('ordinary_first',[True,False])
def test_study_and_ordinary_queue_are_mutually_exclusive(tmp_path,ordinary_first):
    f,catalog,vid,q=build(tmp_path)
    modeling=ModelingWorkbench.__new__(ModelingWorkbench);modeling.catalog=catalog;modeling.home=tmp_path/'modeling';modeling.home.mkdir();modeling._lock=threading.RLock();modeling.data_foundation=f
    tasks=ModelTaskStore(catalog,modeling);runs=ModelTaskRunService(tasks,modeling);bridge=TaskViewModelBridge(f,tasks,runs)
    from timepilot.data_foundation.contracts import ViewModelRequest
    from timepilot.model_task_store import ModelTaskConflict
    r=request();p=q.preview('a',vid,r)
    submission=StudySubmission(request=r,plan_sha256=p['plan_sha256'],confirm=True,confirm_test_not_used=True)
    def ordinary():
        return bridge.register_task('a',vid,ViewModelRequest(name='Ordinary full view',features=['x_now'],validation_kind='rolling_origin',folds=2,confirm_target=True,confirm_availability=True,confirm_split=True,queue_after_approval=True))
    if ordinary_first:
        assert ordinary()['status']=='queued'
        with pytest.raises(FoundationError,match='Existing ordinary'):q.submit('a',vid,submission)
    else:
        assert q.submit('a',vid,submission)['status']=='queued'
        with pytest.raises(ModelTaskConflict,match='reserved this signed source'):ordinary()
        with catalog._db() as db:assert db.execute('SELECT COUNT(*) FROM model_task_runs').fetchone()[0]==0
