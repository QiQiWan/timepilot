"""Review exact evidence and reuse evaluated classifier policy without fitting."""
import json
from pathlib import Path
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.data_foundation.contracts import AssetSemantic, FieldRule, AssetBinding, DatasetBundleInput, TaskViewInput, FeatureRule, content_sha
from timepilot.data_foundation.feature_studies import FeatureStudies, StudyRequest, StudySubmission, FinalConfirmation
from timepilot.data_foundation.frozen_study import FrozenStudyInput
from timepilot.data_foundation.raw_frozen import RawFrozenInput
from timepilot.data_foundation.maintenance_review import MaintenanceReview
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.service import DataFoundationService
from test_data_foundation_v0411 import Project,Sources
from test_external_frozen_evaluation import add_version


def test_prospective_review_and_rollback(tmp_path,monkeypatch):
    from test_release_v04232 import test_profile_and_comparison
    test_profile_and_comparison(tmp_path,monkeypatch,prospective_review=True)


def test_frozen_classification_inference_http(tmp_path,monkeypatch):
    from sklearn.linear_model import LogisticRegression
    from scipy.special import expit
    rng=np.random.default_rng(433)
    f=DataFoundationService(Project(tmp_path),Sources(tmp_path))
    rows=[]
    for i in range(500):
        x=float(rng.normal());z=float(rng.normal());y=int(rng.random()<expit(2*x+z-1.3))
        rows.append({'id':f'R{i:04}','x':str(x),'z':str(z),'flag':str(y)})
    f.platform.add('series',rows)
    sem=AssetSemantic(asset_id='series',version_id='v1',shapes=['table'],grain='independent reviewed synthetic sample',fields=[FieldRule(source_column=k,status='confirmed',semantic_type='identifier' if k=='id' else 'label' if k=='flag' else 'measurement',physical_type='text' if k in ('id','flag') else 'number') for k in rows[0]],primary_key=['id'],availability='reviewed_static',confirmed=True,review_note='Synthetic features were recorded before outcomes')
    sig=f.register_semantic('a',sem)['semantic_sha256'];b=f.create_bundle('a',DatasetBundleInput(name='Independent table',confirm=True,assets=[AssetBinding(alias='series',asset_id='series',version_id='v1',semantic_sha256=sig)]))
    spec=TaskViewInput(bundle_id=b['bundle_id'],anchor_alias='series',anchor_kind='row_independent',anchor_id='id',target_column='flag',availability_review='X measurements were recorded before outcomes',features=[FeatureRule(name='raw_x',source_alias='series',column='x',operation='direct'),FeatureRule(name='raw_z',source_alias='series',column='z',operation='direct')],confirm=True)
    vid=f.publish_view('a',spec)['view_id'];queue=FeatureStudies(f)
    req=StudyRequest(baseline=['raw_x'],candidates=['raw_z'],task_kind='tabular_classification',positive_label='1',negative_label='0',operating_point={'false_negative_cost':5,'false_positive_cost':1,'calibrate':True})
    p=queue.preview('a',vid,req);queue.submit('a',vid,StudySubmission(request=req,plan_sha256=p['plan_sha256'],confirm=True,confirm_test_not_used=True));assert queue.work_once();dev=queue.get('a',vid);assert dev['status']=='development_ready',dev
    queue.confirm_final('a',vid,FinalConfirmation(development_sha256=dev['development_sha256'],confirm=True));assert queue.work_once();done=queue.get('a',vid);assert done['status']=='completed',done
    import threading
    from timepilot.modeling_workflow import ModelingWorkbench
    from timepilot.model_task_store import ModelTaskStore
    from timepilot.model_task_execution import ModelTaskRunService
    from timepilot.data_foundation.model_bridge import TaskViewModelBridge
    modeling=ModelingWorkbench.__new__(ModelingWorkbench);modeling.catalog=f.catalog;modeling.home=tmp_path/'modeling';modeling.home.mkdir();modeling._lock=threading.RLock();modeling.data_foundation=f
    tasks=ModelTaskStore(f.catalog,modeling);bridge=TaskViewModelBridge(f,tasks,ModelTaskRunService(tasks,modeling))
    app=FastAPI();app.include_router(create_data_foundation_router(f,bridge,feature_studies=queue));c=TestClient(app);base='/api/v1/projects/a/data-foundation';ep=base+'/task-views/'+vid+'/frozen-study'
    response=c.get(ep);assert response.status_code==200,response.text;meta=response.json();policy=meta['classification_policy'];assert policy['policy_sha256']==content_sha({k:v for k,v in policy.items() if k!='policy_sha256'})
    op=dev['development']['classification_operating_point'];assert op['status']=='ready' and policy['development_policy_sha256']==content_sha(op)
    monkeypatch.setattr(LogisticRegression,'fit',lambda *a,**k:pytest.fail('Frozen inference refit'))
    new=[{'id':f'N{i:04}','x':str(rng.normal()),'z':str(rng.normal()),'flag':''} for i in range(80)]
    bind,_=add_version(f,'a',sem.model_copy(update={'version_id':'v2'}),new,tmp_path)
    b2=f.create_bundle('a',DatasetBundleInput(name='No labels',confirm=True,assets=[bind]));q={'bundle_id':b2['bundle_id'],'expected_state_sha256':meta['state_sha256'],'source_rows':list(range(1,81)),'confirm':True}
    raw=c.post(ep+'/predict-source',json=q);assert raw.status_code==200,raw.text;raw=raw.json();assert 'classification_policy' not in raw
    bad=c.post(ep+'/predict-source',json={**q,'expected_policy_sha256':'0'*64});assert bad.status_code==422,bad.text
    adj=c.post(ep+'/predict-source',json={**q,'expected_policy_sha256':policy['policy_sha256']});assert adj.status_code==200,adj.text;adj=adj.json()
    assert adj['classification_policy']==policy and raw['result_sha256']!=adj['result_sha256']
    p=np.array([i['prediction'] for i in raw['items']]);np.testing.assert_array_equal(p,[i['prediction'] for i in adj['items']])
    cal=op['calibration'];a=np.clip(p,1e-6,1-1e-6);expected=expit(cal['slope']*(np.log(a)-np.log1p(-a))+cal['intercept']) if cal else p
    np.testing.assert_allclose(expected,[i['adjusted_score'] for i in adj['items']],rtol=0,atol=1e-13);labels=['1' if a>=op['threshold'] else '0' for a in expected];assert labels==[i['predicted_label'] for i in adj['items']]
    read=c.get(base+'/frozen-source-results/'+adj['result_sha256']);assert read.status_code==200,read.text;assert read.json()==adj
    import csv,io
    export=base+'/frozen-source-results/'+adj['result_sha256']+'/classification.csv'
    response=c.get(export,params={'expected_policy_sha256':policy['policy_sha256']});assert response.status_code==200,response.text
    exported=list(csv.DictReader(io.StringIO(response.text)));assert len(exported)==80 and [x['predicted_label'] for x in exported]==labels
    np.testing.assert_array_equal([float(x['prediction']) for x in exported],p)
    np.testing.assert_allclose([float(x['adjusted_score']) for x in exported],expected,atol=1e-13)
    assert all(x['policy_sha256']==policy['policy_sha256'] and x['result_sha256']==adj['result_sha256'] for x in exported)
    assert c.get(export,params={'expected_policy_sha256':'0'*64}).status_code==422
    assert c.get(export.replace('/a/','/b/'),params={'expected_policy_sha256':policy['policy_sha256']}).status_code==404
    preview={'expected_state_sha256':meta['state_sha256'],'features':meta['features'],'rows':[[x['features'][k] for k in meta['features']] for x in adj['items']],'confirm_precomputed_features':True,'expected_policy_sha256':policy['policy_sha256']}
    r=c.post(ep+'/predict',json=preview);assert r.status_code==200,r.text;np.testing.assert_allclose(r.json()['adjusted_scores'],expected,atol=1e-13);assert r.json()['predicted_labels']==labels
    assert c.post(ep+'/predict',json={**preview,'expected_policy_sha256':'0'*64}).status_code==422
    assert c.get(ep.replace('/a/','/b/')).status_code==404
    assert c.post(ep+'/predict-source',json={**q,'expected_policy_sha256':policy['policy_sha256']}).json()==adj
    with f.catalog._db() as db:
        bad={**adj,'items':[dict(x) for x in adj['items']]};bad['items'][0]['predicted_label']='9';bad.pop('result_sha256');bid=content_sha(bad);bad['result_sha256']=bid
        db.execute('INSERT INTO df_raw_frozen_results VALUES(?,?,?,?,?)',('a',bid,'local',json.dumps(bad), '2025-01-01'))
    assert c.get(base+'/frozen-source-results/'+bid).status_code==422
    print('FROZEN_POLICY_RECEIPT '+json.dumps({'rows':len(labels),'calibration':cal,'threshold':op['threshold'],'max_abs_difference':float(np.max(np.abs(expected-[i['adjusted_score'] for i in adj['items']]))),'raw_scores_unchanged':True,'positive_predictions':labels.count('1')},ensure_ascii=False),flush=True)


def test_schema():
    root=Path(__file__).resolve().parents[1]/'contracts/data_foundation'
    for n,c in [('forecast_maintenance_review',MaintenanceReview),('frozen_study_input',FrozenStudyInput),('raw_frozen_input',RawFrozenInput)]:assert json.loads((root/(n+'.schema.json')).read_text())==c.model_json_schema()
