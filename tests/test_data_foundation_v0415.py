"""Real signed snapshots, real scikit-learn predictions and paired-fold evaluation."""
from __future__ import annotations

import copy
import csv
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import FoundationError, ViewModelRequest
from timepilot.data_foundation.evaluation import compile_evaluation
from timepilot.data_foundation.model_bridge import TaskViewModelBridge
from timepilot.model_task_execution import ModelTaskRunService
from test_data_foundation_v0411 import linked


def _trained(linked, classification=False):
    foundation, _, modeling, tasks, _, spec, _ = linked
    if classification:
        spec = spec.model_copy(update={'target_column': 'defect_flag'})
    view = foundation.publish_view('a', spec)
    runs = ModelTaskRunService(tasks, modeling)
    bridge = TaskViewModelBridge(foundation, tasks, runs)
    request = ViewModelRequest(name='Evidence with signed SampleAnchor',
        task_kind='tabular_classification' if classification else 'tabular_regression',
        features=['load_x', 'rated'],
        positive_values=['1'] if classification else [],
        negative_values=['0'] if classification else [],
        confirm_target=True, confirm_availability=True, confirm_split=True,
        queue_after_approval=True)
    queued = bridge.register_task('a', view['view_id'], request)
    assert runs.work_once() is True
    run = runs.get('a', queued['run']['run_id'])
    assert run['state'] == 'succeeded'
    return foundation, tasks, runs, bridge, view, queued, run


def test_signed_regression_comparison_reconciles_anchors_and_shared_folds(linked):
    foundation, tasks, runs, bridge, view, queued, run = _trained(linked)
    report = bridge.evaluation('a', view['view_id'], limit=5)
    assert report['status'] == 'verified'
    jsonschema = pytest.importorskip('jsonschema')
    import json
    schema = json.loads((Path(__file__).parents[1]/'contracts/data_foundation/paired_evaluation.schema.json').read_text(encoding='utf-8'))
    jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.Draft202012Validator(schema).validate(report)
    assert report['slice_diagnostics']['month']
    assert report['cross_device_holdout'] is False
    assert report['source_sha256'] == view['data_sha256']
    assert report['result_sha256'] == run['result_sha256']
    assert report['prediction_manifest_sha256'] == run['prediction_asset']['manifest_sha256']
    assert report['models'] == ['baseline', 'linear', 'forest']
    assert report['paired_loss_name'] == 'absolute_error'
    assert report['paired_validation_rows'] >= 15
    assert report['validation_predictions'] == 3*report['paired_validation_rows']
    assert report['samples']['limit'] == 5
    assert len(report['samples']['items']) == 5
    fold = report['fold_comparisons'][0]
    assert fold['paired_loss']['baseline']['mean_loss_improvement_vs_baseline'] == 0
    assert fold['paired_loss']['linear']['paired_rows'] == fold['validation_rows']
    assert fold['validation_sample_ids_sha256'] == run['result']['folds'][0]['validation_sample_ids_sha256']
    assert run['result']['sample_anchor_evidence']['source_sha256'] == view['data_sha256']
    # A second read is byte-and-protocol deterministic, no new model fitting.
    again = bridge.evaluation('a', view['view_id'], limit=5)
    assert report == again
    assert bridge.evaluation('a', view['view_id'], offset=5, limit=3)['evaluation_sha256'] == report['evaluation_sha256']
    sample = report['samples']['items'][0]['sample_id']
    picked = bridge.evaluation('a', view['view_id'], sample_id=sample)
    assert picked['samples']['total'] >= 1
    assert all(row['sample_id'] == sample for row in picked['samples']['items'])
    lineage = foundation.view('a', view['view_id'], sample_id=sample)
    assert lineage['sample_lineage']['sample_id'] == sample


def test_binary_comparison_keeps_ap_and_paired_brier_different(linked):
    _, _, _, bridge, view, _, run = _trained(linked, classification=True)
    output = bridge.evaluation('a', view['view_id'])
    assert output['primary_metric'] == 'average_precision'
    assert output['paired_loss_name'] == 'brier_probability_loss'
    assert 0 <= output['fold_comparisons'][0]['paired_loss']['linear']['win_rate_vs_baseline'] <= 1
    assert output['model_primary_mean'] == run['result']['summary']
    assert output['fold_comparisons'][0]['primary_metric']['forest'] >= 0
    assert output['fold_comparisons'][0]['primary_metric']['forest'] <= 1


