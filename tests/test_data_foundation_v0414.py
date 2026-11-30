"""v0.41.4: real signed-view model recommendations and resumable unapproved UX.

The recommendations describe data shape only. They do not assert predictive gains,
approve training, or bypass the existing time/lineage gates.
"""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import (
    WorkflowDraftInput, FeatureRule, ViewModelRequest, FoundationError)
from test_data_foundation_v0411 import linked, clock


def test_real_numeric_target_recommendation_is_a_review_only_hint(linked):
    foundation, _, _, _, bridge, spec, _ = linked
    view = foundation.publish_view('a', spec)
    advice = bridge.available_features('a', view['view_id'])
    assert advice['numeric_features'] == ['load_x', 'rated']
    proposal = advice['recommendation']
    assert proposal['task_kind'] == 'tabular_regression'
    assert proposal['numeric_features'] == ['load_x', 'rated']
    assert proposal['validation_kind'] == 'temporal_holdout'
    assert proposal['requires_confirmation'] is True
    assert proposal['usable_for_current_adapter'] is True
    assert advice['binary_target_counts'] == {}
    assert all(x['missing_rate'] == 0 for x in advice['numeric_feature_profile'])
    assert not proposal.get('queue_after_approval', False)


def test_binary_target_class_mapping_is_suggested_never_approved(linked):
    foundation, _, _, _, bridge, spec, _ = linked
    binary = spec.model_copy(update={'target_column': 'defect_flag'})
    view = foundation.publish_view('a', binary)
    advice = bridge.available_features('a', view['view_id'])
    rec = advice['recommendation']
    assert rec['task_kind'] == 'tabular_classification'
    assert rec['positive_values'] == ['1']
    assert rec['negative_values'] == ['0']
    assert advice['binary_target_counts'] == {'0': 80, '1': 16}
    assert advice['target_distinct_count'] == 2
    assert rec['requires_label_mapping'] is True
    # Existing approval gate is still authoritative.
    with pytest.raises(ValueError, match='three independent confirmations'):
        ViewModelRequest(name='Wrong bypass',features=['load_x'],
            task_kind='tabular_classification',positive_values=['1'],
            negative_values=['0'],queue_after_approval=True)
    request = ViewModelRequest(name='Defect detection',features=['load_x'],
        task_kind='tabular_classification',positive_values=['1'],negative_values=['0'])
    created = bridge.register_task('a', view['view_id'], request)
    assert created['status'] in ('review_required', 'ready_for_review')
    assert created['run'] is None
    recent=bridge.latest_task('a',view['view_id'])
    assert recent['model_task_id']==created['model_task_id']
    assert recent['run'] is None
    assert recent['task']['source_state']=='current'
    assert bridge.latest_task('a',view['view_id'])==recent


def test_constant_numeric_feature_automatically_not_selected(linked):
    foundation, _, _, _, bridge, spec, _ = linked
    constant = FeatureRule(name='never_seen',source_alias='orders',
        operation='category_onehot',column='maybe_numeric',categories=['absent'],
        unknown_policy='other')
    populated = spec.model_copy(update={'features': spec.features + [constant]})
    view = foundation.publish_view('a', populated)
    result = bridge.available_features('a', view['view_id'])
    assert 'never_seen__v1' in result['numeric_features']
    assert 'never_seen__v1' in result['constant_numeric_features']
    assert 'never_seen__v1' not in result['recommendation']['numeric_features']
    assert 'never_seen__other' in result['recommendation']['numeric_features'] or (
        'never_seen__other' in result['constant_numeric_features'])


