"""New statistical predictors use only visible same-entity history."""
from __future__ import annotations
import csv
from datetime import datetime,timedelta,timezone
import threading
import numpy as np
import pytest
from scipy import stats
from timepilot.statistical_features import WINDOW_STATISTICS,evaluate_window,minimum_points
from timepilot.data_foundation.contracts import AssetSemantic,FieldRule,FeatureRule,TaskViewInput,ViewModelRequest,FoundationError
from timepilot.data_foundation.task_views import compile_task_view
from timepilot.data_foundation.feature_proposals import proposals
from timepilot.data_foundation.model_bridge import TaskViewModelBridge
from timepilot.modeling_workflow import ModelingWorkbench
from timepilot.model_task_store import ModelTaskStore
from timepilot.model_task_execution import ModelTaskRunService
from test_fixed_horizon_v0423 import setup


def test_window_numeric_oracle_and_degenerate():
    x=np.arange(1,51,dtype=float)**2;x[0]=0
    oracle={'history_p90':np.quantile(x,.9),'history_mad':stats.median_abs_deviation(x),
        'history_zero_fraction':1/len(x),'history_skew':stats.skew(x,bias=True),'history_excess_kurtosis':stats.kurtosis(x,fisher=True,bias=True)}
    for op,value in oracle.items():assert evaluate_window(op,x)==pytest.approx(value,abs=1e-12)
    assert evaluate_window('history_skew',[1]*20) is None
    assert evaluate_window('history_excess_kurtosis',[0,1]*20) is None
    assert evaluate_window('history_excess_kurtosis',range(19)) is None
    assert minimum_points('history_skew',1)==8 and minimum_points('history_excess_kurtosis',25)==25


def test_mature_same_entity_source_lineage_and_units():
    fields=['id','entity','event','pub','mature','y','x']
    sem=AssetSemantic(asset_id='signed',version_id='v1',shapes=['panel'],grain='entity per day',
        primary_key=['id'],entity_key='entity',entity_namespace='equipment',event_time='event',known_at='pub',label_mature_at='mature',time_zone='UTC',availability='known_time',confirmed=True,review_note='Reviewed synthetic history fixture',
        fields=[FieldRule(source_column=c,status='confirmed',semantic_type='label' if c=='y' else 'measurement' if c=='x' else 'identifier',physical_type='number' if c in ('x','y') else 'text',unit='Cel' if c=='x' else '1' if c=='y' else None) for c in fields])
    start=datetime(2026,1,1,tzinfo=timezone.utc)
    def at(i):return (start+timedelta(days=i)).isoformat()
    rows=[]
    for i in range(31):
        for e in ('A','B'):
            rows.append({'id':f'{e}-{i}','entity':e,'event':at(i),'pub':at(35 if e=='A' and i==4 else i),'mature':at(35 if e=='A' and i==5 else 36 if e=='A' and i==4 else i+1),'y':str(i**2 if e=='A' else 9999),'x':str(i if e=='A' else 9999)})
    ops=list(WINDOW_STATISTICS)
    rules=[FeatureRule(name=op,source_alias='a',operation=op,column='y',lookback_seconds=40*86400) for op in ops]
    rules.append(FeatureRule(name='temp_mad',source_alias='a',operation='history_mad',column='x',lookback_seconds=40*86400))
    spec=TaskViewInput(bundle_id='a'*24,anchor_alias='a',anchor_id='id',decision_at='event',target_column='y',training_cutoff=at(40),features=rules,confirm=True)
    def run(records):return compile_task_view(specification=spec,bundle={'bundle_id':'a'*24,'relations':[]},assets={'a':{'semantic':sem,'data_sha256':'b'*64}},rows={'a':list(enumerate(records,1))})
    out=run(rows);pos=next(i for i,r in enumerate(out['rows']) if r['source_row']==61);row=out['rows'][pos]
    hist=np.array([i*i for i in range(30) if i not in (4,5)],dtype=float)
    assert row['history_p90']==pytest.approx(np.quantile(hist,.9));assert row['history_mad']==pytest.approx(stats.median_abs_deviation(hist))
    assert row['history_zero_fraction']==pytest.approx(1/len(hist));assert row['history_skew']==pytest.approx(stats.skew(hist));assert row['history_excess_kurtosis']==pytest.approx(stats.kurtosis(hist))
    assert row['feature_available_at']==at(30)
    assert out['history_contract']['history_excess_kurtosis']['min_history_points']==20
    assert out['field_visibility_contract']['temp_mad']['unit']=='Cel' and out['field_visibility_contract']['history_skew']['unit']=='1'
    links={r['source_row'] for r in out['lineage'][pos]['source_rows'] if r.get('relation')=='history_p90'}
    assert links=={2*i+1 for i in range(30) if i not in (4,5)}
    assert out['rows'][0]['history_excess_kurtosis'] is None
    # Malformed or subnormal numeric observations are blocked rather than
    # counting a nonzero value as zero. They were accepted by older decimals.
    bad=[dict(r) for r in rows];bad[0]['y']='1e-500'
    with pytest.raises(FoundationError,match='Statistical history input'):run(bad)
    bad=[dict(r) for r in rows];bad[0]['y']='1000000000000000000';bad[2]['y']='1000000000000000001'
    with pytest.raises(FoundationError,match='float precision'):run(bad)


