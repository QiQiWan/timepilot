import io
import json
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import FoundationError
from timepilot.data_foundation.model_hub import ModelHub
from test_sequence_forecast import setup


def package_bytes(weight=b'fake-weight-bytes'):
    manifest = {
        'api_version': 'timepilot.ai/v1', 'kind': 'ModelPackage',
        'metadata': {'name': 'demo-mlp', 'version': '1.0.0', 'description': 'test'},
        'spec': {
            'task': {'family': 'regression'},
            'implementation': {'type': 'python_adapter', 'entrypoint': 'src/model.py:Predictor'},
            'runtime': {'python': '3.12', 'framework': 'pytorch'},
            'contracts': {'input': 'contracts/input.schema.json', 'output': 'contracts/output.schema.json'}
        }
    }
    files = {
        'manifest.yaml': __import__('yaml').safe_dump(manifest).encode(),
        'src/model.py': b'class Predictor:\n    def load(self, context): pass\n    def predict(self, batch, context): return {}\n    def health(self): return {\"ready\": True}\n    def close(self): pass\n',
        'contracts/input.schema.json': json.dumps({'type': 'object', 'properties': {'x': {'type': 'number'}}}).encode(),
        'contracts/output.schema.json': json.dumps({'type': 'object', 'properties': {'y': {'type': 'number'}}}).encode(),
        'artifacts/weights.safetensors': weight
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return out.getvalue()


def test_model_package_import_immutable_and_integrity(tmp_path):
    service, _, _ = setup(tmp_path)
    hub = ModelHub(service)
    imported = hub.import_package('a', package_bytes())
    assert imported['artifact_integrity'] == 'sha256_verified'
    assert imported['execution_status'] == 'not_executed_requires_isolated_runtime'
    assert hub.list_models('a')['total'] == 1
    assert len(hub.list_versions('a', imported['model_id'])['versions']) == 1
    assert hub.import_package('a', package_bytes())['package_sha256'] == imported['package_sha256']
    with pytest.raises(FoundationError, match='immutable'):
        hub.import_package('a', package_bytes(b'changed-weight-bytes'))
    from pathlib import Path
    artifact = Path(hub.get_version('a', imported['model_id'], '1.0.0')['manifest'] and
                    hub.root / 'a' / imported['model_id'] / '1.0.0' / 'artifacts/weights.safetensors')
    artifact.write_bytes(b'tampered')
    with pytest.raises(FoundationError, match='checksum'):
        hub.get_version('a', imported['model_id'], '1.0.0')


def test_model_package_rejects_path_traversal_and_missing_contract(tmp_path):
    service, _, _ = setup(tmp_path)
    hub = ModelHub(service)
    data = package_bytes()
    bad = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(bad, 'w') as dst:
        for item in src.infolist():
            dst.writestr('../escape.txt' if item.filename == 'src/model.py' else item.filename, src.read(item))
    with pytest.raises(FoundationError, match='Unsafe'):
        hub.import_package('a', bad.getvalue())


def test_model_hub_api_upload_and_project_scope(tmp_path):
    service, _, _ = setup(tmp_path)
    app = FastAPI()
    app.include_router(create_data_foundation_router(service))
    client = TestClient(app)
    base = '/api/v1/projects/a/data-foundation/model-hub'
    response = client.post(base + '/packages', files={'package': ('model.zip', package_bytes(), 'application/zip')})
    assert response.status_code == 201, response.text
    model_id = response.json()['model_id']
    assert client.get(base + '/models').json()['total'] == 1
    assert client.get(base + f'/models/{model_id}/versions').status_code == 200
    assert client.get(base.replace('/a/', '/b/') + '/models').json()['total'] == 0
    bad = client.post(base + '/packages', files={'package': ('model.txt', b'abc', 'text/plain')})
    assert bad.status_code == 415


def test_model_package_checks_python_adapter_contract(tmp_path):
    service, _, _ = setup(tmp_path)
    hub = ModelHub(service)
    data = package_bytes()
    bad = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(bad, 'w', zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            content = src.read(item)
            if item.filename == 'src/model.py':
                content = b'class Predictor:\n    def predict(self, batch, context):\n        return {}\n'
            dst.writestr(item.filename, content)
    with pytest.raises(FoundationError, match='missing required methods'):
        hub.import_package('a', bad.getvalue())
