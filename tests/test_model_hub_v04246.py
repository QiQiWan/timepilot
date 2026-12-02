import csv
import hashlib
import io
import json
import zipfile

import pytest
import yaml

from timepilot.data_foundation.contracts import FoundationError
from timepilot.data_foundation.model_bindings import ModelDataBindings
from timepilot.data_foundation.model_hub import ModelHub
from timepilot.data_foundation.model_jobs import ModelInferenceJobs
from timepilot.model_runtime.benchmark import batch_size, percentile
from test_model_bindings_v04245 import fake_task_view, package_bytes
from test_sequence_forecast import setup


def _package_with_source(source: str, *, name: str, max_batch_size: int = 1) -> bytes:
    original = package_bytes(name=name, max_batch_size=max_batch_size)
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(original), 'r') as src, zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            data = source.encode('utf-8') if item.filename == 'src/model.py' else src.read(item.filename)
            dst.writestr(item.filename, data)
    return output.getvalue()


def _rows(count: int):
    return [
        {'sample_id': f's{i}', 'entity_id': f'vehicle-{i}', 'decision_at': '2026-01-01',
         'target_at': '2026-02-01', 'target': str(i * 10), 'source_row': str(i + 1),
         'sales_lag_1': str(i * 5)}
        for i in range(count)
    ]


def _create_binding(service, tmp_path, monkeypatch, *, count: int, package: bytes):
    view_id, source_sha, path = fake_task_view(service, tmp_path, monkeypatch, _rows(count))
    hub = ModelHub(service)
    imported = hub.import_package('a', package)
    assert imported['version'] == '1.0.0'
    assert hub.build('a', imported['model_id'], '1.0.0')['status'] == 'ready'
    jobs = ModelInferenceJobs(service)
    bindings = ModelDataBindings(service, jobs)
    binding = bindings.create('a', {
        'model_id': imported['model_id'], 'version': '1.0.0', 'source_view_id': view_id,
        'mapping': {'feature_map': {'x': 'sales_lag_1'}, 'unit': 'vehicles', 'horizon': 1},
    })
    assert binding['source_sha256'] == source_sha
    return hub, jobs, bindings, binding, path


def test_taskview_actual_bytes_are_rechecked_before_preview(tmp_path, monkeypatch):
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME', 'local-dev')
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE', '1')
    service, _, _ = setup(tmp_path)
    _, _, bindings, binding, path = _create_binding(
        service, tmp_path, monkeypatch, count=2,
        package=package_bytes(name='taskview-hash-check', max_batch_size=2))
    path.write_text(path.read_text(encoding='utf-8') + '\n', encoding='utf-8')
    with pytest.raises(FoundationError, match='data.csv SHA256 differs'):
        bindings.preview('a', binding['binding_id'])


def test_large_binding_dispatches_chunks_in_bounded_windows_and_completes(tmp_path, monkeypatch):
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME', 'local-dev')
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE', '1')
    service, _, _ = setup(tmp_path)
    _, jobs, bindings, binding, _ = _create_binding(
        service, tmp_path, monkeypatch, count=65,
        package=package_bytes(name='many-chunk-model', max_batch_size=1))
    submitted = bindings.submit('a', binding['binding_id'])
    assert submitted['chunk_count'] == 65
    assert len(submitted['jobs']) == 8
    assert submitted['pending_chunks'] == 57
    assert submitted['status'] == 'queued'

    # Complete two chunks, stop the worker, then resume the same durable run
    # with a fresh supervisor instance to exercise restart recovery.
    jobs.work_once()
    jobs.work_once()
    jobs.close()
    jobs = ModelInferenceJobs(service)
    bindings = ModelDataBindings(service, jobs)
    for _ in range(100):
        jobs.work_once()
    completed = bindings.get_run('a', submitted['binding_run_id'])
    assert completed['status'] == 'succeeded'
    assert completed['completed_chunks'] == 65
    assert completed['pending_chunks'] == 0
    bundle = bindings.result_bundle('a', submitted['binding_run_id'])
    assert len(bundle['rows']) == 65
    assert bundle['rows'][0]['prediction'] == 0.0
    assert bundle['rows'][-1]['prediction'] == 640.0
    jobs.close()


def test_binding_chunk_waits_on_queue_capacity_instead_of_becoming_failed(tmp_path, monkeypatch):
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME', 'local-dev')
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE', '1')
    service, _, _ = setup(tmp_path)
    _, jobs, bindings, binding, _ = _create_binding(
        service, tmp_path, monkeypatch, count=1,
        package=package_bytes(name='queue-backpressure-model', max_batch_size=1))
    original_submit = jobs.submit
    def queue_full(*args, **kwargs):
        raise FoundationError('Model inference queue is full (50 active jobs)')
    monkeypatch.setattr(jobs, 'submit', queue_full)
    run = bindings.submit('a', binding['binding_id'])
    assert run['status'] == 'queued'
    assert run['pending_chunks'] == 1
    assert run['failed_chunks'] == 0
    monkeypatch.setattr(jobs, 'submit', original_submit)
    jobs.work_once()
    assert bindings.get_run('a', run['binding_run_id'])['status'] == 'succeeded'
    jobs.close()


