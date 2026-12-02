import io
import json
import zipfile
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import FoundationError
from timepilot.data_foundation.model_hub import ModelHub
from timepilot.data_foundation.model_jobs import ModelInferenceJobs
from test_sequence_forecast import setup

ROOT = Path(__file__).resolve().parents[1]


def package_bytes(source: str, *, name='persistent-test-model', warmup_input=None):
    input_schema = {
        'type': 'object', 'properties': {
            'features': {'type': 'object', 'properties': {
                'x': {'type': 'array', 'items': {'type': 'number'}}}, 'required': ['x']},
            'index': {'type': 'array'}, 'metadata': {'type': 'object'}
        }, 'required': ['features']
    }
    output_schema = {
        'type': 'object', 'properties': {
            'predictions': {'type': 'array', 'items': {'type': 'number'}},
            'metadata': {'type': 'object'}
        }, 'required': ['predictions']
    }
    manifest = {
        'api_version': 'timepilot.ai/v1', 'kind': 'ModelPackage',
        'metadata': {'name': name, 'version': '1.0.0'},
        'spec': {
            'task': {'family': 'regression'},
            'implementation': {'type': 'python_adapter', 'entrypoint': 'src/model.py:Predictor'},
            'runtime': {'python': '3.12', 'framework': 'python'},
            'artifacts': {'directory': 'artifacts'},
            'contracts': {'input': 'contracts/input.schema.json', 'output': 'contracts/output.schema.json'},
            'resources': {'cpu': 1, 'memory_mb': 1024, 'gpu_count': 0},
            'inference': {'mode': 'sync', 'timeout_seconds': 30, 'max_batch_size': 100, **({'warmup_input': warmup_input} if warmup_input is not None else {})}
        }
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('manifest.yaml', yaml.safe_dump(manifest))
        archive.writestr('src/model.py', source)
        archive.writestr('contracts/input.schema.json', json.dumps(input_schema))
        archive.writestr('contracts/output.schema.json', json.dumps(output_schema))
    return out.getvalue()


def test_persistent_runtime_reuses_loaded_model_across_jobs(tmp_path, monkeypatch):
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME', 'local-dev')
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE', '1')
    service, _, _ = setup(tmp_path)
    source = '''class Predictor:
    def load(self, context): self.calls = 0
    def predict(self, batch, context):
        self.calls += 1
        return {"predictions": [float(v) + self.calls for v in batch.features["x"]]}
    def health(self): return {"ready": True}
    def close(self): pass
'''
    hub = ModelHub(service)
    imported = hub.import_package('a', package_bytes(source))
    model_id = imported['model_id']
    hub.build('a', model_id, '1.0.0')
    jobs = ModelInferenceJobs(service)
    try:
        first = jobs.submit('a', model_id, '1.0.0', {'input': {'features': {'x': [10]}}})
        assert first['status'] == 'queued'
        assert jobs.work_once() is True
        first_done = jobs.get('a', first['job_id'])
        assert first_done['status'] == 'succeeded'
        assert first_done['result']['output']['predictions'] == [11.0]

        second = jobs.submit('a', model_id, '1.0.0', {'input': {'features': {'x': [20]}}})
        assert second['status'] == 'queued'
        assert jobs.work_once() is True
        second_done = jobs.get('a', second['job_id'])
        assert second_done['status'] == 'succeeded'
        # The same Predictor instance served both jobs; an ephemeral process
        # would reset this counter to 1 for the second request.
        assert second_done['result']['output']['predictions'] == [22.0]
        instances = jobs.runtime_instances('a')['items']
        assert len(instances) == 1
        assert instances[0]['status'] == 'ready'
        assert instances[0]['request_count'] == 2
    finally:
        jobs.close()


def test_async_job_api_submit_status_cancel_and_owner_scope(tmp_path, monkeypatch):
    service, _, _ = setup(tmp_path)
    source = '''class Predictor:
    def load(self, context): pass
    def predict(self, batch, context): return {"predictions": [float(x) for x in batch.features["x"]]}
    def health(self): return {"ready": True}
    def close(self): pass
'''
    hub = ModelHub(service)
    imported = hub.import_package('a', package_bytes(source, name='api-async-model'))
    app = FastAPI()
    app.include_router(create_data_foundation_router(service))
    client = TestClient(app)
    base = '/api/v1/projects/a/data-foundation/model-hub'
    submitted = client.post(base + f"/models/{imported['model_id']}/versions/1.0.0/jobs", json={
        'input': {'features': {'x': [1, 2]}}
    })
    assert submitted.status_code == 202, submitted.text
    job_id = submitted.json()['job_id']
    assert submitted.json()['status'] == 'queued'
    assert client.get(base + f'/jobs/{job_id}').status_code == 200
    assert client.get(base.replace('/a/', '/b/') + f'/jobs/{job_id}').status_code == 404
    cancelled = client.post(base + f'/jobs/{job_id}/cancel')
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()['status'] == 'cancelled'


def test_async_queue_idempotency_and_limit_validation(tmp_path):
    service, _, _ = setup(tmp_path)
    source = '''class Predictor:
    def load(self, context): pass
    def predict(self, batch, context): return {"predictions": [float(x) for x in batch.features["x"]]}
    def health(self): return {"ready": True}
    def close(self): pass
'''
    hub = ModelHub(service)
    imported = hub.import_package('a', package_bytes(source, name='idempotent-async-model'))
    jobs = ModelInferenceJobs(service)
    try:
        request = {'input': {'features': {'x': [1]}}}
        first = jobs.submit('a', imported['model_id'], '1.0.0', request)
        second = jobs.submit('a', imported['model_id'], '1.0.0', request)
        assert first['job_id'] == second['job_id']
        with pytest.raises(FoundationError, match='input contract'):
            jobs.submit('a', imported['model_id'], '1.0.0', {'input': {'features': {'bad': [1]}}})
    finally:
        jobs.close()


def test_manifest_warmup_runs_once_per_long_lived_instance(tmp_path, monkeypatch):
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME', 'local-dev')
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE', '1')
    service, _, _ = setup(tmp_path)
    source = '''class Predictor:
    def load(self, context): self.calls = 0
    def predict(self, batch, context):
        self.calls += 1
        return {"predictions": [float(v) + self.calls for v in batch.features["x"]]}
    def health(self): return {"ready": True}
    def close(self): pass
'''
    hub = ModelHub(service)
    imported = hub.import_package('a', package_bytes(source, warmup_input={'features': {'x': [0]}}))
    hub.build('a', imported['model_id'], '1.0.0')
    jobs = ModelInferenceJobs(service)
    try:
        first = jobs.submit('a', imported['model_id'], '1.0.0', {'input': {'features': {'x': [10]}}})
        jobs.work_once()
        assert jobs.get('a', first['job_id'])['result']['output']['predictions'] == [12.0]
        second = jobs.submit('a', imported['model_id'], '1.0.0', {'input': {'features': {'x': [20]}}})
        jobs.work_once()
        assert jobs.get('a', second['job_id'])['result']['output']['predictions'] == [23.0]
        instance = jobs.runtime_instances('a')['items'][0]
        assert instance['warmup_count'] == 1
        assert instance['request_count'] == 2
    finally:
        jobs.close()


def test_external_model_worker_runtime_role_initializes_without_api(tmp_path):
    from timepilot.api import create_app
    from timepilot.worker_runtime import build_worker_runtime

    # Create the supported project catalog using the normal API bootstrap, then
    # construct the external role without importing/starting FastAPI services.
    create_app(home=tmp_path, embedded_worker=False)
    runtime = build_worker_runtime('model', home=tmp_path)
    try:
        assert runtime.role == 'model'
        assert callable(runtime.action)
        assert 'model_inference_jobs' in runtime.services
        assert runtime.action() is False
    finally:
        runtime.close()
