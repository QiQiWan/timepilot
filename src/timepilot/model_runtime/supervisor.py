"""Long-lived model process manager used by the dedicated Model Worker.

The manager is process-local by design. A single-host WorkerRegistry lease
ensures one model worker owns this cache. Instances are reconstructed lazily
after worker restart from immutable model package/build records.
"""
from __future__ import annotations

import os
import math
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from timepilot.data_foundation.contracts import FoundationError


@dataclass
class ManagedInstance:
    instance_id: str
    key: tuple[str, str, str, str, str, str]
    session: Any
    created_at: float
    last_used_at: float
    request_count: int = 0
    error_count: int = 0
    warmup_count: int = 0
    warmed: bool = False
    last_health_at: float = 0.0
    cpu_request: float = 1.0
    active_requests: int = 0


class ModelRuntimeSupervisor:
    """Keeps model adapters loaded across multiple prediction jobs."""

    def __init__(self, on_event: Callable[[dict], None] | None = None,
                 *, max_instances: int | None = None, idle_seconds: int | None = None,
                 max_cpu_cores: float | None = None):
        self.on_event = on_event or (lambda _event: None)
        self.max_instances = max_instances or int(os.getenv('TIMEPILOT_MODEL_MAX_INSTANCES', '8'))
        self.idle_seconds = idle_seconds or int(os.getenv('TIMEPILOT_MODEL_IDLE_SECONDS', '1800'))
        self.max_cpu_cores = float(max_cpu_cores if max_cpu_cores is not None else
                                   os.getenv('TIMEPILOT_MODEL_MAX_CPU_CORES', str(os.cpu_count() or 4)))
        self.health_interval = max(10, int(os.getenv('TIMEPILOT_MODEL_HEALTH_INTERVAL', '60')))
        if not 1 <= self.max_instances <= 128:
            raise ValueError('TIMEPILOT_MODEL_MAX_INSTANCES must be in [1,128]')
        if not 60 <= self.idle_seconds <= 86400:
            raise ValueError('TIMEPILOT_MODEL_IDLE_SECONDS must be in [60,86400]')
        if not math.isfinite(self.max_cpu_cores) or self.max_cpu_cores <= 0:
            raise ValueError('TIMEPILOT_MODEL_MAX_CPU_CORES must be a positive finite number')
        self._instances: dict[tuple, ManagedInstance] = {}
        self._lock = threading.RLock()
        self._closed = False

    def _emit(self, instance: ManagedInstance, status: str, *, error: str | None = None,
              latency_ms: float | None = None):
        snapshot = instance.session.snapshot()
        self.on_event({
            'instance_id': instance.instance_id,
            'project_id': instance.key[0], 'model_id': instance.key[1],
            'version': instance.key[2], 'provider': instance.key[3],
            'device': instance.key[4], 'image_digest': instance.key[5],
            'status': status, 'pid': snapshot.get('pid'),
            'container_name': getattr(instance.session, 'container_name', None),
            'request_count': instance.request_count, 'error_count': instance.error_count,
            'warmup_count': instance.warmup_count,
            'last_latency_ms': latency_ms if latency_ms is not None else snapshot.get('last_latency_ms'),
            'started_at': instance.created_at, 'last_used_at': instance.last_used_at,
            'last_error': error, 'cpu_request': instance.cpu_request,
            'active_requests': instance.active_requests,
        })

    def get_or_start(self, *, project_id: str, model_id: str, version: str,
                     provider, package_dir: Path, device: str, resources: dict,
                     image_digest: str | None = None, startup_timeout: int = 180):
        key = (project_id, model_id, version, provider.name, device, image_digest or '')
        try:
            cpu_request = float((resources or {}).get('cpu', 1))
        except (TypeError, ValueError) as exc:
            raise FoundationError('Model CPU request must be numeric') from exc
        if not math.isfinite(cpu_request) or cpu_request <= 0:
            raise FoundationError('Model CPU request must be a positive finite number')
        if cpu_request > self.max_cpu_cores:
            raise FoundationError(f'Model requests {cpu_request:g} CPU cores, exceeding the Model Hub budget of {self.max_cpu_cores:g}')
        with self._lock:
            if self._closed:
                raise FoundationError('Model runtime supervisor is shutting down')
            existing = self._instances.get(key)
            if existing and existing.session.snapshot().get('status') == 'ready':
                existing.last_used_at = time.time()
                self._emit(existing, 'ready')
                return existing
            if existing:
                self._stop_locked(key, 'failed', 'runtime process is no longer alive')
            self._evict_locked(required_cpu=cpu_request, required_instances=1)
            instance_id = uuid4().hex
            placeholder = ManagedInstance(instance_id, key, _StartingSession(), time.time(), time.time(),
                                           cpu_request=cpu_request)
            self._emit(placeholder, 'starting')
            try:
                session = provider.start_session(
                    package_dir, device=device, resources=resources,
                    image_ref=image_digest, startup_timeout=startup_timeout)
            except Exception as exc:
                placeholder.session.close()
                self._emit(placeholder, 'failed', error=str(exc)[:2000])
                raise
            instance = ManagedInstance(instance_id, key, session, time.time(), time.time(),
                                       cpu_request=cpu_request)
            self._instances[key] = instance
            self._emit(instance, 'ready')
            return instance

    def _evict_locked(self, *, required_cpu: float = 0.0, required_instances: int = 0):
        now = time.time()
        expired = [key for key, item in self._instances.items()
                   if item.active_requests == 0 and now - item.last_used_at >= self.idle_seconds]
        for key in expired:
            self._stop_locked(key, 'stopped', 'idle timeout')
        while (len(self._instances) + required_instances > self.max_instances or
               sum(item.cpu_request for item in self._instances.values()) + required_cpu > self.max_cpu_cores + 1e-9):
            candidates = [key for key, item in self._instances.items() if item.active_requests == 0]
            if not candidates:
                raise FoundationError('CPU model runtime capacity is currently occupied by active instances; retry after a running prediction completes')
            oldest = min(candidates, key=lambda item: self._instances[item].last_used_at)
            self._stop_locked(oldest, 'stopped', 'CPU or instance capacity reclaimed for another model')

    def _stop_locked(self, key, status: str, error: str | None = None):
        item = self._instances.pop(key, None)
        if not item:
            return
        try:
            item.session.close()
        finally:
            self._emit(item, status, error=error)

    def predict(self, instance: ManagedInstance, request: dict, timeout: int) -> dict:
        with self._lock:
            current = self._instances.get(instance.key)
            if current is not instance:
                raise FoundationError('Model runtime instance was evicted')
            instance.active_requests += 1
            instance.last_used_at = time.time()
            self._emit(instance, 'ready')
        try:
            result = instance.session.predict(request, timeout)
        except Exception as exc:
            with self._lock:
                instance.active_requests = max(0, instance.active_requests - 1)
                instance.error_count += 1
                self._emit(instance, 'degraded', error=str(exc)[:2000])
                if instance.session.snapshot().get('status') != 'ready':
                    self._stop_locked(instance.key, 'failed', str(exc)[:2000])
            raise
        with self._lock:
            instance.active_requests = max(0, instance.active_requests - 1)
            instance.request_count += 1
            instance.last_used_at = time.time()
            self._emit(instance, 'ready', latency_ms=result.get('inference_latency_ms'))
        return result

    def warmup(self, instance: ManagedInstance, request: dict, timeout: int, validate_output=None) -> dict:
        """Run one explicitly supplied warmup input once per loaded instance."""
        with self._lock:
            current = self._instances.get(instance.key)
            if current is not instance:
                raise FoundationError('Model runtime instance was evicted')
            if instance.warmed:
                return {'warmed': True, 'executed': False}
            instance.active_requests += 1
            self._emit(instance, 'ready')
        try:
            result = instance.session.predict(request, timeout)
            if result.get('status') != 'success' or not isinstance(result.get('output'), dict):
                raise FoundationError('Model warmup returned an invalid output')
            if validate_output is not None:
                validate_output(result['output'])
        except Exception as exc:
            with self._lock:
                instance.active_requests = max(0, instance.active_requests - 1)
                self._emit(instance, 'degraded', error=str(exc)[:2000])
                self._stop_locked(instance.key, 'failed', str(exc)[:2000])
            raise
        with self._lock:
            instance.active_requests = max(0, instance.active_requests - 1)
            instance.warmed = True
            instance.warmup_count += 1
            instance.last_used_at = time.time()
            self._emit(instance, 'ready')
        return {'warmed': True, 'executed': True, 'latency_ms': result.get('inference_latency_ms'),
                'output': result.get('output')}

    def health(self, instance: ManagedInstance) -> dict:
        try:
            result = instance.session.health()
            status = 'ready' if result.get('ready', True) else 'degraded'
            self._emit(instance, status)
            return {'instance_id': instance.instance_id, 'status': status, 'health': result}
        except Exception as exc:
            self._emit(instance, 'degraded', error=str(exc)[:2000])
            return {'instance_id': instance.instance_id, 'status': 'degraded', 'error': str(exc)[:1000]}

    def sweep(self):
        with self._lock:
            self._evict_locked()
            now = time.time()
            for key, instance in list(self._instances.items()):
                if now - instance.last_health_at < self.health_interval:
                    continue
                instance.last_health_at = now
                try:
                    health = instance.session.health(timeout=10)
                    if health.get('ready', True) is False:
                        self._emit(instance, 'degraded', error='Model health check reported not ready')
                        self._stop_locked(key, 'failed', 'Model health check reported not ready')
                    else:
                        self._emit(instance, 'ready')
                except Exception as exc:
                    self._emit(instance, 'degraded', error=str(exc)[:2000])
                    self._stop_locked(key, 'failed', str(exc)[:2000])
            return len(self._instances)

    def snapshot(self) -> list[dict]:
        with self._lock:
            result = []
            for item in self._instances.values():
                result.append({'instance_id': item.instance_id, 'project_id': item.key[0],
                    'model_id': item.key[1], 'version': item.key[2], 'provider': item.key[3],
                    'device': item.key[4], **item.session.snapshot(),
                    'request_count': item.request_count, 'error_count': item.error_count,
                    'warmup_count': item.warmup_count, 'warmed': item.warmed,
                    'cpu_request': item.cpu_request, 'active_requests': item.active_requests})
            return result

    def close(self):
        with self._lock:
            self._closed = True
            for key in list(self._instances):
                self._stop_locked(key, 'stopped', 'worker shutdown')


class _StartingSession:
    def snapshot(self):
        return {'status': 'starting', 'pid': None, 'request_count': 0, 'error_count': 0}

    def close(self):
        return None