def test_statistical_proposals_and_real_training(tmp_path):
    f,catalog,rows,req,spec=setup(tmp_path,late=True)
    basic=proposals(f,'a',req);assert not any(r['rule']['operation'] in WINDOW_STATISTICS for r in basic['candidates'])
    new=proposals(f,'a',req.model_copy(update={'include_statistical_windows':True,'lookback_seconds':30*86400}))
    rules=[FeatureRule.model_validate(x['rule']) for x in new['candidates']]
    assert set(WINDOW_STATISTICS)-{'history_cv'}<={r.operation for r in rules}
    assert not any(r.operation=='history_cv' for r in rules)  # fixture has no approved unit
    assert not any(r.column=='value' and not r.operation.startswith('history_') for r in rules)
    selected=[next(r for r in rules if r.operation==op and r.column=='value') for op in WINDOW_STATISTICS if op!='history_cv']
    direct=next(r for r in rules if r.operation=='direct' and r.column=='x')
    with pytest.raises(FoundationError,match='Anchor X publication'):
        f.preview_view('a',TaskViewInput.model_validate({**spec.model_dump(),'features':[direct]}))
    selected.append(next(r for r in rules if r.operation=='history_last' and r.column=='x'))
    spec=TaskViewInput.model_validate({**spec.model_dump(),'features':selected});view=f.publish_view('a',spec)
    doc=f.view('a',view['view_id']);assert doc['row_count']==126
    with (f.view_path('a',view['view_id'])/'data.csv').open(newline='') as handle:data=list(csv.DictReader(handle))
    for rule in selected:
        assert data[-1][rule.name]!='',rule
    modeling=ModelingWorkbench.__new__(ModelingWorkbench);modeling.catalog=catalog;modeling.home=tmp_path/'modeling';modeling.home.mkdir();modeling._lock=threading.RLock();modeling.data_foundation=f
    tasks=ModelTaskStore(catalog,modeling);runs=ModelTaskRunService(tasks,modeling);bridge=TaskViewModelBridge(f,tasks,runs)
    q=bridge.register_task('a',view['view_id'],ViewModelRequest(name='New causal distribution statistics',features=[r.name for r in selected],validation_kind='rolling_origin',folds=2,confirm_target=True,confirm_availability=True,confirm_split=True,queue_after_approval=True))
    assert q['status']=='queued',q;assert runs.work_once();done=runs.get('a',q['run']['run_id']);assert done['state']=='succeeded',done
    assert bridge.evaluation('a',view['view_id'])['fold_count']==2
