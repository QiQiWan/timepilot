import csv
import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest
import yaml

from timepilot.data_foundation.contracts import FoundationError
from timepilot.data_foundation.model_assets import ModelAssets
from timepilot.data_foundation.model_bindings import ModelDataBindings
from timepilot.data_foundation.model_hub import ModelHub
from timepilot.data_foundation.model_jobs import ModelInferenceJobs
from timepilot.data_foundation import result_workbench
from timepilot.data_foundation.result_workbench import ResultSelection
from test_sequence_forecast import setup


def package_bytes(name='binding-linear-model', max_batch_size=2):
    input_schema = {
        'type': 'object',
        'properties': {
            'features': {'type': 'object', 'properties': {'x': {'type': 'array', 'items': {'type': 'number'}}},
                         'required': ['x'], 'additionalProperties': False},
            'index': {'type': 'array', 'items': {'type': 'string'}},
            'metadata': {'type': 'object'},
        },
        'required': ['features', 'index'], 'additionalProperties': False,
    }
    output_schema = {'type': 'object', 'properties': {
        'predictions': {'type': 'array', 'items': {'type': 'number'}},
        'metadata': {'type': 'object'},
    }, 'required': ['predictions'], 'additionalProperties': False}
    manifest = {
        'api_version': 'timepilot.ai/v1', 'kind': 'ModelPackage',
        'metadata': {'name': name, 'version': '1.0.0'},
        'spec': {
            'task': {'family': 'time_series_forecasting', 'target': 'target'},
            'implementation': {'type': 'python_adapter', 'entrypoint': 'src/model.py:Predictor'},
            'runtime': {'python': '3.12', 'framework': 'python'},
            'artifacts': {'directory': 'artifacts'},
            'contracts': {'input': 'contracts/input.schema.json', 'output': 'contracts/output.schema.json'},
            'resources': {'cpu': 1, 'memory_mb': 1024, 'gpu_count': 0},
            'inference': {'mode': 'batch', 'timeout_seconds': 30, 'max_batch_size': max_batch_size},
        },
    }
    source = '''class Predictor:
    def load(self, context):
        self.loaded = True
    def predict(self, batch, context):
        return {"predictions": [float(v) * 2.0 for v in batch.features["x"]]}
    def health(self):
        return {"ready": True}
    def close(self):
        self.loaded = False
'''
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('manifest.yaml', yaml.safe_dump(manifest))
        archive.writestr('src/model.py', source)
        archive.writestr('contracts/input.schema.json', json.dumps(input_schema))
        archive.writestr('contracts/output.schema.json', json.dumps(output_schema))
    return out.getvalue()


def fake_task_view(service, tmp_path, monkeypatch, rows):
    view_id = 'a' * 24
    folder = tmp_path / 'bound-view'
    folder.mkdir()
    path = folder / 'data.csv'
    columns = list(rows[0])
    with path.open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    view_doc = {
        'view_id': view_id, 'row_count': len(rows), 'columns': columns,
        'data_sha256': digest, 'lineage_sha256': hashlib.sha256(b'lineage').hexdigest(),
        'bundle_id': 'bundle-1', 'compiler_version': 'tp-task-compiler-1.9',
        'target_column': 'target', 'forecast_contract': None,
        'encoding_contract': {'encoding': 'utf-8'}, 'history_contract': {},
        'standardization_sources': {'sales': {'contract_sha256': '3'*64}},
        'mapping_sets': {}, 'availability_review': {'status': 'reviewed'},
        'anchor_kind': 'temporal', 'group_key_confirmed': True,
        'compile_backend': 'csv', 'requires_recompile': False,
    }
    with service.catalog._db() as db:
        db.execute('''INSERT OR REPLACE INTO df_task_views(project_id,view_id,bundle_id,spec_sha256,
            source_snapshot_sha256,data_sha256,lineage_sha256,document,created_at)
            VALUES(?,?,?,?,?,?,?,?,?)''', ('a', view_id, 'test-bundle', '0'*64, '1'*64, digest,
                '2'*64, '{}', '2026-12-01T00:00:00Z'))
    monkeypatch.setattr(service, 'view', lambda pid, requested: view_doc if requested == view_id else (_ for _ in ()).throw(KeyError('Task view not found')))
    monkeypatch.setattr(service, 'view_path', lambda pid, requested: folder if requested == view_id else (_ for _ in ()).throw(KeyError('Task view not found')))
    return view_id, digest, path


