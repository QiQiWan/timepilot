"""Current calendar, deterministic transforms, and nested evaluation contracts."""
import csv
from calendar import monthrange
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from threading import RLock
import numpy as np
import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.data_foundation.contracts import (AssetSemantic,FieldRule,AssetBinding,DatasetBundleInput,TaskViewInput,FeatureRule,CalendarHorizon,FoundationError,content_sha,ViewModelRequest)
from timepilot.data_foundation.forecast_calendar import calendar_target
from timepilot.data_foundation.feature_proposals import FeatureProposalInput,proposals
from timepilot.data_foundation.service import DataFoundationService
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.feature_transforms import transform_value
from timepilot.feature_search import inner_partition
from timepilot.feature_evaluation import _metrics
from test_data_foundation_v0411 import Project,Sources


def test_month_boundaries_and_timezone():
    zone=ZoneInfo('Asia/Shanghai');end=CalendarHorizon(months=1,alignment='month_end');start=CalendarHorizon(months=1,alignment='month_start')
    jan=datetime(2024,1,31,8,tzinfo=zone)
    assert calendar_target(jan,'Asia/Shanghai',end)==datetime(2024,2,29,0,tzinfo=timezone.utc)
    assert calendar_target(datetime(2024,2,29,8,tzinfo=zone),'Asia/Shanghai',end)==datetime(2024,3,31,0,tzinfo=timezone.utc)
    assert calendar_target(datetime(2025,12,1,tzinfo=zone),'Asia/Shanghai',start)==datetime(2026,1,1,tzinfo=zone)
    with pytest.raises(FoundationError,match='month boundary'):calendar_target(jan,'Asia/Shanghai',start)
    east=ZoneInfo('America/New_York')
    assert calendar_target(datetime(2025,3,1,12,tzinfo=east),'America/New_York',start)==datetime(2025,4,1,16,tzinfo=timezone.utc)
    with pytest.raises(FoundationError,match='ambiguous'):calendar_target(datetime(2026,10,1,1,30,tzinfo=east),'America/New_York',start)


def monthly(tmp_path):
    catalog=Project(tmp_path);sources=Sources(tmp_path);rows=[];zone=ZoneInfo('Asia/Shanghai')
    for m in range(60):
        y,mon=divmod(2020*12+m,12);mon+=1;t=datetime(y,mon,monthrange(y,mon)[1],8,tzinfo=zone)
        for e in range(3):rows.append(dict(id=f'{e}-{m}',entity=f'd{e}',event=t.isoformat(),known=t.isoformat(),y=str(30+m+e),x=str((m+e)%8),ratio=str((m+e)%7/10)))
    sources.add('monthly',rows);f=DataFoundationService(catalog,sources)
    sem=AssetSemantic(asset_id='monthly',version_id='v1',shapes=['panel'],grain='entity per month end',entity_key='entity',entity_namespace='devices',primary_key=['id'],event_time='event',known_at='known',time_zone='Asia/Shanghai',availability='known_time',record_mode='observed',confirmed=True,review_note='Synthetic monthly observations reviewed',fields=[FieldRule(source_column=k,status='confirmed',physical_type='number' if k in ('y','x','ratio') else 'text',semantic_type='measurement' if k in ('y','x','ratio') else 'time' if k in ('event','known') else 'identifier',availability_role='observed' if k in ('y','x','ratio') else 'unspecified',unit='1' if k=='ratio' else 'count' if k in ('x','y') else None) for k in rows[0]])
    sig=f.register_semantic('a',sem);bundle=f.create_bundle('a',DatasetBundleInput(name='Monthly sample',confirm=True,assets=[AssetBinding(alias='a',asset_id='monthly',version_id='v1',semantic_sha256=sig['semantic_sha256'])]))
    spec=TaskViewInput(bundle_id=bundle['bundle_id'],anchor_alias='a',anchor_id='id',decision_at='event',target_column='y',training_cutoff='2025-01-01T00:00:00Z',calendar_horizon=CalendarHorizon(months=1,alignment='month_end'),features=[FeatureRule(name='x',source_alias='a',operation='direct',column='x'),FeatureRule(name='zero',source_alias='a',operation='direct_zero_indicator',column='x'),FeatureRule(name='log_ratio',source_alias='a',operation='direct_log1p',column='ratio')],confirm=True)
    return f,catalog,rows,spec