def test_completed_pre_v04246_binding_run_remains_readable_without_chunk_rows(tmp_path, monkeypatch):
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME', 'local-dev')
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE', '1')
    service, _, _ = setup(tmp_path)
    _, jobs, bindings, binding, _ = _create_binding(
        service, tmp_path, monkeypatch, count=2,
        package=package_bytes(name='legacy-binding-run', max_batch_size=2))
    run = bindings.submit('a', binding['binding_id'])
    assert jobs.work_once()
    assert bindings.get_run('a', run['binding_run_id'])['status'] == 'succeeded'
    with service.catalog._db() as db:
        db.execute('DELETE FROM mh_binding_chunks WHERE binding_run_id=?', (run['binding_run_id'],))
    legacy = bindings.get_run('a', run['binding_run_id'])
    assert legacy['status'] == 'succeeded'
    assert legacy['completed_chunks'] == 1
    assert len(bindings.result_bundle('a', run['binding_run_id'])['rows']) == 2
    jobs.close()


def test_failed_binding_chunk_can_be_retried_without_repeating_successful_chunks(tmp_path, monkeypatch):
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME', 'local-dev')
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE', '1')
    service, _, _ = setup(tmp_path)
    flaky_source = '''class Predictor:
    def load(self, context):
        self.failed_once = False
    def predict(self, batch, context):
        if not self.failed_once:
            self.failed_once = True
            raise RuntimeError("transient first-call failure")
        return {"predictions": [float(value) * 2.0 for value in batch.features["x"]]}
    def health(self):
        return {"ready": True}
    def close(self):
        pass
'''
    _, jobs, bindings, binding, _ = _create_binding(
        service, tmp_path, monkeypatch, count=1,
        package=_package_with_source(flaky_source, name='retry-once-model', max_batch_size=1))
    submitted = bindings.submit('a', binding['binding_id'])
    jobs.work_once()
    failed = bindings.get_run('a', submitted['binding_run_id'])
    assert failed['status'] == 'failed'
    assert failed['failed_chunks'] == 1

    retried = bindings.retry_run('a', submitted['binding_run_id'])
    assert retried['status'] == 'queued'
    jobs.work_once()
    completed = bindings.get_run('a', submitted['binding_run_id'])
    assert completed['status'] == 'succeeded'
    assert completed['completed_chunks'] == 1
    assert len(completed['jobs']) == 2
    bundle = bindings.result_bundle('a', submitted['binding_run_id'])
    assert len(bundle['rows']) == 1
    assert bundle['rows'][0]['prediction'] == 0.0
    jobs.close()


def test_cpu_first_rejects_cuda_requests(tmp_path, monkeypatch):
    service, _, _ = setup(tmp_path)
    hub = ModelHub(service)
    imported = hub.import_package('a', package_bytes(name='cpu-only-policy'))
    jobs = ModelInferenceJobs(service)
    request = {'device': 'cuda', 'input': {'features': {'x': [1.0]}, 'index': ['s1']}}
    with pytest.raises(FoundationError, match='CPU-first'):
        jobs._validate_request('a', imported['model_id'], '1.0.0', request)
    mismatched = {'device': 'cpu', 'input': {'features': {'x': [1.0, 2.0]}, 'index': ['s1']}}
    with pytest.raises(FoundationError, match='inconsistent sample counts'):
        jobs._validate_request('a', imported['model_id'], '1.0.0', mismatched)
    jobs.close()


def test_staged_chunk_path_rejects_posix_and_windows_traversal(tmp_path, monkeypatch):
    service, _, _ = setup(tmp_path)
    bindings = ModelDataBindings(service)
    for value in ('../outside.json', 'folder/../../outside.json', r'folder\..\outside.json', r'C:\temp\outside.json'):
        with pytest.raises(FoundationError, match='Invalid staged model chunk path'):
            bindings._chunk_payload_path(value)


def test_cpu_benchmark_helpers_validate_batch_and_percentiles():
    request = {'input': {'index': ['a', 'b'], 'features': {'x': [1, 2], 'z': [[1], [2]]},
                         'metadata': {'entity_id': ['e1', 'e2']}}}
    assert batch_size(request) == 2
    assert percentile([1, 2, 3, 4, 5], 0.50) == 3
    assert percentile([1, 2, 3, 4, 5], 0.95) == pytest.approx(4.8)
    with pytest.raises(ValueError, match='inconsistent sample counts'):
        batch_size({'input': {'index': ['a', 'b'], 'features': {'x': [1]}}})
    with pytest.raises(ValueError, match='inconsistent sample counts'):
        batch_size({'input': {'index': [], 'features': {'x': [1]}}})