def test_taskview_binding_chunks_cpu_predictions_and_result_workbench(tmp_path, monkeypatch):
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME', 'local-dev')
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE', '1')
    service, _, _ = setup(tmp_path)
    rows = [
        {'sample_id': f's{i}', 'entity_id': f'vehicle-{i}', 'decision_at': '2026-01-01',
         'target_at': f'2026-{i+2:02d}-01', 'target': str(i * 10), 'source_row': str(i + 1),
         'sales_lag_1': str(i * 5)} for i in range(1, 6)
    ]
    view_id, source_sha, _ = fake_task_view(service, tmp_path, monkeypatch, rows)
    hub = ModelHub(service)
    imported = hub.import_package('a', package_bytes())
    assert hub.build('a', imported['model_id'], '1.0.0')['status'] == 'ready'
    jobs = ModelInferenceJobs(service)
    bindings = ModelDataBindings(service, jobs)
    binding = bindings.create('a', {
        'model_id': imported['model_id'], 'version': '1.0.0', 'source_view_id': view_id,
        'mapping': {'feature_map': {'x': 'sales_lag_1'}, 'unit': 'vehicles', 'horizon': 1},
    })
    assert binding['source_sha256'] == source_sha
    preview = bindings.preview('a', binding['binding_id'], limit=2)
    assert preview['input']['features']['x'] == [5.0, 10.0]
    assert preview['input']['index'] == ['s1', 's2']
    submitted = bindings.submit('a', binding['binding_id'])
    assert submitted['status'] == 'queued'
    assert submitted['chunk_count'] == 3
    try:
        assert jobs.work_once() is True
        assert jobs.work_once() is True
        assert jobs.work_once() is True
        completed = bindings.get_run('a', submitted['binding_run_id'])
        assert completed['status'] == 'succeeded'
        assert completed['completed_chunks'] == 3
        bundle = bindings.result_bundle('a', submitted['binding_run_id'])
        assert len(bundle['rows']) == 5
        assert bundle['rows'][0]['prediction'] == 10.0
        assert bundle['rows'][0]['actual'] == 10.0
        registry = ModelAssets(service)
        selection = ResultSelection(kind='model_hub_batch', reference=submitted['binding_run_id'])
        page = result_workbench.page(registry, 'a', selection, offset=0, limit=10)
        assert page['manifest']['rows'] == 5
        assert len(page['items']) == 5
        report = result_workbench.report(registry, 'a', selection)
        assert report['groups'][0]['scored'] == 5
        options = result_workbench.options(registry, 'a', 'model_hub_batch', submitted['binding_run_id'], submitted['binding_run_id'])
        assert options['choices'][0]['evidence_sha256'] == bundle['evidence_sha256']
        directory = result_workbench.directory(registry, 'a')
        assert any(x['kind'] == 'model_hub_batch' and x['reference'] == submitted['binding_run_id'] for x in directory['items'])
        lineage = bindings.lineage('a', submitted['binding_run_id'], 's1')
        assert lineage['prediction_lineage']['source_data_sha256'] == source_sha
        selection = selection.model_copy(update={'expected_evidence_sha256': bundle['evidence_sha256']})
        line = result_workbench.lineage(registry, 'a', selection, page['items'][0]['prediction_id'])
        assert line['lineage']['prediction_lineage']['sample_id'] == 's1'
    finally:
        jobs.close()


