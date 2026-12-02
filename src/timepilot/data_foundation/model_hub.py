"""Project-scoped immutable model packages and controlled inference providers.

Registration is static-only. User code executes only through an explicitly
configured runtime provider; execution is disabled by default.
"""
from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
import time
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

import jsonschema

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .contracts import FoundationError, content_sha
from .service import json_text, utcnow

MAX_PACKAGE_BYTES = 512 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 2 * 1024 * 1024 * 1024
MAX_MEMBERS = 5000
MAX_RATIO = 200
MAX_INFERENCE_INPUT_BYTES = 8 * 1024 * 1024
MAX_INFERENCE_OUTPUT_BYTES = 32 * 1024 * 1024


def model_input_batch_size(input_doc: dict) -> int:
    """Return the leading sample dimension and reject misaligned arrays."""
    if not isinstance(input_doc, dict):
        raise FoundationError('Model input must be an object')
    sizes = {}
    index = input_doc.get('index')
    if isinstance(index, list):
        sizes['index'] = len(index)
    for section in ('features', 'metadata'):
        values = input_doc.get(section, {})
        if isinstance(values, dict):
            for name, value in values.items():
                if isinstance(value, list):
                    sizes[f'{section}.{name}'] = len(value)
    if len(set(sizes.values())) > 1:
        raise FoundationError('Model input arrays have inconsistent sample counts: ' + str(sizes))
    if sizes and next(iter(sizes.values())) == 0:
        raise FoundationError('Model input batch must contain at least one sample')
    return next(iter(sizes.values()), 1)


class ModelManifest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    api_version: str = Field(pattern=r'^timepilot\.ai/v1$')
    kind: str = Field(pattern=r'^ModelPackage$')
    metadata: dict[str, Any]
    spec: dict[str, Any]

    @classmethod
    def validate_document(cls, doc: Any) -> 'ModelManifest':
        try:
            result = cls.model_validate(doc)
        except ValidationError as exc:
            raise FoundationError(f'Invalid model manifest: {exc}') from exc
        meta, spec = result.metadata, result.spec
        if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{1,119}', str(meta.get('name', ''))):
            raise FoundationError('metadata.name must be 2-120 safe characters')
        if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+(?:[-+][a-zA-Z0-9.-]+)?', str(meta.get('version', ''))):
            raise FoundationError('metadata.version must be semantic version')
        impl = spec.get('implementation')
        if not isinstance(impl, dict) or impl.get('type') not in {'python_adapter', 'http_service', 'onnx', 'lightgbm', 'xgboost', 'torchscript', 'tensorflow'}:
            raise FoundationError('Unsupported or missing implementation.type')
        if impl.get('type') == 'python_adapter':
            entry = str(impl.get('entrypoint', ''))
            if ':' not in entry:
                raise FoundationError('Python adapter entrypoint must use path.py:ClassName')
            path, symbol = entry.split(':', 1)
            _safe_member(path)
            if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', symbol):
                raise FoundationError('Invalid Python adapter class name')
        contracts = spec.get('contracts')
        if not isinstance(contracts, dict) or not contracts.get('input') or not contracts.get('output'):
            raise FoundationError('Both input and output contracts are required')
        for key in ('input', 'output'):
            _safe_member(str(contracts[key]))
        runtime = spec.get('runtime')
        if not isinstance(runtime, dict):
            raise FoundationError('spec.runtime must be an object')
        runtime_python = str(runtime.get('python', '3.12'))
        if not re.fullmatch(r'[0-9]+\.[0-9]+', runtime_python):
            raise FoundationError('runtime.python must be a major.minor version')
        resources = spec.get('resources', {})
        if not isinstance(resources, dict):
            raise FoundationError('spec.resources must be an object')
        cpu = resources.get('cpu', 1)
        memory = resources.get('memory_mb', 2048)
        gpu_count = resources.get('gpu_count', 0)
        if isinstance(cpu, bool) or not isinstance(cpu, (int, float)) or not 0.25 <= float(cpu) <= 64:
            raise FoundationError('resources.cpu must be between 0.25 and 64')
        if isinstance(memory, bool) or not isinstance(memory, int) or not 256 <= memory <= 131072:
            raise FoundationError('resources.memory_mb must be between 256 and 131072')
        if isinstance(gpu_count, bool) or not isinstance(gpu_count, int) or not 0 <= gpu_count <= 16:
            raise FoundationError('resources.gpu_count must be an integer between 0 and 16')
        inference = spec.get('inference', {})
        if not isinstance(inference, dict):
            raise FoundationError('spec.inference must be an object')
        timeout = inference.get('timeout_seconds', 60)
        batch_size = inference.get('max_batch_size', 256)
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 3600:
            raise FoundationError('inference.timeout_seconds must be between 1 and 3600')
        if isinstance(batch_size, bool) or not isinstance(batch_size, int) or not 1 <= batch_size <= 1000000:
            raise FoundationError('inference.max_batch_size must be between 1 and 1000000')
        artifacts = spec.get('artifacts', {'directory': 'artifacts'})
        if not isinstance(artifacts, dict):
            raise FoundationError('spec.artifacts must be an object')
        _safe_member(str(artifacts.get('directory', 'artifacts')))
        return result


