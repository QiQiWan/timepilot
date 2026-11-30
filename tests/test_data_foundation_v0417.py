"""v0.41.7 cross-sectional samples: true no-clock contracts and safeguards."""
from __future__ import annotations

import json
import csv
from pathlib import Path
import pytest

from test_data_foundation_v0411 import linked
from timepilot.data_foundation.contracts import (
    AssetSemantic, FieldRule, AssetBinding, DatasetBundleInput,
    TaskViewInput, FeatureRule, ViewModelRequest, FoundationError,
)
from timepilot.data_foundation.model_bridge import TaskViewModelBridge
from timepilot.model_task_execution import ModelTaskRunService


def build_static(linked, *, n=120, label=False, grouped=False):
    foundation, source, modeling, tasks, _, _, _ = linked
    data=[]
    for i in range(n):
        data.append({'serial':f'b{i:04d}', 'machine':f'd{i%4}',
            'temperature':str(15 + i%31), 'pressure':str(2 + i%13),
            'result':str(int(i%3==0)) if label else str(round(2.7*(i%31)+0.7*(i%13),3))})
    source.add('static_quality',data)
    sem=AssetSemantic(asset_id='static_quality',version_id='v1',shapes=['table'],
        grain='one independent produced batch',
        fields=[FieldRule(source_column=c,status='confirmed',
            semantic_type=('identifier' if c in ('serial','machine') else
                           'label' if c=='result' else 'measurement'),
            physical_type='float' if c in ('temperature','pressure','result') else 'text')
            for c in data[0]],primary_key=['serial'],
        entity_key='machine' if grouped else None,
        entity_namespace='equipment' if grouped else None,
        availability='reviewed_static',review_note='Each sensor is recorded before inspection',
        confirmed=True)
    sha=foundation.register_semantic('a',sem)['semantic_sha256']
    bundle=foundation.create_bundle('a',DatasetBundleInput(name='Static inspection',confirm=True,
        assets=[AssetBinding(alias='quality',asset_id='static_quality',version_id='v1',semantic_sha256=sha)]))
    spec=TaskViewInput(bundle_id=bundle['bundle_id'],anchor_alias='quality',
        anchor_kind='row_independent',target_column='result',
        availability_review='Sensor readings were measured before the final quality inspection; samples are independently recorded.',
        features=[FeatureRule(name='temp',source_alias='quality',operation='direct',column='temperature'),
                  FeatureRule(name='pressure',source_alias='quality',operation='direct',column='pressure')],
        confirm=True)
    return foundation,modeling,tasks,spec


def test_static_sample_is_truly_without_time_and_signed(linked):
    foundation,_,_,spec=build_static(linked)
    preview=foundation.preview_view('a',spec)
    assert preview['row_count']==120
    assert preview['sample_rows'][0]['decision_at']==''
    assert preview['sample_rows'][0]['label_mature_at']==''
    a=foundation.publish_view('a',spec)
    b=foundation.publish_view('a',spec)
    assert a['view_id']==b['view_id']
    view=foundation.view('a',a['view_id'])
    assert view['anchor_kind']=='row_independent'
    assert view['group_key_confirmed'] is False
    assert 'row_independent_no_temporal_audit' in view['issues']
    assert len({v['sample_id'] for v in foundation.view_rows('a',a['view_id'],limit=120)['items']})==120
    with pytest.raises(KeyError):foundation.view('b',a['view_id'])
    assert a['view_id']


def test_independent_sample_contract_cannot_forge_temporal_evidence(linked):
    foundation,_,_,spec=build_static(linked)
    for updates in ({'decision_at':'serial'},{'training_cutoff':'2026-01-01T00:00:00Z'},
                    {'target_at':'serial'},{'availability_review':'vague'}):
        with pytest.raises(ValueError):
            TaskViewInput.model_validate({**spec.model_dump(),**updates})
    with pytest.raises(ValueError):
        TaskViewInput.model_validate({**spec.model_dump(),'features':[FeatureRule(
            name='window',source_alias='quality',operation='history_mean',
            column='temperature',lookback_seconds=3600).model_dump()]})
    with pytest.raises(FoundationError,match='forbidden'):
        foundation.preview_view('a',spec.model_copy(update={'features':[FeatureRule(
            name='forbidden',source_alias='quality',operation='direct',column='result')]}))
    with pytest.raises(FoundationError,match='forbidden'):
        foundation.preview_view('a',spec.model_copy(update={'features':[FeatureRule(
            name='forbidden',source_alias='quality',operation='direct',column='serial')]}))


