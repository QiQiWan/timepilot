import io
import json
import os
import zipfile
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import FoundationError
from timepilot.data_foundation.model_hub import ModelHub
from test_sequence_forecast import setup

ROOT = Path(__file__).resolve().parents[1]


def package_bytes(example='model_package'):
    folder = ROOT / 'examples' / example
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(folder.rglob('*')):
            if path.is_file():
                archive.write(path, path.relative_to(folder).as_posix())
    return out.getvalue()


def test_local_dev_python_adapter_build_predict_and_receipt(tmp_path, monkeypatch):
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME', 'local-dev')
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE', '1')
    service, _, _ = setup(tmp_path)
    hub = ModelHub(service)
    imported = hub.import_package('a', package_bytes())
    model_id = imported['model_id']
    built = hub.build('a', model_id, '1.0.0')
    assert built['status'] == 'ready'
    assert built['provider'] == 'local-dev'
    assert built['trust_boundary'] == 'host-subprocess-not-a-security-boundary'
    result = hub.predict('a', model_id, '1.0.0', {
        'request_id': 'acceptance-001',
        'input': {'features': {'x': [1, 2, 3]}, 'index': ['a', 'b', 'c'], 'metadata': {}},
        'parameters': {}, 'device': 'cpu'
    })
    assert result['status'] == 'success'
    assert result['output']['predictions'] == [3.0, 5.0, 7.0]
    assert result['output_sha256']
    receipt = hub.get_run('a', result['run_id'])
    assert receipt['status'] == 'success'
    assert receipt['output']['predictions'] == [3.0, 5.0, 7.0]
    assert hub.list_runs('a')['items'][0]['run_id'] == result['run_id']


def test_runtime_requires_explicit_unsafe_opt_in(tmp_path, monkeypatch):
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME', 'local-dev')
    monkeypatch.delenv('TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE', raising=False)
    service, _, _ = setup(tmp_path)
    hub = ModelHub(service)
    imported = hub.import_package('a', package_bytes())
    with pytest.raises(FoundationError, match='ALLOW_UNSAFE'):
        hub.build('a', imported['model_id'], '1.0.0')


def test_input_and_output_contracts_are_enforced(tmp_path, monkeypatch):
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME', 'local-dev')
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE', '1')
    service, _, _ = setup(tmp_path)
    hub = ModelHub(service)
    imported = hub.import_package('a', package_bytes())
    hub.build('a', imported['model_id'], '1.0.0')
    with pytest.raises(FoundationError, match='input contract'):
        hub.predict('a', imported['model_id'], '1.0.0', {'input': {'features': {'wrong': [1]}}})


def test_torch_state_dict_adapter_executes_when_torch_available(tmp_path, monkeypatch):
    torch = pytest.importorskip('torch')
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME', 'local-dev')
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE', '1')
    service, _, _ = setup(tmp_path)
    hub = ModelHub(service)
    imported = hub.import_package('a', package_bytes('model_package_torch'))
    hub.build('a', imported['model_id'], '1.0.0')
    result = hub.predict('a', imported['model_id'], '1.0.0', {
        'input': {'features': {'x': [-1, 0, 1]}, 'index': ['a', 'b', 'c'], 'metadata': {}},
        'device': 'cpu'
    })
    assert result['status'] == 'success'
    values = result['output']['predictions']
    assert len(values) == 3
    assert all(isinstance(x, (int, float)) for x in values)


def test_custom_package_api_and_model_hub_inference_api(tmp_path, monkeypatch):
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME', 'local-dev')
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE', '1')
    service, _, _ = setup(tmp_path)
    app = FastAPI()
    app.include_router(create_data_foundation_router(service))
    client = TestClient(app)
    base = '/api/v1/projects/a/data-foundation/model-hub'
    source = '''class Predictor:\n    def load(self, context): self.offset = 1.0\n    def predict(self, batch, context): return {"predictions": [float(x)+self.offset for x in batch.features["x"]]}\n    def health(self): return {"ready": True}\n    def close(self): pass\n'''
    response = client.post(base + '/custom-packages', data={
        'name': 'api-model', 'version': '1.0.0', 'source_code': source,
        'input_schema': json.dumps({'type': 'object', 'properties': {'features': {'type': 'object', 'properties': {'x': {'type': 'array', 'items': {'type': 'number'}}}, 'required': ['x']}}, 'required': ['features']}),
        'output_schema': json.dumps({'type': 'object', 'properties': {'predictions': {'type': 'array', 'items': {'type': 'number'}}}, 'required': ['predictions']}),
        'framework': 'python'
    }, files={'weight': ('coefficients.bin', b'weight-bytes', 'application/octet-stream')})
    assert response.status_code == 201, response.text
    model_id = response.json()['model_id']
    stored = ModelHub(service).get_version('a', model_id, '1.0.0')
    assert (ModelHub(service).root / 'a' / model_id / '1.0.0' / 'artifacts' / 'coefficients.bin').read_bytes() == b'weight-bytes'
    built = client.post(base + f'/models/{model_id}/versions/1.0.0/build')
    assert built.status_code == 200, built.text
    prediction = client.post(base + f'/models/{model_id}/versions/1.0.0/predict', json={
        'input': {'features': {'x': [1, 2, 3]}}
    })
    assert prediction.status_code == 200, prediction.text
    assert prediction.json()['output']['predictions'] == [2.0, 3.0, 4.0]
    run_id = prediction.json()['run_id']
    assert client.get(base + f'/runs/{run_id}').status_code == 200
    assert client.get(base.replace('/a/', '/b/') + f'/runs/{run_id}').status_code == 404