def test_binding_rejects_missing_feature_mapping_and_unknown_column(tmp_path, monkeypatch):
    service, _, _ = setup(tmp_path)
    rows = [{'sample_id': 's1', 'entity_id': 'v1', 'decision_at': '2026-01-01',
             'target_at': '2026-02-01', 'target': '2', 'source_row': '1', 'sales_lag_1': '1'}]
    view_id, _, _ = fake_task_view(service, tmp_path, monkeypatch, rows)
    hub = ModelHub(service)
    imported = hub.import_package('a', package_bytes(name='mapping-reject-model'))
    bindings = ModelDataBindings(service)
    with pytest.raises(FoundationError, match='Missing mappings'):
        bindings.create('a', {'model_id': imported['model_id'], 'version': '1.0.0',
            'source_view_id': view_id, 'mapping': {'feature_map': {}}})
    with pytest.raises(FoundationError, match='does not exist'):
        bindings.create('a', {'model_id': imported['model_id'], 'version': '1.0.0',
            'source_view_id': view_id, 'mapping': {'feature_map': {'x': 'missing_column'}}})
    with pytest.raises(FoundationError, match='Target label columns'):
        bindings.create('a', {'model_id': imported['model_id'], 'version': '1.0.0',
            'source_view_id': view_id, 'mapping': {'feature_map': {'x': 'target'}}})
    with pytest.raises(FoundationError, match='Target label columns'):
        bindings.create('a', {'model_id': imported['model_id'], 'version': '1.0.0',
            'source_view_id': view_id, 'mapping': {'feature_map': {'x': 'sales_lag_1'}, 'actual_column': 'sales_lag_1'}})


def test_binding_rejects_changed_taskview_snapshot(tmp_path, monkeypatch):
    service, _, _ = setup(tmp_path)
    rows = [{'sample_id': 's1', 'entity_id': 'v1', 'decision_at': '2026-01-01',
             'target_at': '2026-02-01', 'target': '2', 'source_row': '1', 'sales_lag_1': '1'}]
    view_id, digest, _ = fake_task_view(service, tmp_path, monkeypatch, rows)
    hub = ModelHub(service)
    imported = hub.import_package('a', package_bytes(name='snapshot-pin-model'))
    bindings = ModelDataBindings(service)
    binding = bindings.create('a', {'model_id': imported['model_id'], 'version': '1.0.0',
        'source_view_id': view_id, 'mapping': {'feature_map': {'x': 'sales_lag_1'}}})
    changed = {'view_id': view_id, 'row_count': 1, 'columns': list(rows[0]),
               'data_sha256': '0' * 64, 'lineage_sha256': hashlib.sha256(b'lineage').hexdigest(),
               'bundle_id': 'bundle-1', 'compiler_version': 'tp-task-compiler-1.9',
               'encoding_contract': {'encoding': 'utf-8'}, 'history_contract': {},
               'standardization_sources': {'sales': {'contract_sha256': '3'*64}},
               'mapping_sets': {}, 'availability_review': {'status': 'reviewed'},
               'target_column': 'target', 'anchor_kind': 'temporal', 'requires_recompile': False}
    monkeypatch.setattr(service, 'view', lambda pid, requested: changed)
    with pytest.raises(FoundationError, match='source or lineage has changed'):
        bindings.get('a', binding['binding_id'])