def test_three_stages_and_model_draft_are_project_scoped_and_unapproved(linked):
    service, _, _, _, bridge, spec, _ = linked
    view = service.publish_view('a', spec)
    bundle = service.bundle('a', spec.bundle_id)
    data = {'expected_revision':0,
            'reviewed':[{'binding':b,'label':b['alias']} for b in bundle['assets']],
            'relations':[{**r, 'selected':True} for r in bundle['relations']],
            'bundle_id':bundle['bundle_id'],'view_id':view['view_id'],'stage':3,
            'task': {'anchor_alias': 'orders', 'anchor_id': 'order_id',
                     'decision_at': 'decision_at', 'target_column': 'outcome',
                     'training_cutoff':clock(500)},
            'model': {'name':'Shopfloor quality','task_kind':'tabular_regression',
                      'features':['load_x'],'validation_kind':'rolling_origin','folds':3}}
    response=service.save_workflow_draft('a',WorkflowDraftInput.model_validate(data))
    assert response['revision']==1
    restored=service.get_workflow_draft('a')
    assert restored['stage']==3
    assert restored['model']['features']==['load_x']
    assert 'queue_after_approval' not in json.dumps(restored)
    assert 'confirm_target' not in json.dumps(restored)
    with pytest.raises(ValidationError,match='extra_forbidden'):
        WorkflowDraftInput.model_validate({**data,'model':{**data['model'],'queue_after_approval':True}})
    with pytest.raises(ValidationError,match='Model stage needs'):
        WorkflowDraftInput(stage=3)
    with pytest.raises(KeyError):service.get_workflow_draft('outside-project')
    # All recommendation endpoints recheck source signatures through the existing guard.
    app=FastAPI();app.include_router(create_data_foundation_router(service,bridge))
    with TestClient(app) as client:
        address=f'/api/v1/projects/a/data-foundation/task-views/{view["view_id"]}/model-task/preview'
        api=client.get(address)
        assert api.status_code==200
        assert api.json()['recommendation']['task_kind']=='tabular_regression'
        latest=client.get(address.replace('/preview','/latest'))
        assert latest.status_code==200 and latest.json()['status']=='none'
        assert client.get(address.replace('/a/','/other/')).status_code==404
        assert client.get(address.replace('/preview','/latest').replace('/a/','/other/')).status_code==404


def test_legacy_draft_without_stage_or_model_still_loads(linked):
    service, _, _, _, _, spec, _=linked
    bundle=service.bundle('a',spec.bundle_id)
    legacy={'expected_revision':0,'reviewed':[{'binding':b,'label':b['alias']}
        for b in bundle['assets']],'bundle_id':bundle['bundle_id']}
    parsed=WorkflowDraftInput.model_validate(legacy)
    assert parsed.stage==1 and parsed.model is None
    service.save_workflow_draft('a',parsed)
    restored=service.get_workflow_draft('a')
    assert restored['stage']==1 and restored['model'] is None


def test_previous_signed_approval_is_never_rehydrated(linked):
    from timepilot.data_foundation.contracts import content_sha
    from timepilot.data_foundation.service import json_text
    service, _, _, _, _, spec, _ = linked
    view=service.publish_view('a',spec)
    bundle=service.bundle('a',spec.bundle_id)
    doc=WorkflowDraftInput(expected_revision=0,
        reviewed=[{'binding':a,'label':a['alias']} for a in bundle['assets']],
        bundle_id=bundle['bundle_id'],view_id=view['view_id'],stage=3,
        task={'anchor_alias':'orders','target_column':'outcome','confirmed':True})
    service.save_workflow_draft('a',doc)
    restored=service.get_workflow_draft('a')
    assert restored['task']['confirmed'] is False
    with service.catalog._db() as db:
        row=db.execute('SELECT document FROM df_workflow_drafts WHERE project_id=?',('a',)).fetchone()
        assert json.loads(row['document'])['task']['confirmed'] is False
        old=json.loads(row['document']);old['task']['confirmed']=True
        db.execute('UPDATE df_workflow_drafts SET document=?,state_sha256=? WHERE project_id=?',
            (json_text(old),content_sha(old),'a'))
    # Historical fully signed draft can be read, but its approval is discarded.
    assert service.get_workflow_draft('a')['task']['confirmed'] is False


def test_latest_signed_model_task_shows_real_run_comparison(linked):
    from timepilot.model_task_execution import ModelTaskRunService
    foundation, _, modeling, tasks, _, spec, _ = linked
    view=foundation.publish_view('a',spec)
    runs=ModelTaskRunService(tasks,modeling)
    bridge=__import__('timepilot.data_foundation.model_bridge',
        fromlist=['TaskViewModelBridge']).TaskViewModelBridge(foundation,tasks,runs)
    request=ViewModelRequest(name='Run status persistence',features=['load_x','rated'],
        confirm_target=True,confirm_availability=True,confirm_split=True,
        queue_after_approval=True)
    created=bridge.register_task('a',view['view_id'],request)
    queued=bridge.latest_task('a',view['view_id'])
    assert queued['model_task_id']==created['model_task_id']
    assert queued['run']['effective_state']=='queued'
    assert queued['run']['summary'] is None
    assert runs.work_once() is True
    restored=bridge.latest_task('a',view['view_id'])
    assert restored['run']['effective_state']=='succeeded'
    assert restored['run']['primary_metric']=='mae'
    assert restored['run']['best_observed_model'] in ('baseline','linear','forest')
    assert restored['run']['summary']
    assert all(isinstance(item['mae'],(float,int)) for item in restored['run']['summary'].values())
    assert restored['run']['run_id']==created['run']['run_id']