def test_month_plan_compiler_and_actual_regression(tmp_path):
    f,catalog,rows,spec=monthly(tmp_path);app=FastAPI();app.include_router(create_data_foundation_router(f));client=TestClient(app)
    payload={'template':{**spec.model_dump(mode='json'),'confirm':False},'months':[3,1]};route='/api/v1/projects/{}/data-foundation/task-views/calendar-plan'
    resp=client.post(route.format('a'),json=payload);assert resp.status_code==200,resp.text
    plan=resp.json();sig=plan.pop('plan_sha256');assert sig==content_sha(plan)
    assert [x['months'] for x in plan['views']]==[1,3] and all(not x['spec']['confirm'] for x in plan['views'])
    assert client.post(route.format('b'),json=payload).status_code in (404,422)
    assert client.post(route.format('a'),json={**payload,'months':[1,1]}).status_code==422
    with catalog._db() as db:assert db.execute('SELECT count(*) FROM df_task_views').fetchone()[0]==0
    published=[]
    for item,n in zip(plan['views'],[1,3]):
        view=f.publish_view('a',TaskViewInput.model_validate({**item['spec'],'confirm':True}));published.append(view);doc=f.view('a',view['view_id']);assert doc['row_count']==180-3*n
        assert doc['forecast_contract']['calendar_horizon']['months']==n
        with (f.view_path('a',view['view_id'])/'data.csv').open() as h:data=list(csv.DictReader(h))
        assert data[0]['target']==rows[n*3]['y'] and data[0]['entity_id']=='d0' and data[0]['zero']=='1'
        assert float(data[1]['log_ratio'])==pytest.approx(np.log1p(.1));assert doc['field_visibility_contract']['zero']['unit']=='1'
        links=f.view('a',view['view_id'],sample_id=data[0]['sample_id'])['sample_lineage']['source_rows'];assert next(x for x in links if x.get('relation')=='forecast_target')['source_row']==n*3+1
    assert published[0]['view_id']!=published[1]['view_id']
    from timepilot.modeling_workflow import ModelingWorkbench
    from timepilot.model_task_store import ModelTaskStore
    from timepilot.model_task_execution import ModelTaskRunService
    from timepilot.data_foundation.model_bridge import TaskViewModelBridge
    modeling=ModelingWorkbench.__new__(ModelingWorkbench);modeling.catalog=catalog;modeling.home=tmp_path/'modeling';modeling.home.mkdir();modeling._lock=RLock();modeling.data_foundation=f
    tasks=ModelTaskStore(catalog,modeling);runs=ModelTaskRunService(tasks,modeling);bridge=TaskViewModelBridge(f,tasks,runs)
    with pytest.raises(FoundationError,match='forward temporal'):bridge.register_task('a',published[0]['view_id'],ViewModelRequest(name='unsafe split',features=['x'],validation_kind='kfold'))
    q=bridge.register_task('a',published[0]['view_id'],ViewModelRequest(name='Monthly regression',features=['x','zero','log_ratio'],validation_kind='rolling_origin',folds=2,confirm_target=True,confirm_availability=True,confirm_split=True,queue_after_approval=True))
    assert q['status']=='queued',q;assert runs.work_once();done=runs.get('a',q['run']['run_id']);assert done['state']=='succeeded',done
    assert bridge.evaluation('a',published[0]['view_id'])['fold_count']==2


def test_transforms_require_approved_units_and_exclude_y(tmp_path):
    f,_,_,spec=monthly(tmp_path);request=FeatureProposalInput(bundle_id=spec.bundle_id,anchor_alias='a',anchor_id='id',decision_at='event',target_column='y',calendar_horizon=spec.calendar_horizon,include_transforms=True)
    rules=[r['rule'] for r in proposals(f,'a',request)['candidates']]
    assert any(r['operation']=='direct_zero_indicator' and r['column']=='x' for r in rules)
    assert any(r['operation']=='direct_log1p' and r['column']=='ratio' for r in rules)
    assert not any(r['operation']=='direct_log1p' and r['column']=='x' for r in rules)
    bad=FeatureRule(name='bad',source_alias='a',column='x',operation='direct_log1p')
    with pytest.raises(FoundationError,match='dimensionless'):f.preview_view('a',TaskViewInput.model_validate({**spec.model_dump(),'features':[bad]}))
    with pytest.raises(ValueError,match='Target column'):TaskViewInput.model_validate({**spec.model_dump(),'features':[{**bad.model_dump(),'column':'y'}]})
    with pytest.raises(ValueError,match='not both'):TaskViewInput.model_validate({**spec.model_dump(),'forecast_horizon_seconds':86400})
    z=FeatureRule(name='z',source_alias='a',column='x',operation='direct_zero_indicator');assert transform_value(z,'') is None;assert transform_value(z,'1e-500')==0
    with pytest.raises(FoundationError,match='domain'):transform_value(bad,'-1')


def test_inner_split_clocks_maturity_and_group_boundaries():
    t=pd.date_range('2026-01-01',periods=40,tz='UTC').repeat(3);m=t+pd.Timedelta(days=3);y=np.arange(len(t))%2
    a,b,kind,cutoff=inner_partition(y,'binary_classification',split_kind='time',times=t,available_at=m)
    assert kind=='forward_time_unique_clock' and t[a].max()<t[b].min() and m[a].max()<=pd.Timestamp(cutoff)
    groups=np.repeat(np.arange(6),20);t=pd.date_range('2026-01-01',periods=120,tz='UTC');m=t+pd.Timedelta(days=1)
    a,b,kind,cutoff=inner_partition(y,'binary_classification',split_kind='grouped_time',times=t,available_at=m,groups=groups)
    assert not set(groups[a])&set(groups[b]) and t[a].max()<t[b].min() and m[a].max()<=pd.Timestamp(cutoff)
    a,b,_,_=inner_partition(y,'binary_classification',split_kind='group',groups=groups);assert not set(groups[a])&set(groups[b])
    with pytest.raises(ValueError,match='clocks'):inner_partition(y,'binary_classification',split_kind='time')


def test_average_precision_ties_independent_of_record_order():
    from sklearn.metrics import average_precision_score
    y=np.array([0,1,0,1,0]);pred=np.ones(5)*.3
    assert _metrics(y,pred,'binary_classification')['average_precision']==pytest.approx(average_precision_score(y,pred))
    assert _metrics(y[::-1],pred,'binary_classification')['average_precision']==pytest.approx(.4)
