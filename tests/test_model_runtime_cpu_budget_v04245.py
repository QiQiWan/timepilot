import threading
import time
from pathlib import Path

import pytest

from timepilot.data_foundation.contracts import FoundationError
from timepilot.data_foundation.model_hub import ModelHub
from timepilot.model_runtime.supervisor import ModelRuntimeSupervisor
from test_sequence_forecast import setup


class FakeSession:
    def __init__(self, *, block=False):
        self.status = 'ready'
        self.block = block
        self.started = threading.Event()
        self.release = threading.Event()
        self.closed = False

    def snapshot(self):
        return {'status': self.status, 'pid': 1234, 'last_latency_ms': 1.0}

    def predict(self, request, timeout):
        self.started.set()
        if self.block:
            self.release.wait(timeout=timeout)
        if self.closed:
            raise RuntimeError('session closed')
        return {'status': 'success', 'output': {'predictions': [1.0]}, 'inference_latency_ms': 1.0}

    def health(self, timeout=10):
        return {'ready': self.status == 'ready'}

    def close(self):
        self.closed = True
        self.status = 'stopped'


class FakeProvider:
    name = 'fake-cpu'

    def __init__(self, block=False):
        self.sessions = []
        self.block = block

    def start_session(self, package_dir, *, device, resources, image_ref=None, startup_timeout=180):
        session = FakeSession(block=self.block)
        self.sessions.append(session)
        return session


def start(supervisor, provider, model, cpu):
    return supervisor.get_or_start(project_id='p', model_id=model, version='1.0.0',
        provider=provider, package_dir=Path('/tmp/model'), device='cpu', resources={'cpu': cpu})


def test_cpu_budget_evicts_idle_model_instance_by_lru():
    supervisor = ModelRuntimeSupervisor(max_instances=4, idle_seconds=60, max_cpu_cores=2)
    provider = FakeProvider()
    first = start(supervisor, provider, 'model-a', 1.5)
    second = start(supervisor, provider, 'model-b', 1.0)
    assert first.session.closed is True
    assert [x['model_id'] for x in supervisor.snapshot()] == ['model-b']
    assert supervisor.snapshot()[0]['cpu_request'] == 1.0
    supervisor.close()


def test_cpu_budget_does_not_evict_active_instance():
    supervisor = ModelRuntimeSupervisor(max_instances=4, idle_seconds=60, max_cpu_cores=1)
    provider = FakeProvider(block=True)
    instance = start(supervisor, provider, 'model-a', 1)
    errors = []
    thread = threading.Thread(target=lambda: _predict(supervisor, instance, errors), daemon=True)
    thread.start()
    assert instance.session.started.wait(5)
    with pytest.raises(FoundationError, match='active instances'):
        start(supervisor, provider, 'model-b', 1)
    instance.session.release.set()
    thread.join(5)
    assert not thread.is_alive()
    assert not errors
    second = start(supervisor, provider, 'model-b', 1)
    assert instance.session.closed is True
    assert second.session.closed is False
    supervisor.close()


def _predict(supervisor, instance, errors):
    try:
        supervisor.predict(instance, {'input': {}}, 10)
    except Exception as exc:  # pragma: no cover - asserted empty in caller
        errors.append(exc)


def test_cpu_request_above_budget_is_rejected():
    supervisor = ModelRuntimeSupervisor(max_instances=2, idle_seconds=60, max_cpu_cores=1.5)
    with pytest.raises(FoundationError, match='exceeding the Model Hub budget'):
        start(supervisor, FakeProvider(), 'too-large', 2)
    supervisor.close()


def test_runtime_instance_cpu_usage_is_persisted(tmp_path):
    service, _, _ = setup(tmp_path)
    hub = ModelHub(service)
    hub.record_runtime_instance({
        'instance_id': 'cpu-instance-1', 'project_id': 'a', 'model_id': 'cpu-model',
        'version': '1.0.0', 'provider': 'local-dev', 'device': 'cpu', 'status': 'ready',
        'cpu_request': 2.0, 'active_requests': 1, 'request_count': 3,
    })
    result = hub.list_runtime_instances('a')
    assert result['cpu_budget_cores'] >= 1
    assert result['project_cpu_reserved_cores'] == 2.0
    assert result['global_cpu_reserved_cores'] == 2.0
    assert result['global_active_requests'] == 1
    assert result['items'][0]['cpu_request'] == 2.0
    assert result['items'][0]['active_requests'] == 1
