"""Durable asynchronous inference queue and long-lived runtime integration.

A single dedicated ``model`` worker owns the in-memory RuntimeSupervisor cache.
Prediction requests and outputs remain project/owner scoped in SQLite. The
worker lazily starts a runtime for an immutable model version and reuses it for
subsequent jobs until idle eviction or worker shutdown.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import jsonschema

from .contracts import FoundationError
from .model_hub import MAX_INFERENCE_INPUT_BYTES, MAX_INFERENCE_OUTPUT_BYTES, ModelHub, model_input_batch_size
from .service import json_text, utcnow
from .standardization_jobs import StandardizationJobs
from timepilot.project_migrations import catalog_startup_lock
from timepilot.model_runtime.supervisor import ModelRuntimeSupervisor

LOG = logging.getLogger(__name__)
MAX_ACTIVE_JOBS_PER_PROJECT = 50
MAX_ATTEMPTS = 3


class ModelInferenceJobs:
    def __init__(self, service, *, runtime_supervisor: ModelRuntimeSupervisor | None = None):
        self.service = service
        self.catalog = service.catalog
        self.hub = ModelHub(service)
        self.auth = StandardizationJobs(service)
        self.lock = Path(service.root) / 'model-inference-worker.lock'
        self.runtime_supervisor = runtime_supervisor or ModelRuntimeSupervisor(
            on_event=self.hub.record_runtime_instance)
        self._reconciled = False
        with self.catalog._lock, self.catalog._db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS mh_prediction_jobs (
              job_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, owner_id TEXT NOT NULL,
              model_id TEXT NOT NULL, version TEXT NOT NULL, status TEXT NOT NULL, phase TEXT NOT NULL,
              request_sha256 TEXT NOT NULL, request_json TEXT NOT NULL, result_run_id TEXT,
              result_json TEXT, error TEXT, attempts INTEGER NOT NULL DEFAULT 0,
              cancel_requested INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)''')
            db.execute('''CREATE INDEX IF NOT EXISTS idx_mh_prediction_jobs_queue
              ON mh_prediction_jobs(status, created_at)''')
            db.execute('''CREATE INDEX IF NOT EXISTS idx_mh_prediction_jobs_owner
              ON mh_prediction_jobs(project_id, owner_id, created_at)''')

    def _actor(self, pid: str, *, write: bool = True) -> str:
        return self.auth._actor(pid, write=write)

    def _row(self, pid: str, job_id: str, actor: str) -> dict:
        with self.catalog._db() as db:
            row = db.execute('''SELECT * FROM mh_prediction_jobs
                WHERE project_id=? AND job_id=? AND owner_id=?''', (pid, job_id, actor)).fetchone()
        if row is None:
            raise KeyError('Model inference job not found')
        return dict(row)

    @staticmethod
    def _public(row: dict) -> dict:
        result = {key: row[key] for key in (
            'job_id', 'project_id', 'model_id', 'version', 'status', 'phase',
            'result_run_id', 'error', 'attempts', 'cancel_requested', 'created_at', 'updated_at')}
        if row.get('result_json'):
            result['result'] = json.loads(row['result_json'])
        return result

    def _validate_request(self, pid: str, model_id: str, version: str, request: dict) -> tuple[dict, dict]:
        if not isinstance(request, dict):
            raise FoundationError('Inference request must be an object')
        try:
            raw = json.dumps(request, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
        except (TypeError, ValueError) as exc:
            raise FoundationError('Inference request must contain finite JSON values') from exc
        if len(raw) > MAX_INFERENCE_INPUT_BYTES:
            raise FoundationError('Inference input exceeds 8 MiB')
        if not isinstance(request.get('input'), dict):
            raise FoundationError('Inference request requires an input object')
        info = self.hub.get_version(pid, model_id, version)
        manifest = info['manifest']
        package_dir = self.hub.root / pid / model_id / version
        contracts = manifest['spec']['contracts']
        input_schema = json.loads((package_dir / contracts['input']).read_text(encoding='utf-8'))
        try:
            jsonschema.validate(request['input'], input_schema)
        except jsonschema.ValidationError as exc:
            raise FoundationError(f'Inference input contract failed: {exc.message}') from exc
        batch_size = model_input_batch_size(request['input'])
        max_batch = int(manifest['spec'].get('inference', {}).get('max_batch_size', 256))
        if batch_size > max_batch:
            raise FoundationError(f'Inference batch size {batch_size} exceeds manifest limit {max_batch}')
        device = request.get('device', 'cpu')
        if device != 'cpu':
            raise FoundationError('This Model Hub release is CPU-first; only device=cpu is enabled')
        parameters = request.get('parameters', {})
        if not isinstance(parameters, dict):
            raise FoundationError('Inference parameters must be an object')
        request_id = request.get('request_id')
        if request_id is not None and (not isinstance(request_id, str) or len(request_id) > 200):
            raise FoundationError('request_id must be a string of at most 200 characters')
        return info, {'request_sha256': hashlib.sha256(raw).hexdigest(), 'request_json': json_text(request)}

    def submit(self, pid: str, model_id: str, version: str, request: dict) -> dict:
        actor = self._actor(pid)
        _info, signed = self._validate_request(pid, model_id, version, request)
        now = utcnow()
        job_id = uuid4().hex
        with self.catalog._lock, self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('''SELECT * FROM mh_prediction_jobs
                WHERE project_id=? AND owner_id=? AND model_id=? AND version=? AND request_sha256=?
                AND status IN ('queued','running','succeeded') ORDER BY created_at DESC LIMIT 1''',
                (pid, actor, model_id, version, signed['request_sha256'])).fetchone()
            if existing:
                return self._public(dict(existing))
            active = db.execute('''SELECT COUNT(*) FROM mh_prediction_jobs
                WHERE project_id=? AND status IN ('queued','running')''', (pid,)).fetchone()[0]
            if active >= MAX_ACTIVE_JOBS_PER_PROJECT:
                raise FoundationError(f'Model inference queue is full ({MAX_ACTIVE_JOBS_PER_PROJECT} active jobs)')
            db.execute('''INSERT INTO mh_prediction_jobs(job_id,project_id,owner_id,model_id,version,
                status,phase,request_sha256,request_json,created_at,updated_at)
                VALUES(?,?,?,?,?,'queued','queued',?,?,?,?)''',
                (job_id, pid, actor, model_id, version, signed['request_sha256'], signed['request_json'], now, now))
        return self.get(pid, job_id)

    def get(self, pid: str, job_id: str) -> dict:
        return self._public(self._row(pid, job_id, self._actor(pid, write=False)))

    def list(self, pid: str, limit: int = 50) -> dict:
        actor = self._actor(pid, write=False)
        if not 1 <= limit <= 200:
            raise FoundationError('Invalid model inference job limit')
        with self.catalog._db() as db:
            rows = db.execute('''SELECT * FROM mh_prediction_jobs WHERE project_id=? AND owner_id=?
                ORDER BY CASE WHEN status IN ('queued','running') THEN 0 ELSE 1 END, created_at DESC LIMIT ?''',
                (pid, actor, limit)).fetchall()
        return {'items': [self._public(dict(row)) for row in rows]}

    def cancel(self, pid: str, job_id: str) -> dict:
        actor = self._actor(pid)
        self._row(pid, job_id, actor)
        with self.catalog._lock, self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            updated = db.execute('''UPDATE mh_prediction_jobs SET status='cancelled',phase='cancelled',
                cancel_requested=1,updated_at=? WHERE project_id=? AND job_id=? AND owner_id=? AND status='queued' ''',
                (utcnow(), pid, job_id, actor))
            if updated.rowcount != 1:
                raise FoundationError('Only queued model inference jobs can be cancelled')
        return self.get(pid, job_id)

    def retry(self, pid: str, job_id: str) -> dict:
        actor = self._actor(pid)
        row = self._row(pid, job_id, actor)
        if row['status'] != 'failed' or row['attempts'] >= MAX_ATTEMPTS:
            raise FoundationError('Only failed jobs below the retry limit can be retried')
        with self.catalog._lock, self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            active = db.execute('''SELECT 1 FROM mh_prediction_jobs WHERE project_id=? AND owner_id=?
                AND model_id=? AND version=? AND request_sha256=? AND status IN ('queued','running','succeeded')''',
                (pid, actor, row['model_id'], row['version'], row['request_sha256'])).fetchone()
            if active:
                raise FoundationError('An equivalent prediction job already exists')
            updated = db.execute('''UPDATE mh_prediction_jobs SET status='queued',phase='queued',error=NULL,
                cancel_requested=0,updated_at=? WHERE job_id=? AND status='failed' ''', (utcnow(), job_id))
            if updated.rowcount != 1:
                raise FoundationError('Job state changed; refresh before retrying')
        return self.get(pid, job_id)

    def _reconcile_orphaned_instances(self):
        """Stop stale child/container processes after the exclusive model lease is acquired."""
        if self._reconciled:
            return
        self._reconciled = True
        with self.catalog._db() as db:
            rows = db.execute("""SELECT instance_id,provider,pid,container_name,worker_id
                FROM mh_runtime_instances WHERE status IN ('starting','ready','degraded')""").fetchall()
        for row in rows:
            if str(row['worker_id'] or '') == str(os.getpid()):
                continue
            try:
                if row['provider'] == 'oci' and row['container_name']:
                    command = shutil.which(os.getenv('TIMEPILOT_OCI_COMMAND', 'docker'))
                    if command:
                        subprocess.run([command, 'stop', '-t', '2', str(row['container_name'])],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       timeout=8, check=False)
                elif row['pid']:
                    pid = int(row['pid'])
                    if os.name != 'nt':
                        os.killpg(pid, signal.SIGTERM)
                    else:
                        os.kill(pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, subprocess.TimeoutExpired, OSError):
                pass
            with self.catalog._db() as db:
                db.execute("""UPDATE mh_runtime_instances SET status='stale',
                    last_error='Model worker restarted; previous runtime instance was reconciled',updated_at=?
                    WHERE instance_id=? AND status IN ('starting','ready','degraded')""",
                    (utcnow(), row['instance_id']))

    def work_once(self) -> bool:
        self._reconcile_orphaned_instances()
        try:
            with catalog_startup_lock(self.lock, timeout_seconds=0):
                # Keep only a bounded number of child inference jobs queued per
                # binding run. This also resumes staged chunks after a restart.
                from .model_bindings import ModelDataBindings
                dispatcher = getattr(self, '_binding_dispatcher', None)
                if dispatcher is None:
                    dispatcher = ModelDataBindings(self.service, self)
                    self._binding_dispatcher = dispatcher
                dispatcher.dispatch_pending_runs()
                worked = self._work_locked()
                self.runtime_supervisor.sweep()
                return worked
        except TimeoutError:
            return False

    def _work_locked(self) -> bool:
        with self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            # A running row belongs to a process that disappeared while holding
            # the single-host worker lease. Requeue it with bounded attempts.
            db.execute('''UPDATE mh_prediction_jobs SET status='failed',phase='failed',
                error='Worker interruption exceeded retry limit',updated_at=?
                WHERE status='running' AND attempts>=?''', (utcnow(), MAX_ATTEMPTS))
            row = db.execute('''SELECT * FROM mh_prediction_jobs WHERE status IN ('queued','running')
                AND attempts<? ORDER BY CASE status WHEN 'running' THEN 0 ELSE 1 END,created_at LIMIT 1''',
                (MAX_ATTEMPTS,)).fetchone()
            if row is None:
                return False
            row = dict(row)
            job_id = row['job_id']
            db.execute('''UPDATE mh_prediction_jobs SET status='running',phase='starting',
                attempts=attempts+1,updated_at=? WHERE job_id=?''', (utcnow(), job_id))
        try:
            with self.auth._owner(row['project_id'], row['owner_id']):
                self.hub._authorize(row['project_id'], write=True)
                request = json.loads(row['request_json'])
                with self.catalog._db() as db:
                    prior = db.execute("""SELECT run_id,output_json,output_sha256,latency_ms,provider
                        FROM mh_prediction_runs WHERE project_id=? AND owner_id=? AND model_id=? AND version=?
                        AND request_sha256=? AND status='success' ORDER BY created_at DESC LIMIT 1""",
                        (row['project_id'], row['owner_id'], row['model_id'], row['version'], row['request_sha256'])).fetchone()
                if prior:
                    recovered = {'run_id': prior['run_id'], 'status': 'success', 'model_id': row['model_id'],
                        'model_version': row['version'], 'runtime_provider': prior['provider'],
                        'inference_latency_ms': prior['latency_ms'], 'output': json.loads(prior['output_json']),
                        'output_sha256': prior['output_sha256'], 'recovered_existing_receipt': True}
                    with self.catalog._db() as db:
                        db.execute("""UPDATE mh_prediction_jobs SET status='succeeded',phase='complete',
                            result_run_id=?,result_json=?,error=NULL,updated_at=? WHERE job_id=?""",
                            (prior['run_id'], json_text(recovered), utcnow(), job_id))
                    return True
                info = self.hub.get_version(row['project_id'], row['model_id'], row['version'])
                manifest = info['manifest']
                provider = self.hub._runtime_provider()
                with self.catalog._db() as db:
                    build = db.execute('''SELECT * FROM mh_runtime_builds WHERE project_id=? AND model_id=?
                        AND version=? AND provider=? AND status='ready' ''',
                        (row['project_id'], row['model_id'], row['version'], provider.name)).fetchone()
                if build is None:
                    raise FoundationError('Runtime has not been built for this model version; build it first')
                device = request.get('device', 'cpu')
                resources = manifest['spec'].get('resources', {})
                package_dir = self.hub.root / row['project_id'] / row['model_id'] / row['version']
                startup_timeout = int(os.getenv('TIMEPILOT_MODEL_STARTUP_TIMEOUT', '180'))
                if not 1 <= startup_timeout <= 3600:
                    raise FoundationError('TIMEPILOT_MODEL_STARTUP_TIMEOUT must be between 1 and 3600')
                instance = self.runtime_supervisor.get_or_start(
                    project_id=row['project_id'], model_id=row['model_id'], version=row['version'],
                    provider=provider, package_dir=package_dir, device=device, resources=resources,
                    image_digest=(build['image_digest'] or build['image_ref']),
                    startup_timeout=startup_timeout)
                warmup_input = manifest['spec'].get('inference', {}).get('warmup_input')
                if warmup_input is not None and not instance.warmed:
                    warmup_request = {'request_id': 'warmup-' + instance.instance_id,
                                      'input': warmup_input, 'parameters': {}, 'device': device}
                    output_schema_path = package_dir / manifest['spec']['contracts']['output']
                    output_schema = json.loads(output_schema_path.read_text(encoding='utf-8'))
                    def validate_warmup_output(output):
                        try:
                            jsonschema.validate(output, output_schema)
                        except jsonschema.ValidationError as exc:
                            raise FoundationError('Model warmup output contract failed: ' + exc.message) from exc
                        encoded = json.dumps(output, ensure_ascii=False, allow_nan=False).encode('utf-8')
                        if len(encoded) > MAX_INFERENCE_OUTPUT_BYTES:
                            raise FoundationError('Model warmup output exceeds 32 MiB')
                    self.runtime_supervisor.warmup(
                        instance, warmup_request,
                        int(manifest['spec'].get('inference', {}).get('timeout_seconds', 60)),
                        validate_output=validate_warmup_output)
                with self.catalog._db() as db:
                    db.execute("UPDATE mh_prediction_jobs SET phase='predicting',updated_at=? WHERE job_id=?",
                               (utcnow(), job_id))
                timeout = int(manifest['spec'].get('inference', {}).get('timeout_seconds', 60))
                result = self.hub.predict(row['project_id'], row['model_id'], row['version'], request,
                                          runtime_session=_SessionFacade(self.runtime_supervisor, instance, timeout))
            result_doc = result
            with self.catalog._lock, self.catalog._db() as db:
                db.execute('''UPDATE mh_prediction_jobs SET status='succeeded',phase='complete',
                    result_run_id=?,result_json=?,error=NULL,updated_at=? WHERE job_id=? AND status='running' ''',
                    (result.get('run_id'), json_text(result_doc), utcnow(), job_id))
        except Exception as exc:
            LOG.exception('Model inference job failed: %s', job_id)
            error = str(exc)[:1600] if isinstance(exc, FoundationError) else 'Model inference failed; inspect system logs'
            with self.catalog._db() as db:
                db.execute("UPDATE mh_prediction_jobs SET status='failed',phase='failed',error=?,updated_at=? WHERE job_id=? AND status='running'",
                           (error, utcnow(), job_id))
        return True

    def runtime_instances(self, pid: str, limit: int = 50) -> dict:
        return self.hub.list_runtime_instances(pid, limit)

    def close(self):
        self.runtime_supervisor.close()


class _SessionFacade:
    """Adapt supervisor-managed sessions to ModelHub's predict(session) hook."""
    def __init__(self, supervisor, instance, timeout):
        self.supervisor = supervisor
        self.instance = instance
        self.timeout = timeout

    def predict(self, request, timeout):
        return self.supervisor.predict(self.instance, request, timeout or self.timeout)