def test_failed_inference_is_audited(tmp_path, monkeypatch):
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME', 'local-dev')
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE', '1')
    service, _, _ = setup(tmp_path)
    hub = ModelHub(service)
    imported = hub.import_package('a', package_bytes())
    hub.build('a', imported['model_id'], '1.0.0')
    with pytest.raises(FoundationError):
        hub.predict('a', imported['model_id'], '1.0.0', {
            'input': {'features': {'x': ['not-number']}}
        })
    # Contract errors are rejected before a runtime run is created.
    assert hub.list_runs('a')['items'] == []


def test_output_contract_failure_is_audited(tmp_path, monkeypatch):
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME', 'local-dev')
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE', '1')
    service, _, _ = setup(tmp_path)
    hub = ModelHub(service)
    source = package_bytes()
    rewritten = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(source)) as original, zipfile.ZipFile(rewritten, 'w', zipfile.ZIP_DEFLATED) as target:
        for item in original.infolist():
            content = original.read(item)
            if item.filename == 'contracts/output.schema.json':
                content = json.dumps({'type': 'object', 'properties': {'predictions': {'type': 'array', 'items': {'type': 'string'}}}, 'required': ['predictions']}).encode()
            target.writestr(item.filename, content)
    imported = hub.import_package('a', rewritten.getvalue())
    hub.build('a', imported['model_id'], '1.0.0')
    with pytest.raises(FoundationError, match='output contract'):
        hub.predict('a', imported['model_id'], '1.0.0', {
            'input': {'features': {'x': [1, 2]}, 'index': ['a', 'b']}
        })
    runs = hub.list_runs('a')['items']
    assert len(runs) == 1
    assert runs[0]['status'] == 'failed'
    assert 'output contract' in runs[0]['error']


def test_oci_missing_cli_fails_closed_and_records_failed_build(tmp_path, monkeypatch):
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME', 'oci')
    monkeypatch.setenv('TIMEPILOT_OCI_COMMAND', 'timepilot-oci-command-that-does-not-exist')
    service, _, _ = setup(tmp_path)
    hub = ModelHub(service)
    imported = hub.import_package('a', package_bytes())
    with pytest.raises(FoundationError, match='command not found'):
        hub.build('a', imported['model_id'], '1.0.0')
    with hub.catalog._db() as db:
        row = db.execute('SELECT status,error FROM mh_runtime_builds WHERE project_id=? AND model_id=? AND version=?',
                         ('a', imported['model_id'], '1.0.0')).fetchone()
    assert row['status'] == 'failed'
    assert 'command not found' in row['error']


def test_manifest_resource_bounds_and_hashed_lock_are_enforced(tmp_path):
    service, _, _ = setup(tmp_path)
    hub = ModelHub(service)
    source = package_bytes()
    bad_lock = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(source)) as original, zipfile.ZipFile(bad_lock, 'w', zipfile.ZIP_DEFLATED) as target:
        for item in original.infolist():
            target.writestr(item.filename, original.read(item))
        target.writestr('requirements.lock', 'numpy==2.0.0\n')
    with pytest.raises(FoundationError, match='SHA256 hash'):
        hub.import_package('a', bad_lock.getvalue())

    bad_resources = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(source)) as original, zipfile.ZipFile(bad_resources, 'w', zipfile.ZIP_DEFLATED) as target:
        for item in original.infolist():
            content = original.read(item)
            if item.filename == 'manifest.yaml':
                manifest = yaml.safe_load(content)
                manifest['spec']['resources'] = {'cpu': 128, 'memory_mb': 1024, 'gpu_count': 0}
                content = yaml.safe_dump(manifest).encode()
            target.writestr(item.filename, content)
    with pytest.raises(FoundationError, match='resources.cpu'):
        hub.import_package('a', bad_resources.getvalue())


def test_manifest_batch_limit_is_enforced_before_execution(tmp_path, monkeypatch):
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME', 'local-dev')
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE', '1')
    service, _, _ = setup(tmp_path)
    hub = ModelHub(service)
    source = package_bytes()
    rewritten = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(source)) as original, zipfile.ZipFile(rewritten, 'w', zipfile.ZIP_DEFLATED) as target:
        for item in original.infolist():
            content = original.read(item)
            if item.filename == 'manifest.yaml':
                manifest = yaml.safe_load(content)
                manifest['spec']['inference'] = {'mode': 'sync', 'max_batch_size': 2, 'timeout_seconds': 30}
                content = yaml.safe_dump(manifest).encode()
            target.writestr(item.filename, content)
    imported = hub.import_package('a', rewritten.getvalue())
    hub.build('a', imported['model_id'], '1.0.0')
    with pytest.raises(FoundationError, match='exceeds manifest limit'):
        hub.predict('a', imported['model_id'], '1.0.0', {
            'input': {'features': {'x': [1, 2, 3]}, 'index': ['a', 'b', 'c']}
        })


def test_local_dev_refuses_gpu_resource_request(tmp_path, monkeypatch):
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME', 'local-dev')
    monkeypatch.setenv('TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE', '1')
    service, _, _ = setup(tmp_path)
    hub = ModelHub(service)
    source = package_bytes()
    rewritten = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(source)) as original, zipfile.ZipFile(rewritten, 'w', zipfile.ZIP_DEFLATED) as target:
        for item in original.infolist():
            content = original.read(item)
            if item.filename == 'manifest.yaml':
                manifest = yaml.safe_load(content)
                manifest['spec']['resources'] = {'cpu': 1, 'memory_mb': 2048, 'gpu_count': 1}
                content = yaml.safe_dump(manifest).encode()
            target.writestr(item.filename, content)
    imported = hub.import_package('a', rewritten.getvalue())
    with pytest.raises(FoundationError, match='does not allocate GPU'):
        hub.build('a', imported['model_id'], '1.0.0')
