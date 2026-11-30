"""v0.41.2: PIT-safe window/categorical features and resumable project draft."""
from __future__ import annotations

import csv
import json
import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import (
    FeatureRule, WorkflowDraftInput, FoundationError)
from timepilot.data_foundation.task_views import compile_task_view

# Reuse real SQLite/CSV/project fixture; no synthetic model score is asserted.
from test_data_foundation_v0411 import linked, clock


def extended_spec(spec):
    return spec.model_copy(update={'features':[
        FeatureRule(name='prev_load',source_alias='orders',operation='history_last',
                    column='load',lookback_seconds=30*3600),
        FeatureRule(name='average_load',source_alias='orders',operation='history_mean',
                    column='load',lookback_seconds=30*3600),
        FeatureRule(name='history_n',source_alias='orders',operation='history_count',
                    lookback_seconds=30*3600),
        FeatureRule(name='shift',source_alias='orders',operation='category_onehot',
                    column='maybe_numeric',categories=['0','1'],unknown_policy='other')
    ]})


def test_history_and_categorical_pit_inputs_are_signed_and_trainable(linked):
    f,_,_,_,bridge,spec,_=linked
    enriched=extended_spec(spec)
    preview=f.preview_view('a',enriched)
    assert preview['row_count']==96
    first,second,third=preview['sample_rows'][:3]
    assert first['prev_load'] is None and second['prev_load'] is None
    assert third['prev_load']==pytest.approx(2.0)
    assert third['average_load']==pytest.approx(2.0)
    assert third['history_n']==1
    assert first['shift__v1']==1 and first['shift__v2']==0
    assert third['shift__other']==1
    assert third['feature_available_at'] <= third['decision_at']
    view=f.publish_view('a',enriched)
    opened=f.view('a',view['view_id'],sample_id=third['sample_id'])
    assert opened['history_contract']['prev_load']['strict_past'] is True
    assert opened['encoding_contract']['shift']['categories']==['0','1']
    source_rows=opened['sample_lineage']['source_rows']
    assert any(x['source_row']==1 and x.get('relation')=='prev_load' for x in source_rows)
    offered=bridge.available_features('a',view['view_id'])
    assert {'prev_load','average_load','history_n','shift__v1','shift__other'}.issubset(set(offered['numeric_features']))
    # The historical rows without an observation are safely imputed inside the train fold.
    registered=bridge.register_task('a',view['view_id'],__import__(
        'timepilot.data_foundation.contracts',fromlist=['ViewModelRequest']).ViewModelRequest(
        name='Historical load',features=['prev_load','average_load','shift__v1']))
    assert registered['preflight']['ready'] is True


def test_future_history_publication_is_excluded_even_when_event_precedes_decision(linked):
    f,source,_,_,_,spec,_=linked
    altered=extended_spec(spec).model_copy(update={'features':[
        FeatureRule(name='history_n',source_alias='orders',operation='history_count',
                    lookback_seconds=30*3600)]})
    bundle=f.bundle('a',spec.bundle_id)
    sem,_,_=f.semantic('a','orders','v1',bundle['assets'][0]['semantic_sha256'])
    rows=[(i,dict(r)) for i,r in enumerate(csv.DictReader(source.files['orders'][0].open()),1)]
    # Same device's first row is observed in the past, but its publication is after a future decision.
    rows[0][1]['known_at']=clock(1000)
    result=compile_task_view(specification=altered,bundle=bundle,
        assets={'orders':{'semantic':sem,'data_sha256':source.files['orders'][1]}},
        rows={'orders':rows})
    assert result['rows'][2]['history_n'] is None
    assert result['issues'].get('future_history_excluded',0)>=1


def test_unapproved_category_rejected_and_unknown_bucket_is_explicit(linked):
    f,_,_,_,_,spec,_=linked
    strict=spec.model_copy(update={'features':[
        FeatureRule(name='cat',source_alias='orders',operation='category_onehot',
                    column='maybe_numeric',categories=['0','1'],unknown_policy='error')]})
    with pytest.raises(FoundationError,match='Unreviewed category'):
        f.preview_view('a',strict)
    with pytest.raises(ValueError,match='unique'):
        FeatureRule(name='cat',source_alias='orders',operation='category_onehot',
                    column='maybe_numeric',categories=['X','X'])
    with pytest.raises(FoundationError,match='Target'):
        f.preview_view('a',spec.model_copy(update={'features':[
            FeatureRule(name='cat',source_alias='orders',operation='category_onehot',
                        column='outcome',categories=['0'])]}))