def test_model_hub_data_source_and_binding_api(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from timepilot.data_foundation.api import create_data_foundation_router

    service, _, _ = setup(tmp_path)
    rows = [{'sample_id': 's1', 'entity_id': 'v1', 'decision_at': '2026-01-01',
             'target_at': '2026-02-01', 'target': '2', 'source_row': '1', 'sales_lag_1': '1', 'x': '1.5'}]
    view_id, _, _ = fake_task_view(service, tmp_path, monkeypatch, rows)
    hub = ModelHub(service)
    imported = hub.import_package('a', package_bytes(name='binding-api-model'))
    app = FastAPI()
    app.include_router(create_data_foundation_router(service))
    client = TestClient(app)
    base = '/api/v1/projects/a/data-foundation/model-hub'
    sources = client.get(base + '/data-sources')
    assert sources.status_code == 200, sources.text
    assert sources.json()['items'][0]['view_id'] == view_id
    suggestion = client.get(base + f'/binding-template?model_id={imported["model_id"]}&version=1.0.0&source_view_id={view_id}')
    assert suggestion.status_code == 200, suggestion.text
    assert suggestion.json()['mapping']['feature_map'] == {'x': 'x'}
    created = client.post(base + '/bindings', json={
        'model_id': imported['model_id'], 'version': '1.0.0', 'source_view_id': view_id,
        'mapping': {'feature_map': {'x': 'sales_lag_1'}}})
    assert created.status_code == 201, created.text
    rejected_extra = client.post(base + '/bindings', json={
        'model_id': imported['model_id'], 'version': '1.0.0', 'source_view_id': view_id,
        'mapping': {'feature_map': {'x': 'sales_lag_1'}}, 'unsafe': True})
    assert rejected_extra.status_code == 422
    binding_id = created.json()['binding_id']
    preview = client.post(base + f'/bindings/{binding_id}/preview?limit=1', json={})
    assert preview.status_code == 200, preview.text
    assert preview.json()['input']['features']['x'] == [1.0]
    other_project = client.get(base.replace('/a/', '/b/') + f'/bindings/{binding_id}')
    assert other_project.status_code == 404
    retry_missing = client.post(base + '/binding-runs/not-a-real-run/retry', json={})
    assert retry_missing.status_code == 404


def test_binding_submission_is_cpu_only_and_caps_chunk_count(tmp_path, monkeypatch):
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME', 'local-dev')
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE', '1')
    service, _, _ = setup(tmp_path)
    rows = [{'sample_id': f's{i}', 'entity_id': f'v{i}', 'decision_at': '2026-01-01',
             'target_at': '2026-02-01', 'target': '2', 'source_row': str(i), 'sales_lag_1': '1'}
            for i in range(1, 5)]
    view_id, _, _ = fake_task_view(service, tmp_path, monkeypatch, rows)
    hub = ModelHub(service)
    imported = hub.import_package('a', package_bytes(name='cpu-only-binding-model', max_batch_size=1))
    hub.build('a', imported['model_id'], '1.0.0')
    jobs = ModelInferenceJobs(service)
    bindings = ModelDataBindings(service, jobs)
    binding = bindings.create('a', {'model_id': imported['model_id'], 'version': '1.0.0',
        'source_view_id': view_id, 'mapping': {'feature_map': {'x': 'sales_lag_1'}}})
    try:
        run = bindings.submit('a', binding['binding_id'])
        assert run['chunk_count'] == 4
        with service.catalog._db() as db:
            request = json.loads(db.execute('SELECT request_json FROM mh_prediction_jobs WHERE job_id=?',
                                             (run['jobs'][0]['job_id'],)).fetchone()[0])
        assert request['device'] == 'cpu'
        assert request['_timepilot']['source_data_sha256'] == binding['source_sha256']
        assert request['_timepilot']['source_lineage_sha256'] == binding['source_lineage_sha256']
        assert request['_timepilot']['source_contract_sha256'] == binding['source_contract_sha256']
        assert 'actual' not in request['input'].get('metadata', {})
        assert request['_timepilot']['rows'][0]['actual'] == 2.0
    finally:
        jobs.close()


def test_runner_applies_cpu_thread_budget(monkeypatch):
    from timepilot.model_runtime.runner import _configure_cpu_threads
    monkeypatch.setenv('TIMEPILOT_MODEL_CPU_THREADS', '3')
    assert _configure_cpu_threads() == 3
    for key in ('OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'OPENBLAS_NUM_THREADS',
                'NUMEXPR_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS'):
        assert __import__('os').environ[key] == '3'


def test_binding_run_cancels_only_queued_child_jobs(tmp_path, monkeypatch):
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME', 'local-dev')
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE', '1')
    service, _, _ = setup(tmp_path)
    rows = [{'sample_id': f's{i}', 'entity_id': f'v{i}', 'decision_at': '2026-01-01',
             'target_at': '2026-02-01', 'target': str(i), 'source_row': str(i), 'sales_lag_1': '1'}
            for i in range(1, 4)]
    view_id, _, _ = fake_task_view(service, tmp_path, monkeypatch, rows)
    hub = ModelHub(service)
    imported = hub.import_package('a', package_bytes(name='cancel-binding-model', max_batch_size=1))
    hub.build('a', imported['model_id'], '1.0.0')
    jobs = ModelInferenceJobs(service)
    bindings = ModelDataBindings(service, jobs)
    binding = bindings.create('a', {'model_id': imported['model_id'], 'version': '1.0.0',
        'source_view_id': view_id, 'mapping': {'feature_map': {'x': 'sales_lag_1'}}})
    try:
        run = bindings.submit('a', binding['binding_id'])
        cancelled = bindings.cancel_run('a', run['binding_run_id'])
        assert cancelled['status'] == 'cancelled'
        assert all(job['status'] == 'cancelled' for job in cancelled['jobs'])
    finally:
        jobs.close()


def test_binding_pins_dataset_bundle_and_standardization_contracts(tmp_path, monkeypatch):
    service, _, _ = setup(tmp_path)
    rows = [{'sample_id': 's1', 'entity_id': 'v1', 'decision_at': '2026-01-01',
             'target_at': '2026-02-01', 'target': '2', 'source_row': '1', 'sales_lag_1': '1'}]
    view_id, _, _ = fake_task_view(service, tmp_path, monkeypatch, rows)
    hub = ModelHub(service)
    imported = hub.import_package('a', package_bytes(name='contract-pin-model'))
    bindings = ModelDataBindings(service)
    binding = bindings.create('a', {'model_id': imported['model_id'], 'version': '1.0.0',
        'source_view_id': view_id, 'mapping': {'feature_map': {'x': 'sales_lag_1'}}})
    original = service.view('a', view_id)
    changed = {**original, 'standardization_sources': {'sales': {'contract_sha256': '9'*64}}}
    monkeypatch.setattr(service, 'view', lambda pid, requested: changed)
    with pytest.raises(FoundationError, match='DatasetBundle/DataContract lineage has changed'):
        bindings.get('a', binding['binding_id'])


def test_result_workbench_rejects_tampered_model_output_receipt(tmp_path, monkeypatch):
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME', 'local-dev')
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE', '1')
    service, _, _ = setup(tmp_path)
    rows = [{'sample_id': f's{i}', 'entity_id': f'v{i}', 'decision_at': '2026-01-01',
             'target_at': '2026-02-01', 'target': str(i), 'source_row': str(i), 'sales_lag_1': '1'}
            for i in range(1, 3)]
    view_id, _, _ = fake_task_view(service, tmp_path, monkeypatch, rows)
    hub = ModelHub(service)
    imported = hub.import_package('a', package_bytes(name='receipt-tamper-model', max_batch_size=2))
    hub.build('a', imported['model_id'], '1.0.0')
    jobs = ModelInferenceJobs(service)
    bindings = ModelDataBindings(service, jobs)
    binding = bindings.create('a', {'model_id': imported['model_id'], 'version': '1.0.0',
        'source_view_id': view_id, 'mapping': {'feature_map': {'x': 'sales_lag_1'}}})
    try:
        run = bindings.submit('a', binding['binding_id'])
        assert jobs.work_once()
        assert bindings.get_run('a', run['binding_run_id'])['status'] == 'succeeded'
        with service.catalog._db() as db:
            run_id = db.execute('SELECT result_run_id FROM mh_prediction_jobs WHERE job_id=?',
                                 (run['jobs'][0]['job_id'],)).fetchone()['result_run_id']
            db.execute('UPDATE mh_prediction_runs SET output_json=? WHERE run_id=?',
                       (json.dumps({'predictions':[999.0,999.0]}), run_id))
        with pytest.raises(FoundationError, match='output checksum mismatch'):
            bindings.result_bundle('a', run['binding_run_id'])
    finally:
        jobs.close()
