"""Observed future Y is matched by exact entity/time, with real regression and fold evidence."""
import csv
from datetime import datetime,timedelta,timezone
import threading
import pytest
from timepilot.data_foundation.contracts import (AssetSemantic,FieldRule,AssetBinding,DatasetBundleInput,TaskViewInput,FeatureRule,ViewModelRequest,FoundationError)
from timepilot.data_foundation.feature_proposals import FeatureProposalInput,proposals
from timepilot.data_foundation.service import DataFoundationService
from timepilot.data_foundation.model_bridge import TaskViewModelBridge
from timepilot.modeling_workflow import ModelingWorkbench
from timepilot.model_task_store import ModelTaskStore
from timepilot.model_task_execution import ModelTaskRunService
from test_data_foundation_v0411 import Project,Sources


def setup(tmp_path,*,duplicate=False,late=False,explicit=False):
    catalog=Project(tmp_path);src=Sources(tmp_path);rows=[]
    start=datetime(2026,1,1,tzinfo=timezone.utc)
    for day in range(65):
        for i in range(2):
            t=start+timedelta(days=day)
            pub=t+timedelta(hours=1 if late and day==40 else 0)
            rows.append({'id':f'{i}-{day}','device':f'd{i}','event':t.isoformat(),'known':pub.isoformat(),'mature':pub.isoformat(),
                         'value':str(20+day/5+5*i+(day%7)), 'x':str(10+(day%5)+i)})
    if duplicate:rows.append({**rows[-1],'id':'duplicate'})
    src.add('series',rows)
    sem=AssetSemantic(asset_id='series',version_id='v1',shapes=['panel'],grain='one observed entity per day',record_mode='observed',
        fields=[FieldRule(source_column=k,status='confirmed',semantic_type='measurement' if k in ('value','x') else 'time' if k in ('event','known','mature') else 'identifier',physical_type='number' if k in ('value','x') else 'text',availability_role='observed' if k=='value' else 'unspecified') for k in rows[0]],
        entity_key='device',entity_namespace='equipment',primary_key=['id'],event_time='event',known_at='known',label_mature_at='mature' if explicit else None,time_zone='UTC',availability='known_time',confirmed=True,review_note='Synthetic observed publication clock reviewed')
    foundation=DataFoundationService(catalog,src);sig=foundation.register_semantic('a',sem)
    b=foundation.create_bundle('a',DatasetBundleInput(name='Observed series',confirm=True,assets=[AssetBinding(alias='series',asset_id='series',version_id='v1',semantic_sha256=sig['semantic_sha256'])]))
    req=FeatureProposalInput(bundle_id=b['bundle_id'],anchor_alias='series',anchor_id='id',decision_at='event',target_column='value',forecast_horizon_seconds=2*86400,lookback_seconds=7*86400)
    spec=TaskViewInput(bundle_id=b['bundle_id'],anchor_alias='series',anchor_id='id',decision_at='event',target_column='value',forecast_horizon_seconds=2*86400,training_cutoff=(start+timedelta(days=64,hours=23)).isoformat(),confirm=True,features=[FeatureRule(name='lag_y',source_alias='series',operation='history_last',column='value',lookback_seconds=7*86400)])
    return foundation,catalog,rows,req,spec