def _safe_member(name: str) -> PurePosixPath:
    p = PurePosixPath(name)
    if not name or p.is_absolute() or any(part in {'', '.', '..'} for part in p.parts) or '\\' in name or ':' in name:
        raise FoundationError(f'Unsafe package path: {name!r}')
    return p


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


class ModelHub:
    def __init__(self, service):
        self.service = service
        self.catalog = service.catalog
        self.root = Path(self.catalog.home) / 'model_hub' / 'artifacts'
        self.root.mkdir(parents=True, exist_ok=True)
        with self.catalog._lock, self.catalog._db() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS mh_models (
              project_id TEXT NOT NULL, model_id TEXT NOT NULL, name TEXT NOT NULL,
              latest_version TEXT NOT NULL, created_at TEXT NOT NULL,
              PRIMARY KEY(project_id, model_id), UNIQUE(project_id, name));
            CREATE TABLE IF NOT EXISTS mh_model_versions (
              project_id TEXT NOT NULL, model_id TEXT NOT NULL, version TEXT NOT NULL,
              package_sha256 TEXT NOT NULL, manifest TEXT NOT NULL, artifact_path TEXT NOT NULL,
              file_count INTEGER NOT NULL, total_bytes INTEGER NOT NULL, file_index TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL,
              PRIMARY KEY(project_id, model_id, version),
              UNIQUE(project_id, package_sha256));
            CREATE TABLE IF NOT EXISTS mh_runtime_builds (
              build_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, model_id TEXT NOT NULL, version TEXT NOT NULL,
              provider TEXT NOT NULL, status TEXT NOT NULL, image_ref TEXT, image_digest TEXT,
              trust_boundary TEXT NOT NULL, build_log TEXT, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
              UNIQUE(project_id, model_id, version, provider));
            CREATE TABLE IF NOT EXISTS mh_prediction_runs (
              run_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, owner_id TEXT NOT NULL, model_id TEXT NOT NULL, version TEXT NOT NULL,
              provider TEXT NOT NULL, status TEXT NOT NULL, request_sha256 TEXT NOT NULL, output_sha256 TEXT,
              request_json TEXT NOT NULL, output_json TEXT, latency_ms REAL, error TEXT, created_at TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS idx_mh_runs_project ON mh_prediction_runs(project_id, created_at);
            CREATE TABLE IF NOT EXISTS mh_prediction_jobs (
              job_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, owner_id TEXT NOT NULL,
              model_id TEXT NOT NULL, version TEXT NOT NULL, status TEXT NOT NULL, phase TEXT NOT NULL,
              request_sha256 TEXT NOT NULL, request_json TEXT NOT NULL, result_run_id TEXT,
              result_json TEXT, error TEXT, attempts INTEGER NOT NULL DEFAULT 0,
              cancel_requested INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS idx_mh_prediction_jobs_queue
              ON mh_prediction_jobs(status, created_at);
            CREATE INDEX IF NOT EXISTS idx_mh_prediction_jobs_owner
              ON mh_prediction_jobs(project_id, owner_id, created_at);
            CREATE TABLE IF NOT EXISTS mh_runtime_instances (
              instance_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, model_id TEXT NOT NULL,
              version TEXT NOT NULL, provider TEXT NOT NULL, device TEXT NOT NULL,
              image_digest TEXT, status TEXT NOT NULL, pid INTEGER, container_name TEXT,
              request_count INTEGER NOT NULL DEFAULT 0, error_count INTEGER NOT NULL DEFAULT 0,
              cpu_request REAL NOT NULL DEFAULT 1.0, active_requests INTEGER NOT NULL DEFAULT 0,
              last_latency_ms REAL, started_at REAL, last_used_at REAL, last_error TEXT,
              worker_id TEXT, updated_at TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS idx_mh_runtime_project
              ON mh_runtime_instances(project_id, updated_at DESC);
            ''')
            cols = {r['name'] for r in db.execute('PRAGMA table_info(mh_model_versions)').fetchall()}
            if 'file_index' not in cols:
                db.execute("ALTER TABLE mh_model_versions ADD COLUMN file_index TEXT NOT NULL DEFAULT '{}'")
            runtime_cols = {r['name'] for r in db.execute('PRAGMA table_info(mh_runtime_instances)').fetchall()}
            if 'warmup_count' not in runtime_cols:
                db.execute('ALTER TABLE mh_runtime_instances ADD COLUMN warmup_count INTEGER NOT NULL DEFAULT 0')
            if 'cpu_request' not in runtime_cols:
                db.execute('ALTER TABLE mh_runtime_instances ADD COLUMN cpu_request REAL NOT NULL DEFAULT 1.0')
            if 'active_requests' not in runtime_cols:
                db.execute('ALTER TABLE mh_runtime_instances ADD COLUMN active_requests INTEGER NOT NULL DEFAULT 0')

    def _authorize(self, pid: str, write: bool = True):
        from .standardization_jobs import StandardizationJobs
        return StandardizationJobs(self.service)._actor(pid, write=write)

    def _validate_zip(self, data: bytes) -> tuple[dict, list[tuple[str, bytes]]]:
        if not data or len(data) > MAX_PACKAGE_BYTES:
            raise FoundationError('Package must be between 1 byte and 512 MiB')
        try:
            archive = zipfile.ZipFile(__import__('io').BytesIO(data))
        except (zipfile.BadZipFile, OSError) as exc:
            raise FoundationError('Invalid ZIP model package') from exc
        infos = archive.infolist()
        if not infos or len(infos) > MAX_MEMBERS:
            raise FoundationError('Invalid package member count')
        total = 0
        files: list[tuple[str, bytes]] = []
        for info in infos:
            path = _safe_member(info.filename.rstrip('/'))
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise FoundationError('Symbolic links are forbidden in model packages')
            if info.is_dir():
                continue
            total += info.file_size
            if total > MAX_UNCOMPRESSED_BYTES:
                raise FoundationError('Uncompressed package exceeds 2 GiB')
            if info.file_size and info.compress_size == 0:
                raise FoundationError('Invalid compressed member')
            if info.compress_size and info.file_size / info.compress_size > MAX_RATIO:
                raise FoundationError('Suspicious compression ratio')
            files.append((str(path), archive.read(info)))
        by_name = dict(files)
        if len(by_name) != len(files):
            raise FoundationError('Duplicate package paths are forbidden')
        if 'manifest.yaml' not in by_name:
            raise FoundationError('manifest.yaml is required at package root')
        try:
            manifest_doc = yaml.safe_load(by_name['manifest.yaml'].decode('utf-8'))
        except (UnicodeDecodeError, yaml.YAMLError) as exc:
            raise FoundationError('manifest.yaml must be valid UTF-8 YAML') from exc
        manifest = ModelManifest.validate_document(manifest_doc)
        spec = manifest.spec
        contract_docs = {}
        for key in ('input', 'output'):
            rel = str(spec['contracts'][key])
            _safe_member(rel)
            if rel not in by_name:
                raise FoundationError(f'Missing {key} contract: {rel}')
            try:
                contract = json.loads(by_name[rel].decode('utf-8'))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise FoundationError(f'{key} contract must be valid JSON') from exc
            if not isinstance(contract, dict) or contract.get('type') != 'object':
                raise FoundationError(f'{key} contract root must be a JSON object schema')
            try:
                jsonschema.Draft202012Validator.check_schema(contract)
            except jsonschema.SchemaError as exc:
                raise FoundationError(f'{key} contract is not a valid JSON Schema: {exc.message}') from exc
            contract_docs[key] = contract
        warmup_input = spec.get('inference', {}).get('warmup_input')
        if warmup_input is not None:
            if not isinstance(warmup_input, dict):
                raise FoundationError('inference.warmup_input must be an input-contract object')
            try:
                jsonschema.validate(warmup_input, contract_docs['input'])
            except jsonschema.ValidationError as exc:
                raise FoundationError(f'inference.warmup_input does not match input contract: {exc.message}') from exc
            if len(json.dumps(warmup_input, ensure_ascii=False, allow_nan=False).encode('utf-8')) > MAX_INFERENCE_INPUT_BYTES:
                raise FoundationError('inference.warmup_input exceeds 8 MiB')
        if 'requirements.lock' in by_name:
            lock_text = by_name['requirements.lock'].decode('utf-8', errors='strict')
            for line_number, raw_line in enumerate(lock_text.splitlines(), 1):
                line = raw_line.strip()
                if not line or line.startswith('#'):
                    continue
                if line.startswith(('-', 'http://', 'https://')) or ' @ ' in line:
                    raise FoundationError(f'requirements.lock line {line_number} contains an unsupported option or direct URL')
                if '==' not in line or '--hash=sha256:' not in line:
                    raise FoundationError(f'requirements.lock line {line_number} must pin an exact version and SHA256 hash')
        impl = spec['implementation']
        if impl.get('type') == 'python_adapter':
            source, class_name = impl['entrypoint'].split(':', 1)
            if source not in by_name:
                raise FoundationError(f'Missing Python entrypoint file: {source}')
            try:
                tree = ast.parse(by_name[source].decode('utf-8'), filename=source)
            except (UnicodeDecodeError, SyntaxError) as exc:
                raise FoundationError(f'Python entrypoint syntax check failed: {exc}') from exc
            model_class = next((node for node in tree.body
                                if isinstance(node, ast.ClassDef) and node.name == class_name), None)
            if model_class is None:
                raise FoundationError(f'Python entrypoint class not found: {class_name}')
            methods = {node.name for node in model_class.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
            required = {'load', 'predict', 'health', 'close'}
            missing = sorted(required - methods)
            if missing:
                raise FoundationError(f'Python adapter is missing required methods: {", ".join(missing)}')
        return manifest.model_dump(mode='json'), files

    def import_package(self, pid: str, data: bytes) -> dict:
        self._authorize(pid)
        manifest, files = self._validate_zip(data)
        name = manifest['metadata']['name']
        version = manifest['metadata']['version']
        package_sha = hashlib.sha256(data).hexdigest()
        model_id = content_sha({'project_id': pid, 'name': name})[:32]
        target = self.root / pid / model_id / version
        target.parent.mkdir(parents=True, exist_ok=True)
        with self.catalog._lock, self.catalog._db() as db:
            existing = db.execute('SELECT package_sha256,artifact_path FROM mh_model_versions WHERE project_id=? AND model_id=? AND version=?', (pid, model_id, version)).fetchone()
            if existing:
                if existing['package_sha256'] != package_sha:
                    raise FoundationError('Model version is immutable; create a new version')
                return self.get_version(pid, model_id, version)
            if target.exists():
                raise FoundationError('Artifact path exists without registry receipt; manual reconciliation required')
            with tempfile.TemporaryDirectory(prefix='tp-model-package-') as temp:
                stage = Path(temp)
                for rel, content in files:
                    out = stage.joinpath(*PurePosixPath(rel).parts)
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_bytes(content)
                shutil.copytree(stage, target)
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT name FROM mh_models WHERE project_id=? AND model_id=?', (pid, model_id)).fetchone()
            if row is None:
                db.execute('INSERT INTO mh_models VALUES(?,?,?,?,?)', (pid, model_id, name, version, utcnow()))
            else:
                db.execute('UPDATE mh_models SET latest_version=? WHERE project_id=? AND model_id=?', (version, pid, model_id))
            file_index = {rel: hashlib.sha256(content).hexdigest() for rel, content in files}
            db.execute('''INSERT INTO mh_model_versions
              (project_id,model_id,version,package_sha256,manifest,artifact_path,file_count,total_bytes,file_index,created_at)
              VALUES(?,?,?,?,?,?,?,?,?,?)''',
              (pid, model_id, version, package_sha, json_text(manifest), str(target), len(files),
               sum(len(x[1]) for x in files), json_text(file_index), utcnow()))
        return self.get_version(pid, model_id, version)

    def list_models(self, pid: str, offset: int = 0, limit: int = 50) -> dict:
        self._authorize(pid, write=False)
        if not 0 <= offset <= 100000 or not 1 <= limit <= 100:
            raise FoundationError('Invalid model registry pagination')
        with self.catalog._db() as db:
            rows = db.execute('''SELECT m.model_id,m.name,m.latest_version,m.created_at,
              COUNT(v.version) AS version_count FROM mh_models m JOIN mh_model_versions v
              ON v.project_id=m.project_id AND v.model_id=m.model_id
              WHERE m.project_id=? GROUP BY m.model_id ORDER BY m.created_at DESC LIMIT ? OFFSET ?''',
                              (pid, limit, offset)).fetchall()
            total = db.execute('SELECT COUNT(*) FROM mh_models WHERE project_id=?', (pid,)).fetchone()[0]
        return {'schema_version': 'model-hub-registry-v1', 'total': total, 'items': [dict(r) for r in rows]}

    def get_version(self, pid: str, model_id: str, version: str) -> dict:
        self._authorize(pid, write=False)
        with self.catalog._db() as db:
            row = db.execute('SELECT * FROM mh_model_versions WHERE project_id=? AND model_id=? AND version=?', (pid, model_id, version)).fetchone()
        if row is None:
            raise KeyError('Model package version not found')
        doc = json.loads(row['manifest'])
        path = Path(row['artifact_path'])
        if not path.is_dir():
            raise FoundationError('Registered model package artifacts are missing')
        file_index = json.loads(row['file_index'])
        actual_files = {p.relative_to(path).as_posix(): _sha(p) for p in path.rglob('*') if p.is_file()}
        if actual_files != file_index or len(actual_files) != row['file_count']:
            raise FoundationError('Registered model package artifact checksum mismatch')
        with self.catalog._db() as db:
            builds = db.execute('SELECT provider,status,trust_boundary,image_digest,updated_at FROM mh_runtime_builds WHERE project_id=? AND model_id=? AND version=? ORDER BY updated_at DESC',
                                (pid, model_id, version)).fetchall()
        runtime_builds = [dict(item) for item in builds]
        execution_status = 'runtime_ready' if any(item['status'] == 'ready' for item in runtime_builds) else 'not_executed_requires_isolated_runtime'
        return {'model_id': model_id, 'version': version, 'package_sha256': row['package_sha256'],
                'manifest': doc, 'file_count': row['file_count'], 'total_bytes': row['total_bytes'],
                'created_at': row['created_at'], 'artifact_integrity': 'sha256_verified',
                'execution_status': execution_status, 'runtime_builds': runtime_builds}

    def list_versions(self, pid: str, model_id: str) -> dict:
        self._authorize(pid, write=False)
        with self.catalog._db() as db:
            rows = db.execute('SELECT version,package_sha256,file_count,total_bytes,created_at FROM mh_model_versions WHERE project_id=? AND model_id=? ORDER BY created_at DESC', (pid, model_id)).fetchall()
            versions = []
            for row in rows:
                item = dict(row)
                builds = db.execute('SELECT provider,status,trust_boundary,image_digest,updated_at FROM mh_runtime_builds WHERE project_id=? AND model_id=? AND version=? ORDER BY updated_at DESC',
                                    (pid, model_id, row['version'])).fetchall()
                item['runtime_builds'] = [dict(build) for build in builds]
                versions.append(item)
        if not rows:
            raise KeyError('Model not found')
        return {'model_id': model_id, 'versions': versions}

    def create_custom_package(self, pid: str, *, name: str, version: str, source_code: str,
                              input_schema: dict, output_schema: dict, weight_name: str | None = None,
                              weight_bytes: bytes | None = None, requirements_lock: str = '',
                              framework: str = 'python', cpu: float = 1, memory_mb: int = 2048,
                              gpu_count: int = 0, timeout_seconds: int = 60,
                              max_batch_size: int = 256) -> dict:
        """Create a standard package from code and optional weights submitted by the UI."""
        self._authorize(pid)
        if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{1,119}', name):
            raise FoundationError('Model name must be 2-120 safe characters')
        if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+(?:[-+][a-zA-Z0-9.-]+)?', version):
            raise FoundationError('Model version must be semantic version')
        if not source_code.strip() or len(source_code.encode('utf-8')) > 2 * 1024 * 1024:
            raise FoundationError('Python source must be between 1 byte and 2 MiB')
        if len(requirements_lock.encode('utf-8')) > 256 * 1024:
            raise FoundationError('requirements.lock exceeds 256 KiB')
        if weight_bytes is not None and len(weight_bytes) > MAX_PACKAGE_BYTES - 4 * 1024 * 1024:
            raise FoundationError('Model weight exceeds package upload limit')
        if not isinstance(input_schema, dict) or not isinstance(output_schema, dict):
            raise FoundationError('Input and output schemas must be JSON objects')
        if input_schema.get('type') != 'object' or output_schema.get('type') != 'object':
            raise FoundationError('Input and output schema roots must be object')
        if framework not in {'python', 'pytorch', 'tensorflow', 'jax', 'onnx', 'custom'}:
            raise FoundationError('Unsupported framework label')
        try:
            jsonschema.Draft202012Validator.check_schema(input_schema)
            jsonschema.Draft202012Validator.check_schema(output_schema)
        except jsonschema.SchemaError as exc:
            raise FoundationError(f'Invalid JSON Schema: {exc.message}') from exc
        try:
            ast.parse(source_code, filename='src/model.py')
        except SyntaxError as exc:
            raise FoundationError(f'Python source syntax check failed: {exc}') from exc
        safe_weight = None
        if weight_bytes is not None:
            safe_weight = Path(weight_name or 'weights.bin').name
            if safe_weight in {'', '.', '..'} or not re.fullmatch(r'[A-Za-z0-9_.-]{1,120}', safe_weight):
                raise FoundationError('Weight filename must be a simple safe filename')
        manifest = {
            'api_version': 'timepilot.ai/v1', 'kind': 'ModelPackage',
            'metadata': {'name': name, 'version': version,
                         'description': 'Custom Python model submitted through TimePilot Model Hub'},
            'spec': {
                'task': {'family': 'custom'},
                'implementation': {'type': 'python_adapter', 'entrypoint': 'src/model.py:Predictor'},
                'runtime': {'python': '3.12', 'framework': framework, 'device': 'cpu'},
                'artifacts': {'directory': 'artifacts'},
                'contracts': {'input': 'contracts/input.schema.json',
                              'output': 'contracts/output.schema.json'},
                'resources': {'cpu': cpu, 'memory_mb': memory_mb, 'gpu_count': gpu_count},
                'inference': {'mode': 'sync', 'timeout_seconds': timeout_seconds, 'max_batch_size': max_batch_size}
            }
        }
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('manifest.yaml', yaml.safe_dump(manifest, sort_keys=False, allow_unicode=True))
            archive.writestr('src/model.py', source_code)
            archive.writestr('contracts/input.schema.json', json.dumps(input_schema, ensure_ascii=False, indent=2))
            archive.writestr('contracts/output.schema.json', json.dumps(output_schema, ensure_ascii=False, indent=2))
            if safe_weight and weight_bytes is not None:
                archive.writestr(f'artifacts/{safe_weight}', weight_bytes)
            if requirements_lock.strip():
                archive.writestr('requirements.lock', requirements_lock.strip() + '\n')
        return self.import_package(pid, buffer.getvalue())

    def _runtime_provider(self):
        from timepilot.model_runtime.providers import LocalDevRuntime, OCIContainerRuntime
        runner = Path(__file__).resolve().parents[1] / 'model_runtime' / 'runner.py'
        sdk_dir = Path(__file__).resolve().parents[2] / 'timepilot_model_sdk'
        provider = os.getenv('TIMEPILOT_MODEL_RUNTIME', 'disabled').strip().lower()
        if provider == 'local-dev':
            if os.getenv('TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE') != '1':
                raise FoundationError('local-dev runtime requires TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE=1 and is only for trusted packages')
            return LocalDevRuntime(runner)
        if provider == 'oci':
            return OCIContainerRuntime(runner, sdk_dir)
        raise FoundationError('Model runtime is disabled. Configure TIMEPILOT_MODEL_RUNTIME=oci; local-dev is only for trusted local testing.')

    def build(self, pid: str, model_id: str, version: str) -> dict:
        self._authorize(pid)
        info = self.get_version(pid, model_id, version)
        package_dir = self.root / pid / model_id / version
        manifest = info['manifest']
        provider = self._runtime_provider()
        build_id = uuid.uuid4().hex
        safe_version = re.sub(r'[^A-Za-z0-9_.-]', '-', version)
        image_tag = f"timepilot-model-{model_id[:12]}:{safe_version}-{info['package_sha256'][:12]}"
        build_dir = Path(self.catalog.home) / 'model_hub' / 'builds' / pid / model_id / version
        now = utcnow()
        with self.catalog._lock, self.catalog._db() as db:
            old = db.execute('SELECT * FROM mh_runtime_builds WHERE project_id=? AND model_id=? AND version=? AND provider=?',
                             (pid, model_id, version, provider.name)).fetchone()
            if old and old['status'] == 'ready':
                return dict(old)
            db.execute('''INSERT INTO mh_runtime_builds(build_id,project_id,model_id,version,provider,status,
                trust_boundary,created_at,updated_at) VALUES(?,?,?,?,?,'building',?,?,?)
                ON CONFLICT(project_id,model_id,version,provider) DO UPDATE SET build_id=excluded.build_id,
                status='building',error=NULL,build_log=NULL,updated_at=excluded.updated_at''',
                (build_id, pid, model_id, version, provider.name, provider.trust_boundary, now, now))
        try:
            result = provider.build(package_dir, build_dir, manifest, image_tag)
            with self.catalog._lock, self.catalog._db() as db:
                db.execute('''UPDATE mh_runtime_builds SET status=?,image_ref=?,image_digest=?,trust_boundary=?,
                    build_log=?,error=NULL,updated_at=? WHERE project_id=? AND model_id=? AND version=? AND provider=?''',
                    (result['status'], result.get('image_ref'), result.get('image_digest'), result['trust_boundary'],
                     result.get('build_log', '')[-20000:], utcnow(), pid, model_id, version, provider.name))
        except Exception as exc:
            with self.catalog._lock, self.catalog._db() as db:
                db.execute('''UPDATE mh_runtime_builds SET status='failed',error=?,updated_at=?
                    WHERE project_id=? AND model_id=? AND version=? AND provider=?''',
                    (str(exc)[:4000], utcnow(), pid, model_id, version, provider.name))
            raise
        with self.catalog._db() as db:
            row = db.execute('SELECT * FROM mh_runtime_builds WHERE project_id=? AND model_id=? AND version=? AND provider=?',
                             (pid, model_id, version, provider.name)).fetchone()
        return dict(row)

    def predict(self, pid: str, model_id: str, version: str, request: dict, *, runtime_session=None) -> dict:
        actor = self._authorize(pid)
        if not isinstance(request, dict):
            raise FoundationError('Inference request must be an object')
        request_bytes = json.dumps(request, ensure_ascii=False, allow_nan=False,
                                   separators=(',', ':')).encode('utf-8')
        if len(request_bytes) > MAX_INFERENCE_INPUT_BYTES:
            raise FoundationError('Inference input exceeds 8 MiB')
        info = self.get_version(pid, model_id, version)
        manifest = info['manifest']
        if manifest['spec']['implementation']['type'] != 'python_adapter':
            raise FoundationError('This runtime currently supports python_adapter packages only')
        if 'input' not in request or not isinstance(request['input'], dict):
            raise FoundationError('Inference request requires an input object')
        package_dir = self.root / pid / model_id / version
        contract_paths = manifest['spec']['contracts']
        input_schema = json.loads((package_dir / contract_paths['input']).read_text(encoding='utf-8'))
        output_schema = json.loads((package_dir / contract_paths['output']).read_text(encoding='utf-8'))
        try:
            jsonschema.validate(request['input'], input_schema)
        except jsonschema.ValidationError as exc:
            raise FoundationError(f'Inference input contract failed: {exc.message}') from exc
        max_batch_size = int(manifest['spec'].get('inference', {}).get('max_batch_size', 256))
        batch_size = model_input_batch_size(request['input'])
        if batch_size > max_batch_size:
            raise FoundationError(f'Inference batch size {batch_size} exceeds manifest limit {max_batch_size}')
        device = request.get('device', 'cpu')
        if device != 'cpu':
            raise FoundationError('This Model Hub release is CPU-first; only device=cpu is enabled')
        provider = self._runtime_provider()
        with self.catalog._db() as db:
            build = db.execute('''SELECT * FROM mh_runtime_builds WHERE project_id=? AND model_id=?
                AND version=? AND provider=? AND status='ready' ''',
                (pid, model_id, version, provider.name)).fetchone()
        if build is None:
            raise FoundationError('Runtime has not been built for this model version; build it first')
        resources = manifest['spec'].get('resources', {})
        timeout = int(manifest['spec'].get('inference', {}).get('timeout_seconds', 60))
        if not 1 <= timeout <= 3600:
            raise FoundationError('Model inference timeout must be between 1 and 3600 seconds')
        parameters = request.get('parameters', {})
        if not isinstance(parameters, dict):
            raise FoundationError('Inference parameters must be an object')
        request_id = str(request.get('request_id') or uuid.uuid4().hex)
        if len(request_id) > 200:
            raise FoundationError('request_id exceeds 200 characters')
        runtime_request = {
            'request_id': request_id,
            'input': request['input'], 'parameters': parameters,
            'device': device,
        }
        run_id = uuid.uuid4().hex
        started = time.perf_counter()
        try:
            if runtime_session is not None:
                response = runtime_session.predict(runtime_request, timeout)
            elif provider.name == 'oci':
                response = provider.predict(package_dir, runtime_request, timeout,
                    int(resources.get('memory_mb', 2048)), build['image_digest'] or build['image_ref'],
                    float(resources.get('cpu', 2)), int(resources.get('gpu_count', 0)) if runtime_request['device'] == 'cuda' else 0)
            else:
                if runtime_request['device'] != 'cpu':
                    raise FoundationError('local-dev runtime supports CPU only; use OCI for GPU')
                response = provider.predict(package_dir, runtime_request, timeout,
                    int(resources.get('memory_mb', 2048)), float(resources.get('cpu', 1)))
            output = response.get('output')
            if not isinstance(output, dict):
                raise FoundationError('Model output must be a JSON object')
            output_bytes = json.dumps(output, ensure_ascii=False, allow_nan=False).encode('utf-8')
            if len(output_bytes) > MAX_INFERENCE_OUTPUT_BYTES:
                raise FoundationError('Model output exceeds 32 MiB')
            try:
                jsonschema.validate(output, output_schema)
            except jsonschema.ValidationError as exc:
                raise FoundationError(f'Inference output contract failed: {exc.message}') from exc
            latency = float(response.get('inference_latency_ms', (time.perf_counter() - started) * 1000))
            output_sha = hashlib.sha256(json.dumps(output, ensure_ascii=False, allow_nan=False,
                                                   sort_keys=True).encode('utf-8')).hexdigest()
            with self.catalog._lock, self.catalog._db() as db:
                db.execute('''INSERT INTO mh_prediction_runs(run_id,project_id,owner_id,model_id,version,provider,status,
                    request_sha256,output_sha256,request_json,output_json,latency_ms,created_at)
                    VALUES(?,?,?,?,?,?,'success',?,?,?,?,?,?)''',
                    (run_id, pid, actor, model_id, version, provider.name,
                     hashlib.sha256(request_bytes).hexdigest(), output_sha, json_text(request),
                     json_text(output), latency, utcnow()))
            return {'run_id': run_id, 'status': 'success', 'model_id': model_id, 'model_version': version,
                    'runtime_provider': provider.name,
                    'runtime_trust_boundary': response.get('runtime_trust_boundary', provider.trust_boundary),
                    'inference_latency_ms': latency, 'output': output, 'output_sha256': output_sha}
        except Exception as exc:
            with self.catalog._lock, self.catalog._db() as db:
                db.execute('''INSERT INTO mh_prediction_runs(run_id,project_id,owner_id,model_id,version,provider,status,
                    request_sha256,request_json,error,latency_ms,created_at)
                    VALUES(?,?,?,?,?,?,'failed',?,?,?,?,?)''',
                    (run_id, pid, actor, model_id, version, provider.name,
                     hashlib.sha256(request_bytes).hexdigest(), json_text(request), str(exc)[:4000],
                     round((time.perf_counter() - started) * 1000, 3), utcnow()))
            raise

    def record_runtime_instance(self, event: dict) -> None:
        """Persist bounded operational metadata for a worker-owned runtime instance."""
        required = ('instance_id', 'project_id', 'model_id', 'version', 'provider', 'device', 'status')
        if any(key not in event for key in required):
            raise FoundationError('Runtime instance event is incomplete')
        worker_id = str(os.getpid())
        with self.catalog._lock, self.catalog._db() as db:
            db.execute("""INSERT INTO mh_runtime_instances(
                instance_id,project_id,model_id,version,provider,device,image_digest,status,pid,
                container_name,request_count,error_count,warmup_count,cpu_request,active_requests,
                last_latency_ms,started_at,last_used_at,last_error,worker_id,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(instance_id) DO UPDATE SET status=excluded.status,pid=excluded.pid,
                container_name=excluded.container_name,request_count=excluded.request_count,
                error_count=excluded.error_count,warmup_count=excluded.warmup_count,
                cpu_request=excluded.cpu_request,active_requests=excluded.active_requests,
                last_latency_ms=excluded.last_latency_ms,last_used_at=excluded.last_used_at,
                last_error=excluded.last_error,updated_at=excluded.updated_at""",
                (event['instance_id'], event['project_id'], event['model_id'], event['version'],
                 event['provider'], event['device'], event.get('image_digest'), event['status'],
                 event.get('pid'), event.get('container_name'), int(event.get('request_count', 0)),
                 int(event.get('error_count', 0)), int(event.get('warmup_count', 0)),
                 float(event.get('cpu_request', 1.0)), int(event.get('active_requests', 0)),
                 event.get('last_latency_ms'), event.get('started_at'), event.get('last_used_at'),
                 event.get('last_error'), worker_id, utcnow()))

    def list_runtime_instances(self, pid: str, limit: int = 50) -> dict:
        self._authorize(pid, write=False)
        if not 1 <= limit <= 200:
            raise FoundationError('Invalid runtime instance limit')
        with self.catalog._db() as db:
            rows = db.execute("""SELECT instance_id,model_id,version,provider,device,status,pid,
                container_name,request_count,error_count,warmup_count,cpu_request,active_requests,
                last_latency_ms,started_at,last_used_at,last_error,worker_id,updated_at FROM mh_runtime_instances
                WHERE project_id=? ORDER BY updated_at DESC LIMIT ?""", (pid, limit)).fetchall()
            project_totals = db.execute("""SELECT COALESCE(SUM(cpu_request),0) AS reserved,
                COALESCE(SUM(active_requests),0) AS active FROM mh_runtime_instances
                WHERE project_id=? AND status IN ('starting','ready','degraded')""", (pid,)).fetchone()
            global_totals = db.execute("""SELECT COALESCE(SUM(cpu_request),0) AS reserved,
                COALESCE(SUM(active_requests),0) AS active FROM mh_runtime_instances
                WHERE status IN ('starting','ready','degraded')""").fetchone()
        budget = float(os.getenv('TIMEPILOT_MODEL_MAX_CPU_CORES', str(os.cpu_count() or 4)))
        return {'items': [dict(row) for row in rows],
                'cpu_budget_cores': budget,
                'project_cpu_reserved_cores': float(project_totals['reserved']),
                'global_cpu_reserved_cores': float(global_totals['reserved']),
                'project_active_requests': int(project_totals['active']),
                'global_active_requests': int(global_totals['active'])}

    def list_runs(self, pid: str, limit: int = 50) -> dict:
        actor = self._authorize(pid, write=False)
        if not 1 <= limit <= 200:
            raise FoundationError('Invalid prediction run limit')
        with self.catalog._db() as db:
            rows = db.execute('''SELECT run_id,model_id,version,provider,status,request_sha256,output_sha256,
                latency_ms,error,created_at FROM mh_prediction_runs WHERE project_id=? AND owner_id=?
                ORDER BY created_at DESC LIMIT ?''', (pid, actor, limit)).fetchall()
        return {'items': [dict(row) for row in rows]}

    def get_run(self, pid: str, run_id: str) -> dict:
        actor = self._authorize(pid, write=False)
        with self.catalog._db() as db:
            row = db.execute('SELECT * FROM mh_prediction_runs WHERE project_id=? AND run_id=? AND owner_id=?',
                             (pid, run_id, actor)).fetchone()
        if row is None:
            raise KeyError('Model prediction run not found')
        result = dict(row)
        result.pop('owner_id', None)
        result['request'] = json.loads(result.pop('request_json'))
        output_json = result.pop('output_json')
        result['output'] = json.loads(output_json) if output_json else None
        return result
