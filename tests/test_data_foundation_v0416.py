"""v0.41.6: leakage defence, device transfer and honest installed-runtime QA."""
from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from test_data_foundation_v0410 import fixture
from test_data_foundation_v0411 import linked, clock
from timepilot.data_foundation.contracts import (
    AssetSemantic, FieldRule, AssetBinding, DatasetBundleInput, RelationRule,
    TaskViewInput, FeatureRule, FoundationError, ViewModelRequest,
)
from timepilot.data_foundation.task_views import compile_task_view
from timepilot.data_foundation.model_bridge import TaskViewModelBridge
from timepilot.model_task_execution import ModelTaskRunService


def test_dimension_reviewed_label_cannot_enter_model_x(fixture):
    """A label can be hidden inside an entity/dimension-shaped asset."""
    service, _, bundle, spec = fixture
    doc = service.bundle('project-a', bundle['bundle_id'])
    assets, records = {}, {}
    for ref in doc['assets']:
        sem, source, _ = service.semantic('project-a', ref['asset_id'], ref['version_id'], ref['semantic_sha256'])
        assets[ref['alias']] = {'semantic': sem, 'data_sha256': source['version']['data_sha256']}
        with source['path'].open(encoding='utf-8-sig', newline='') as fp:
            records[ref['alias']] = list(enumerate(csv.DictReader(fp), 1))
    original = assets['devices']['semantic']
    assert 'label' not in original.shapes
    fields = [f.model_copy(update={'semantic_type': 'label'}) if f.source_column == 'capacity' else f
              for f in original.fields]
    assets['devices']['semantic'] = original.model_copy(update={'fields': fields})
    with pytest.raises(FoundationError, match='forbidden label'):
        compile_task_view(specification=spec, bundle=doc, assets=assets, rows=records)


def test_dimension_primary_key_cannot_be_renamed_as_numeric_x(fixture):
    service, _, _, spec = fixture
    bad = spec.model_copy(update={'features': [FeatureRule(
        name='row_number', source_alias='devices', operation='dimension_lookup',
        relation='device_dim', column='dimension_id')]})
    with pytest.raises(FoundationError, match='identity or time evidence'):
        service.preview_view('project-a', bad)


def test_runtime_preflight_does_not_require_developer_docs_or_tests(monkeypatch):
    from scripts import release_integrity
    root = Path(__file__).parents[1]
    monkeypatch.setattr(release_integrity, 'check_tree', lambda _root: (
        ['MISSING FILE: tests/test_data_foundation_v0415.py',
         'MISSING FILE: docs/V0415_PAIRED_EVALUATION_REVIEW.md'], {'version': '0.41.6'}))
    errors, warnings, _ = release_integrity.check_runtime_tree(root)
    assert errors == []
    assert len(warnings) == 2
    monkeypatch.setattr(release_integrity, 'check_tree', lambda _root: (
        ['CHANGED OR DAMAGED FILE: src/timepilot/data_foundation/evaluation.py'], {'version': '0.41.6'}))
    errors, _, _ = release_integrity.check_runtime_tree(root)
    assert 'CHANGED OR DAMAGED FILE: src/timepilot/data_foundation/evaluation.py' in errors


def test_leave_device_out_is_available_in_signed_request_and_draft():
    from timepilot.data_foundation.contracts import DraftModelState, WorkflowDraftInput
    request = ViewModelRequest(name='New device transfer',features=['sensor'],
                               validation_kind='leave_device_out',folds=2)
    assert request.validation_kind == 'leave_device_out'
    assert DraftModelState(validation_kind='leave_device_out').validation_kind == 'leave_device_out'
    payload = json.loads((Path(__file__).parents[1] / 'contracts/data_foundation/workflow_draft.schema.json')
                         .read_text(encoding='utf-8'))
    assert 'leave_device_out' in payload['$defs']['DraftModelState']['properties']['validation_kind']['enum']
    assert WorkflowDraftInput.model_json_schema()['$defs']['DraftModelState']['properties']['validation_kind']['enum'] == payload['$defs']['DraftModelState']['properties']['validation_kind']['enum']


def test_transfer_holdout_uses_disjoint_devices_and_real_training(linked):
    """Four-device true holdout, signed sample lineage, real sklearn comparison."""
    foundation, source, modeling, tasks, _, _, _ = linked
    rows = [
        {'order_id': f'o{i:04d}', 'device_id':f'd{i%4}', 'decision_at':clock(48+i*3),
         'known_at':clock(47+i*3), 'sensor':str((i%17)*0.47 + i%4),
         'outcome':str(round(5+(i%17)*0.51+(i%4)*1.2,4)),
         'label_ready':clock(49+i*3)} for i in range(260)]
    source.add('transfer_orders',rows)
    fields=[FieldRule(source_column=name, status='confirmed',
                      semantic_type='measurement' if name=='sensor' else 'unknown',
                      physical_type='float' if name in ('sensor','outcome') else 'text') for name in rows[0]]
    sem=AssetSemantic(asset_id='transfer_orders',version_id='v1',shapes=['table'],
        grain='one device decision',fields=fields,primary_key=['order_id'],
        entity_key='device_id',entity_namespace='device',event_time='decision_at',
        known_at='known_at',label_mature_at='label_ready',time_zone='UTC',
        availability='known_time',confirmed=True,review_note='Confirmed device and forecast clocks')
    registered=foundation.register_semantic('a',sem)
    bundle=foundation.create_bundle('a',DatasetBundleInput(name='Device transfer',confirm=True,assets=[
        AssetBinding(alias='orders',asset_id='transfer_orders',version_id='v1',
                     semantic_sha256=registered['semantic_sha256'])]))
    view=foundation.publish_view('a',TaskViewInput(bundle_id=bundle['bundle_id'],
        anchor_alias='orders',anchor_id='order_id',decision_at='decision_at',
        target_column='outcome',training_cutoff=clock(48+260*3+20),confirm=True,
        features=[FeatureRule(name='sensor_x',source_alias='orders',operation='direct',column='sensor')]))
    runs=ModelTaskRunService(tasks,modeling)
    bridge=TaskViewModelBridge(foundation,tasks,runs)
    queued=bridge.register_task('a',view['view_id'],ViewModelRequest(
        name='Device-transfer real evaluation',features=['sensor_x'],
        validation_kind='leave_device_out',folds=2,
        confirm_target=True,confirm_availability=True,confirm_split=True,
        queue_after_approval=True))
    assert runs.work_once() is True
    run=runs.get('a',queued['run']['run_id'])
    assert run['state']=='succeeded',run.get('error_message')
    assert all(f['disjoint'] and f['heldout_groups']>=1 for f in run['result']['folds'])
    comparison=bridge.evaluation('a',view['view_id'])
    assert comparison['status']=='verified'
    assert comparison['validation_protocol']=='leave_device_out'
    assert comparison['cross_device_holdout'] is True
    assert comparison['cross_month_holdout'] is False