def test_static_model_preview_and_validation_are_protocol_scoped(linked):
    foundation,_,tasks,spec=build_static(linked)
    v=foundation.publish_view('a',spec)
    bridge=TaskViewModelBridge(foundation,tasks,None)
    available=bridge.available_features('a',v['view_id'])
    assert available['anchor_kind']=='row_independent'
    assert available['recommendation']['validation_kind']=='kfold'
    assert available['distinct_decision_times']==1  # empty clock is NOT a synthetic series
    response=bridge.register_task('a',v['view_id'],ViewModelRequest(
        name='Static results evaluation',features=['temp','pressure'],validation_kind='kfold',folds=3))
    assert response['preflight']['ready'],response['preflight']
    assert response['task']['spec']['time']['event_time_column'] is None
    assert response['task']['spec']['validation']['kind']=='kfold'
    for split in ('temporal_holdout','leave_device_out','rolling_origin'):
        with pytest.raises(FoundationError,match='cannot claim temporal'):
            bridge.register_task('a',v['view_id'],ViewModelRequest(
                name='Unsafe time',features=['temp'],validation_kind=split))
    with pytest.raises(FoundationError,match='reviewed entity key'):
        bridge.register_task('a',v['view_id'],ViewModelRequest(
            name='Ungrouped',features=['temp'],validation_kind='group_kfold'))


def test_static_classification_stratified_and_real_worker(linked):
    foundation, modeling,tasks,spec=build_static(linked,n=120,label=True,grouped=False)
    published=foundation.publish_view('a',spec)
    runs=ModelTaskRunService(tasks,modeling)
    bridge=TaskViewModelBridge(foundation,tasks,runs)
    advice=bridge.available_features('a',published['view_id'])
    assert advice['recommendation']['validation_kind']=='stratified_kfold'
    request=ViewModelRequest(name='Independent quality test',features=['temp','pressure'],
        task_kind='tabular_classification',positive_values=['1'],negative_values=['0'],
        validation_kind='stratified_kfold',folds=2,confirm_target=True,
        confirm_availability=True,confirm_split=True,queue_after_approval=True)
    created=bridge.register_task('a',published['view_id'],request)
    assert created['status']=='queued',created
    assert runs.work_once() is True
    report=runs.get('a',created['run']['run_id'])
    assert report['effective_state']=='succeeded',report.get('error_message')
    assert report['result']['primary_metric']=='average_precision'
    evidence=bridge.evaluation('a',published['view_id'])
    assert evidence['status']=='verified'
    assert evidence['validation_protocol']=='stratified_kfold'


def test_static_same_sample_id_requires_confirmed_entity_for_group(linked):
    foundation,_,tasks,spec=build_static(linked,grouped=True)
    view=foundation.publish_view('a',spec)
    bridge=TaskViewModelBridge(foundation,tasks,None)
    result=bridge.register_task('a',view['view_id'],ViewModelRequest(
        name='Grouped machines',features=['temp'],validation_kind='group_kfold',folds=2))
    assert result['preflight']['ready'],result['preflight']


def test_repeated_entities_must_use_group_holdout(linked):
    foundation,_,tasks,spec=build_static(linked,grouped=True)
    v=foundation.publish_view('a',spec)
    bridge=TaskViewModelBridge(foundation,tasks,None)
    advice=bridge.available_features('a',v['view_id'])
    assert advice['repeated_entity_groups']
    assert advice['recommendation']['validation_kind']=='group_kfold'
    with pytest.raises(FoundationError,match='Repeated entity IDs'):
        bridge.register_task('a',v['view_id'],ViewModelRequest(
            name='Unsafe group mix',features=['temp'],validation_kind='kfold'))
    assert bridge.register_task('a',v['view_id'],ViewModelRequest(
        name='Safe group holdout',features=['temp'],validation_kind='group_kfold',folds=2))['preflight']['ready']


def test_static_transform_keeps_unit_and_missing_clock_evidence(linked):
    foundation,_,_,spec=build_static(linked)
    transform=FeatureRule(name='pressure_zero',source_alias='quality',operation='direct_zero_indicator',column='pressure')
    v=foundation.publish_view('a',TaskViewInput.model_validate({**spec.model_dump(),'features':[transform.model_dump()]}))
    view=foundation.view('a',v['view_id'])
    assert view['field_visibility_contract']['pressure_zero']['unit']=='1'
    assert view['field_visibility_contract']['pressure_zero']['availability_role']=='reviewed_static'
    assert all(row['decision_at']=='' for row in foundation.view_rows('a',v['view_id'],limit=120)['items'])