def test_incomplete_folds_and_modified_signed_predictions_fail_closed(linked, tmp_path):
    foundation, tasks, runs, bridge, view, queued, run = _trained(linked)
    csv_path, asset = runs.predictions.verified_csv_file('a', queued['model_task_id'], run['run_id'])
    args = dict(view=foundation.view('a', view['view_id']),
        view_path=foundation.view_path('a', view['view_id']),run=copy.deepcopy(run),
        task=tasks.get('a', queued['model_task_id']),prediction_path=csv_path,
        prediction_asset=asset)
    # Mismatched fold hashes are caught even if all predictor rows exist.
    altered = copy.deepcopy(args)
    altered['run']['result']['folds'][0]['validation_index_sha256'] = '0'*64
    with pytest.raises(FoundationError, match='protocol signature|Validation index hash'):
        compile_evaluation(**altered)
    # Dropping the forest's first validation prediction violates the 1:1 protocol.
    reduced = tmp_path/'reduced.csv'
    with csv_path.open(newline='',encoding='utf-8') as handle:
        reader=csv.DictReader(handle);rows=list(reader);keys=reader.fieldnames
    rows = [r for i,r in enumerate(rows) if i!=len(rows)-1]
    with reduced.open('w',newline='',encoding='utf-8') as handle:
        writer=csv.DictWriter(handle,fieldnames=keys);writer.writeheader();writer.writerows(rows)
    with pytest.raises(FoundationError, match='row count differs|not paired'):
        compile_evaluation(**{**args,'prediction_path':reduced})
    # All authoritative API reads independently verify original content hash.
    with csv_path.open('a',encoding='utf-8') as handle:handle.write('tampered\n')
    with pytest.raises(ValueError, match='checksum'):
        bridge.evaluation('a',view['view_id'])


def test_api_is_project_scoped_and_pending_status_is_not_fabricated(linked):
    foundation, _, modeling, tasks, _, spec, _ = linked
    view=foundation.publish_view('a',spec)
    runs=ModelTaskRunService(tasks,modeling)
    bridge=TaskViewModelBridge(foundation,tasks,runs)
    app=FastAPI();app.include_router(create_data_foundation_router(foundation,bridge))
    path=f'/api/v1/projects/a/data-foundation/task-views/{view["view_id"]}/model-task/evaluation'
    with TestClient(app) as client:
        assert client.get(path).json()['status']=='no_task'
        assert client.get(path.replace('/a/','/b/')).status_code==404
        assert client.get(path,params={'limit':100}).status_code==422
    request=ViewModelRequest(name='Preflight only',features=['load_x','rated'])
    bridge.register_task('a',view['view_id'],request)
    with TestClient(app) as client:
        assert client.get(path).json()['status']=='not_started'


def test_api_success_bounded_pages_and_lineage(linked):
    foundation, _, _, bridge, view, _, _ = _trained(linked)
    app=FastAPI();app.include_router(create_data_foundation_router(foundation,bridge))
    root=f'/api/v1/projects/a/data-foundation/task-views/{view["view_id"]}'
    with TestClient(app) as client:
        resp=client.get(root+'/model-task/evaluation',params={'limit':2})
        assert resp.status_code==200,resp.text
        data=resp.json()
        assert data['status']=='verified'
        assert len(data['samples']['items'])==2
        sample=data['samples']['items'][0]['sample_id']
        assert client.get(root+'/model-task/evaluation',params={'sample_id':sample}).json()['samples']['total']>=1
        assert client.get(root,params={'sample_id':sample}).json()['sample_lineage']['sample_id']==sample
        assert client.get(root+'/model-task/evaluation',params={'limit':51}).status_code==422
        assert client.get(root+'/model-task/evaluation',params={'sample_id':'../../x'}).status_code==422
        assert client.get(root.replace('/a/','/b/')+'/model-task/evaluation').status_code==404


def test_two_rolling_folds_have_separate_signed_anchors_and_paired_models(linked):
    foundation, _, modeling, tasks, _, spec, _ = linked
    view = foundation.publish_view('a', spec)
    runs = ModelTaskRunService(tasks, modeling)
    bridge = TaskViewModelBridge(foundation, tasks, runs)
    queued = bridge.register_task('a', view['view_id'], ViewModelRequest(
        name='Two rolling audit folds',features=['load_x', 'rated'],
        validation_kind='rolling_origin',folds=2,
        confirm_target=True,confirm_availability=True,confirm_split=True,
        queue_after_approval=True))
    runs.work_once()
    model_run=runs.get('a',queued['run']['run_id'])
    assert model_run['state']=='succeeded',model_run
    report=bridge.evaluation('a',view['view_id'])
    assert report['fold_count']==2
    assert len(report['fold_comparisons'])==2
    for f in report['fold_comparisons']:
        assert f['train_rows']>=40
        assert f['validation_rows']>=15
        assert f['paired_loss']['linear']['paired_rows']==f['validation_rows']
    assert report['paired_validation_rows']==sum(f['validation_rows'] for f in report['fold_comparisons'])
    assert report['fold_comparisons'][0]['train_index_sha256'] != report['fold_comparisons'][1]['train_index_sha256']