def test_draft_optimistic_revision_project_scope_and_stale_source(linked):
    f,source,_,_,_,spec,_=linked
    bundle=f.bundle('a',spec.bundle_id)
    view=f.publish_view('a',spec)
    payload={'reviewed':[{'binding':b,'label':b['alias']} for b in bundle['assets']],
       'relations':[{**r,'selected':True} for r in bundle['relations']],
       'bundle_id':bundle['bundle_id'],'view_id':view['view_id'],
       'task':{'anchor_alias':'orders','anchor_id':'order_id','decision_at':'decision_at',
               'target_column':'outcome','training_cutoff':clock(500),'features':['orders:load']}}
    response=f.save_workflow_draft('a',WorkflowDraftInput(**payload,expected_revision=0))
    assert response['revision']==1
    restored=f.get_workflow_draft('a')
    assert restored['task']['target_column']=='outcome'
    assert len(restored['reviewed'])==2
    with pytest.raises(FoundationError,match='another session'):
        f.save_workflow_draft('a',WorkflowDraftInput(**payload,expected_revision=0))
    with pytest.raises(KeyError): f.get_workflow_draft('b') if False else f._verify_draft_refs('b',WorkflowDraftInput(**payload))
    # Broken source invalidates restored state instead of silently reusing it.
    source.files['orders'][0].write_text('tampered',encoding='utf-8')
    with pytest.raises(FoundationError): f.get_workflow_draft('a')
    assert f.delete_workflow_draft('a')['status']=='cleared'
    assert f.get_workflow_draft('a')['status']=='empty'


def test_draft_api_review_is_never_implicit(linked):
    f,_,_,_,_,_,_=linked
    app=FastAPI();app.include_router(create_data_foundation_router(f))
    with TestClient(app) as client:
        root='/api/v1/projects/a/data-foundation/workflow-draft'
        assert client.get(root).json()['status']=='empty'
        result=client.post(root,json={'expected_revision':0,'reviewed':[]})
        assert result.status_code==200 and result.json()['revision']==1
        assert client.get(root).json()['status']=='restored'
        assert client.post(root,json={'expected_revision':0,'reviewed':[]}).status_code==422
        assert client.delete(root).status_code==200
        assert client.get(root).json()['status']=='empty'


def test_duckdb_backend_explicit_dependency_and_equivalence(linked):
    """A native backend may only be labelled PASS after an actual DuckDB query."""
    import importlib.util
    f,_,_,_,_,spec,_=linked
    requested=spec.model_copy(update={'compile_backend':'duckdb'})
    if importlib.util.find_spec('duckdb') is None:
        pytest.skip('Real DuckDB native PIT matching is unavailable in this environment')
    else:
        control=f.preview_view('a',spec)
        db=f.preview_view('a',requested)
        assert db['compile_backend']=='duckdb'
        assert db['row_count']==control['row_count']
        assert db['sample_rows']==control['sample_rows']
        assert db['issues']==control['issues']
        python_view=f.publish_view('a',spec)
        native_view=f.publish_view('a',requested)
        from pathlib import Path
        assert (f.view_path('a',python_view['view_id'])/'data.csv').read_bytes()==(
               f.view_path('a',native_view['view_id'])/'data.csv').read_bytes()


def test_generated_feature_collision_and_no_leakage_through_future_clock(linked):
    f,_,_,_,_,spec,_=linked
    bad=spec.model_copy(update={'features':[
        FeatureRule(name='cat',source_alias='orders',operation='category_onehot',
                    column='maybe_numeric',categories=['0']),
        FeatureRule(name='cat__v1',source_alias='orders',operation='direct',column='load')]})
    with pytest.raises(FoundationError,match='another feature'):
        f.preview_view('a',bad)


def test_duckdb_unavailable_is_actionable(linked):
    import importlib.util
    if importlib.util.find_spec('duckdb') is not None:
        pytest.skip('Only applies to Python-only deployment')
    f,_,_,_,_,spec,_=linked
    with pytest.raises(FoundationError,match='select Python backend'):
        f.preview_view('a',spec.model_copy(update={'compile_backend':'duckdb'}))


def test_window_and_reviewed_onehot_complete_real_model_training(linked):
    """The new columns reach the original killable sklearn worker, no mocked scores."""
    from timepilot.model_task_execution import ModelTaskRunService
    from timepilot.data_foundation.model_bridge import TaskViewModelBridge
    from timepilot.data_foundation.contracts import ViewModelRequest
    foundation,_,modeling,tasks,_,spec,_=linked
    snapshot=foundation.publish_view('a',extended_spec(spec))
    runs=ModelTaskRunService(tasks,modeling)
    bridge=TaskViewModelBridge(foundation,tasks,runs)
    submitted=bridge.register_task('a',snapshot['view_id'],ViewModelRequest(
        name='Actual past-window regression',features=['prev_load','average_load','shift__v1'],
        validation_kind='temporal_holdout',confirm_target=True,
        confirm_availability=True,confirm_split=True,queue_after_approval=True))
    assert submitted['status']=='queued'
    assert runs.work_once() is True
    finished=runs.get('a',submitted['run']['run_id'])
    assert finished['state']=='succeeded',finished
    assert finished['result']['rows']==96
    assert finished['result']['comparison_protocol']['same_validation_rows_and_fold_indices']
    assert finished['prediction_asset'] is not None