def test_exact_horizon_real_regression_and_lineage(tmp_path):
    f,catalog,rows,req,spec=setup(tmp_path)
    suggestions=proposals(f,'a',req)
    lag=next(FeatureRule.model_validate(x['rule']) for x in suggestions['candidates'] if x['rule']['operation']=='history_last' and x['rule']['column']=='value')
    direct=next(FeatureRule.model_validate(x['rule']) for x in suggestions['candidates'] if x['rule']['operation']=='direct' and x['rule']['column']=='x')
    spec=TaskViewInput.model_validate({**spec.model_dump(),'features':[lag,direct]})
    preview=f.preview_view('a',spec)
    assert preview['row_count']==126
    assert preview['forecast_contract']['target_exclusions']=={'forecast_target_missing_exact_time':4}
    assert preview['feature_profile'][0]['missing']==2
    published=f.publish_view('a',spec);v=f.view('a',published['view_id'])
    assert v['forecast_contract']['horizon_seconds']==172800 and v['forecast_contract']['target_availability']=='observed_event_and_publication'
    with (f.view_path('a',published['view_id'])/'data.csv').open(newline='') as handle:actual=list(csv.DictReader(handle))
    assert actual[0]['target']==rows[4]['value'] and actual[0]['target_at']==rows[4]['event']
    assert actual[1]['target']==rows[5]['value'] and actual[1]['entity_id']=='d1'
    assert actual[2][lag.name]==rows[0]['value']
    lineage=f.view('a',published['view_id'],sample_id=actual[0]['sample_id'])['sample_lineage']
    assert next(r for r in lineage['source_rows'] if r.get('relation')=='forecast_target')['source_row']==5
    modeling=ModelingWorkbench.__new__(ModelingWorkbench);modeling.catalog=catalog;modeling.home=tmp_path/'modeling';modeling.home.mkdir();modeling._lock=threading.RLock();modeling.data_foundation=f
    tasks=ModelTaskStore(catalog,modeling);runs=ModelTaskRunService(tasks,modeling);bridge=TaskViewModelBridge(f,tasks,runs)
    assert bridge.available_features('a',published['view_id'])['recommendation']['task_kind']=='tabular_regression'
    # The generic task store must also preserve the signed shifted-Y contract.
    from timepilot.model_task_spec import ModelTaskInput,TargetRole,FeatureRole,ValidationRole,TemporalRole
    from timepilot.model_task_store import ModelTaskError
    bad=ModelTaskInput(name='Unsafe direct store task',asset_id='dfv_'+published['view_id'],task_kind='tabular_regression',target=TargetRole(column='target'),features=[FeatureRole(column=lag.name)],validation=ValidationRole(kind='kfold'))
    with pytest.raises(ModelTaskError,match='forward temporal'):tasks.create('a',bad)
    bad_clock=bad.model_copy(update={'validation':ValidationRole(kind='temporal_holdout'),'time':TemporalRole(event_time_column='decision_at',decision_time_column='decision_at',timezone='UTC',label_maturity_lag_seconds=0,publication_lag_days=0)})
    with pytest.raises(ModelTaskError,match='signed time'):tasks.create('a',bad_clock)
    with pytest.raises(FoundationError,match='forward temporal'):bridge.register_task('a',published['view_id'],ViewModelRequest(name='bad split',features=[lag.name],validation_kind='leave_device_out'))
    queued=bridge.register_task('a',published['view_id'],ViewModelRequest(name='Horizon two day regression',features=[lag.name,direct.name],validation_kind='rolling_origin',folds=3,confirm_target=True,confirm_availability=True,confirm_split=True,queue_after_approval=True))
    assert queued['status']=='queued',queued
    assert runs.work_once();done=runs.get('a',queued['run']['run_id']);assert done['state']=='succeeded',done
    assert done['source_sha256']==published['data_sha256']
    from timepilot.data_foundation.task_index import list_tasks
    assert any(r['kind']=='tabular' and r['task_id']==done['run_id'] and r['state']=='succeeded' for r in list_tasks(f,'a')['items'])
    evidence=bridge.evaluation('a',published['view_id']);assert evidence['status']=='verified' and evidence['fold_count']==3


def test_duplicate_target_time_rejected(tmp_path):
    f,_,_,_,spec=setup(tmp_path,duplicate=True)
    with pytest.raises(FoundationError,match='Duplicate entity/event time'):f.preview_view('a',spec)


def test_explicit_late_label_purged_by_cutoff(tmp_path):
    f,_,_,_,spec=setup(tmp_path,late=True,explicit=True)
    spec=TaskViewInput.model_validate({**spec.model_dump(),'training_cutoff':'2026-02-10T00:00:00Z'})
    report=f.preview_view('a',spec)
    assert report['row_count']==76
    assert report['issues']['forecast_target_after_training_cutoff']==50
