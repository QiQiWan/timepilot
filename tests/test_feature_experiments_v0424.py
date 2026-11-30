import threading
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.data_foundation.contracts import TaskViewInput,FeatureRule,ViewModelRequest,FoundationError
from timepilot.data_foundation.model_bridge import TaskViewModelBridge
from timepilot.data_foundation.feature_experiments import FeatureComparisonInput,compare,list_runs
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.modeling_workflow import ModelingWorkbench
from timepilot.model_task_store import ModelTaskStore
from timepilot.model_task_execution import ModelTaskRunService
from test_fixed_horizon_v0423 import setup


def test_real_same_fold_feature_experiments_and_advanced_windows(tmp_path):
    f,catalog,rows,req,spec=setup(tmp_path)
    ops=[FeatureRule(name='x_now',source_alias='series',operation='direct',column='x'),
         FeatureRule(name='median_y',source_alias='series',operation='history_median',column='value',lookback_seconds=7*86400),
         FeatureRule(name='range_y',source_alias='series',operation='history_range',column='value',lookback_seconds=7*86400)]
    spec=TaskViewInput.model_validate({**spec.model_dump(),'features':ops})
    preview=f.preview_view('a',spec)
    assert preview['sample_rows'][0]['range_y'] is None
    assert preview['sample_rows'][2]['median_y']==float(rows[0]['value'])
    assert preview['sample_rows'][4]['range_y']==pytest.approx(float(rows[2]['value'])-float(rows[0]['value']))
    assert preview['feature_profile'][0]['distribution']['rows']==126
    view=f.publish_view('a',spec);vid=view['view_id']
    modeling=ModelingWorkbench.__new__(ModelingWorkbench);modeling.catalog=catalog;modeling.home=tmp_path/'modeling';modeling.home.mkdir();modeling._lock=threading.RLock();modeling.data_foundation=f
    tasks=ModelTaskStore(catalog,modeling);runs=ModelTaskRunService(tasks,modeling);bridge=TaskViewModelBridge(f,tasks,runs)
    def train(name,features,folds=2):
        q=bridge.register_task('a',vid,ViewModelRequest(name=name,features=features,validation_kind='rolling_origin',folds=folds,confirm_target=True,confirm_availability=True,confirm_split=True,queue_after_approval=True))
        assert q['status']=='queued',q;assert runs.work_once();r=runs.get('a',q['run']['run_id']);assert r['state']=='succeeded',r
        return r
    base=train('Only current X',['x_now']);variant=train('With historical X',['x_now','median_y','range_y'])
    app=FastAPI();app.include_router(create_data_foundation_router(f,bridge));client=TestClient(app)
    url=f'/api/v1/projects/a/data-foundation/task-views/{vid}/feature-experiments'
    listed=client.get(url+'/runs');assert listed.status_code==200,listed.text;assert len(listed.json()['runs'])==2
    req=FeatureComparisonInput(baseline_run_id=base['run_id'],candidate_run_id=variant['run_id'],model='linear')
    resp=client.post(url+'/compare',json=req.model_dump());assert resp.status_code==200,resp.text
    result=resp.json();assert result['status']=='verified' and len(result['folds'])==2
    assert result['added_features']==['median_y','range_y'] and result['removed_features']==[]
    assert result['mean_improvement']==pytest.approx(base['result']['summary']['linear']['mae']-variant['result']['summary']['linear']['mae'],abs=1e-7)
    assert result==compare(bridge,'a',vid,req)
    assert client.post(url.replace('/a/','/b/')+'/compare',json=req.model_dump()).status_code==404
    with pytest.raises(FoundationError,match='different completed'):compare(bridge,'a',vid,req.model_copy(update={'candidate_run_id':base['run_id']}))
