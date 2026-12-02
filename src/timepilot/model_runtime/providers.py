"""Model runtime providers.

LocalDevRuntime is an explicit, trusted-code-only development facility. It is
not a security boundary. OCIContainerRuntime is the production isolation path.
"""
from __future__ import annotations

import importlib.util
import json
import math
from collections import deque
import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from timepilot.data_foundation.contracts import FoundationError


def _tail(file_obj, limit: int = 20_000) -> str:
    file_obj.flush()
    file_obj.seek(0, os.SEEK_END)
    size = file_obj.tell()
    file_obj.seek(max(0, size - limit), os.SEEK_SET)
    return file_obj.read(limit).decode("utf-8", errors="replace")


def _terminate_process(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name != "nt":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except ProcessLookupError:
        pass
    proc.wait(timeout=10)


class BoundedLogBuffer:
    """Drain child stderr continuously while retaining only the last MiB."""
    def __init__(self, stream, max_bytes: int = 1024 * 1024):
        self.stream = stream
        self.max_bytes = max_bytes
        self._chunks = deque()
        self._size = 0
        self._lock = threading.Lock()
        self._reader = threading.Thread(target=self._drain, name='tp-model-runtime-stderr', daemon=True)
        self._reader.start()

    def _drain(self):
        try:
            while True:
                chunk = self.stream.read(8192)
                if not chunk:
                    break
                if isinstance(chunk, str):
                    chunk = chunk.encode('utf-8', errors='replace')
                with self._lock:
                    self._chunks.append(chunk)
                    self._size += len(chunk)
                    while self._size > self.max_bytes and self._chunks:
                        excess = self._size - self.max_bytes
                        first = self._chunks[0]
                        if len(first) <= excess:
                            self._chunks.popleft()
                            self._size -= len(first)
                        else:
                            self._chunks[0] = first[excess:]
                            self._size -= excess
        except (OSError, ValueError):
            return

    def tail(self, limit: int = 3000) -> str:
        with self._lock:
            data = b''.join(self._chunks)
        return data[-limit:].decode('utf-8', errors='replace')

    def close(self):
        try:
            self.stream.close()
        except Exception:
            pass


class PersistentRuntimeSession:
    """Synchronous request facade over a long-lived JSON-lines runner process."""

    def __init__(self, process: subprocess.Popen, *, log_file, startup_timeout: int = 120,
                 provider_name: str, trust_boundary: str, container_name: str | None = None,
                 oci_command: str | None = None):
        self.process = process
        self.log_file = log_file
        self.container_name = container_name
        self.oci_command = oci_command
        self.provider_name = provider_name
        self.trust_boundary = trust_boundary
        self._responses: queue.Queue = queue.Queue()
        self._write_lock = threading.Lock()
        self._closed = False
        self._request_count = 0
        self._error_count = 0
        self._last_latency_ms = None
        self._reader = threading.Thread(target=self._read_loop, name='tp-model-runtime-stdout', daemon=True)
        self._reader.start()
        try:
            ready = self._responses.get(timeout=max(1, startup_timeout))
        except queue.Empty as exc:
            self.close()
            raise FoundationError('Model runtime startup timed out: ' + self.log_tail()) from exc
        if ready is None or ready.get('type') != 'ready' or ready.get('status') != 'ready':
            self.close()
            message = (ready or {}).get('error', {}).get('message') or self.log_tail()
            raise FoundationError('Model runtime failed to load model: ' + str(message)[:2000])
        self._health = ready.get('health') or {'ready': True}
        self.started_at = time.time()

    def _read_loop(self):
        try:
            stream = self.process.stdout
            if stream is None:
                self._responses.put(None)
                return
            for line in stream:
                try:
                    self._responses.put(json.loads(line))
                except (ValueError, TypeError):
                    self._responses.put({'status': 'failed', 'error': {'message': 'Invalid runtime protocol response'}})
        finally:
            self._responses.put(None)

    def log_tail(self, limit: int = 3000) -> str:
        try:
            if hasattr(self.log_file, 'tail'):
                return self.log_file.tail(limit)
            self.log_file.flush()
            self.log_file.seek(0, os.SEEK_END)
            size = self.log_file.tell()
            self.log_file.seek(max(0, size-limit), os.SEEK_SET)
            return self.log_file.read(limit).decode('utf-8', errors='replace')
        except Exception:
            return ''

    @property
    def pid(self):
        return self.process.pid

    @property
    def request_count(self):
        return self._request_count

    @property
    def error_count(self):
        return self._error_count

    @property
    def last_latency_ms(self):
        return self._last_latency_ms

    def _call(self, op: str, payload: dict | None, timeout: int) -> dict:
        if self._closed or self.process.poll() is not None:
            raise FoundationError('Model runtime instance is not running')
        request_id = uuid.uuid4().hex
        envelope = {'id': request_id, 'op': op}
        if payload is not None:
            envelope['request'] = payload
        started = time.perf_counter()
        try:
            with self._write_lock:
                if self.process.stdin is None:
                    raise FoundationError('Model runtime input channel is closed')
                self.process.stdin.write(json.dumps(envelope, ensure_ascii=False, allow_nan=False) + '\n')
                self.process.stdin.flush()
                response = self._responses.get(timeout=max(1, timeout))
            if response is None:
                raise FoundationError('Model runtime exited unexpectedly: ' + self.log_tail())
            if response.get('id') != request_id:
                raise FoundationError('Model runtime protocol response ID mismatch')
            if response.get('status') != 'success':
                self._error_count += 1
                error = response.get('error') or {}
                raise FoundationError('Model inference failed: ' + str(error.get('message') or 'unknown error')[:2000])
            self._request_count += int(op == 'predict')
            self._last_latency_ms = round((time.perf_counter() - started) * 1000, 3)
            return response
        except queue.Empty as exc:
            self._error_count += 1
            self.close()
            raise FoundationError(f'Model runtime request timed out after {timeout} seconds') from exc
        except (BrokenPipeError, OSError) as exc:
            self._error_count += 1
            self.close()
            raise FoundationError('Model runtime communication failed: ' + self.log_tail()) from exc

    def predict(self, request: dict, timeout: int) -> dict:
        response = self._call('predict', request, timeout)
        return {'status': 'success', 'output': response.get('output'), 'health': response.get('health'),
                'inference_latency_ms': self._last_latency_ms,
                'runtime_provider': self.provider_name, 'runtime_trust_boundary': self.trust_boundary}

    def health(self, timeout: int = 10) -> dict:
        if self.process.poll() is not None or self._closed:
            return {'ready': False, 'reason': 'process_exited'}
        response = self._call('health', None, timeout)
        return response.get('health') or {'ready': True}

    def snapshot(self) -> dict:
        alive = not self._closed and self.process.poll() is None
        return {'status': 'ready' if alive else 'stopped', 'pid': self.pid,
                'request_count': self._request_count, 'error_count': self._error_count,
                'last_latency_ms': self._last_latency_ms, 'started_at': self.started_at,
                'health': self._health if alive else {'ready': False}}

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            if self.process.stdin and self.process.poll() is None:
                with self._write_lock:
                    self.process.stdin.write(json.dumps({'id': uuid.uuid4().hex, 'op': 'shutdown'}) + '\n')
                    self.process.stdin.flush()
                self.process.stdin.close()
        except Exception:
            pass
        forced = False
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            forced = True
            _terminate_process(self.process)
        if forced and getattr(self, 'container_name', None):
            try:
                subprocess.run([getattr(self, 'oci_command', 'docker'), 'stop', '-t', '2', self.container_name],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8, check=False)
            except Exception:
                pass
        try:
            if self.process.stdout:
                self.process.stdout.close()
        except Exception:
            pass
        try:
            self.log_file.close()
        except Exception:
            pass


class LocalDevRuntime:
    name = "local-dev"
    trust_boundary = "host-subprocess-not-a-security-boundary"

    def __init__(self, runner: Path):
        self.runner = runner

    def build(self, package_dir: Path, build_dir: Path, manifest: dict[str, Any], image_tag: str) -> dict[str, Any]:
        lock = package_dir / "requirements.lock"
        if lock.is_file() and any(line.strip() and not line.strip().startswith("#") for line in lock.read_text(encoding="utf-8").splitlines()):
            raise FoundationError("local-dev does not install locked dependencies; use OCI or install the exact dependencies in the trusted host environment")
        resources = manifest.get("spec", {}).get("resources", {})
        if int(resources.get("gpu_count", 0)) > 0:
            raise FoundationError("local-dev runtime does not allocate GPU resources; use the OCI provider")
        framework = str(manifest.get("spec", {}).get("runtime", {}).get("framework", "python")).lower()
        module = {"pytorch": "torch", "tensorflow": "tensorflow", "jax": "jax",
                  "onnx": "onnxruntime", "lightgbm": "lightgbm", "xgboost": "xgboost"}.get(framework)
        if module and importlib.util.find_spec(module) is None:
            raise FoundationError(f"local-dev host environment is missing framework dependency: {module}")
        requested_python = str(manifest.get("spec", {}).get("runtime", {}).get("python", "3.12"))
        host_python = f"{sys.version_info.major}.{sys.version_info.minor}"
        warning = "" if requested_python == host_python else f" WARNING: package requests Python {requested_python}, host runs {host_python}."
        return {
            "provider": self.name,
            "status": "ready",
            "image_ref": None,
            "image_digest": None,
            "build_log": "No image build performed; trusted local subprocess mode." + warning,
            "trust_boundary": self.trust_boundary,
        }

    def start_session(self, package_dir: Path, *, device: str = 'cpu', resources: dict | None = None,
                      image_ref: str | None = None, startup_timeout: int = 120) -> PersistentRuntimeSession:
        if os.getenv('TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE') != '1':
            raise FoundationError('local-dev execution is disabled; only trusted local model code may run')
        if device != 'cpu':
            raise FoundationError('local-dev runtime supports CPU only; use OCI for GPU')
        resources = resources or {}
        cpu_threads = max(1, min(64, int(math.ceil(float(resources.get('cpu', 1))))) )
        env = {'PYTHONIOENCODING': 'utf-8', 'PYTHONHASHSEED': '0',
               'OMP_NUM_THREADS': str(cpu_threads), 'MKL_NUM_THREADS': str(cpu_threads),
               'OPENBLAS_NUM_THREADS': str(cpu_threads), 'NUMEXPR_NUM_THREADS': str(cpu_threads), 'NUMBA_NUM_THREADS': str(cpu_threads),
               'TF_NUM_INTRAOP_THREADS': str(cpu_threads), 'TF_NUM_INTEROP_THREADS': '1',
               'VECLIB_MAXIMUM_THREADS': str(cpu_threads), 'TIMEPILOT_MODEL_CPU_THREADS': str(cpu_threads)}
        for key in ('PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP'):
            if os.environ.get(key):
                env[key] = os.environ[key]
        process = subprocess.Popen([sys.executable, '-I', str(self.runner), '--package', str(package_dir),
                                    '--serve', '--device', device],
                                   cwd=str(package_dir.parent), env=env, stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8',
                                   bufsize=1, start_new_session=(os.name != 'nt'))
        return PersistentRuntimeSession(process, log_file=BoundedLogBuffer(process.stderr), startup_timeout=startup_timeout,
                                        provider_name=self.name, trust_boundary=self.trust_boundary)

    def predict(self, package_dir: Path, request: dict[str, Any], timeout: int, memory_mb: int, cpu_count: float = 1.0) -> dict[str, Any]:
        if os.getenv("TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE") != "1":
            raise FoundationError("local-dev execution is disabled; set TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE=1 only for trusted local packages")
        with tempfile.TemporaryDirectory(prefix="tp-model-infer-") as tmp, tempfile.TemporaryFile() as log:
            root = Path(tmp)
            input_path = root / "request.json"
            output_path = root / "response.json"
            input_path.write_text(json.dumps(request, ensure_ascii=False, allow_nan=False), encoding="utf-8")
            cpu_threads = max(1, min(64, int(math.ceil(float(cpu_count)))))
            env = {"PYTHONIOENCODING": "utf-8", "PYTHONHASHSEED": "0",
                   "OMP_NUM_THREADS": str(cpu_threads), "MKL_NUM_THREADS": str(cpu_threads),
                   "OPENBLAS_NUM_THREADS": str(cpu_threads), "NUMEXPR_NUM_THREADS": str(cpu_threads),
                   "NUMBA_NUM_THREADS": str(cpu_threads), "TF_NUM_INTRAOP_THREADS": str(cpu_threads),
                   "TF_NUM_INTEROP_THREADS": "1", "VECLIB_MAXIMUM_THREADS": str(cpu_threads),
                   "TIMEPILOT_MODEL_CPU_THREADS": str(cpu_threads)}
            for key in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"):
                if os.environ.get(key):
                    env[key] = os.environ[key]
            started = time.perf_counter()
            proc = subprocess.Popen(
                [sys.executable, "-I", str(self.runner), "--package", str(package_dir),
                 "--input", str(input_path), "--output", str(output_path)],
                cwd=tmp, env=env, stdout=log, stderr=subprocess.STDOUT,
                start_new_session=(os.name != "nt"),
            )
            try:
                proc.wait(timeout=max(1, timeout))
            except subprocess.TimeoutExpired:
                _terminate_process(proc)
                raise FoundationError(f"Model inference timed out after {timeout} seconds; log: {_tail(log, 2000)}")
            elapsed = round((time.perf_counter() - started) * 1000, 3)
            if not output_path.is_file():
                raise FoundationError(f"Model runner exited without a result (code={proc.returncode}): {_tail(log, 2000)}")
            if output_path.stat().st_size > 32 * 1024 * 1024:
                raise FoundationError("Model runner output exceeds 32 MiB")
            response = json.loads(output_path.read_text(encoding="utf-8"))
            if proc.returncode != 0 or response.get("status") != "success":
                error = response.get("error", {})
                message = error.get("message") or _tail(log, 2000) or "Model inference failed"
                raise FoundationError(f"Custom model failed: {message}")
            response["inference_latency_ms"] = elapsed
            response["runtime_provider"] = self.name
            response["runtime_trust_boundary"] = self.trust_boundary
            return response


class OCIContainerRuntime:
    name = "oci"
    trust_boundary = "container-isolated-network-disabled"

    def __init__(self, runner: Path, sdk_dir: Path):
        self.runner = runner
        self.sdk_dir = sdk_dir
        self.command = os.getenv("TIMEPILOT_OCI_COMMAND", "docker")

    def _require_cli(self) -> str:
        executable = shutil.which(self.command)
        if not executable:
            raise FoundationError(f"OCI runtime command not found: {self.command}")
        return executable

    @staticmethod
    def _run(command: list[str], timeout: int, cwd: Path | None = None) -> tuple[int, str]:
        with tempfile.TemporaryFile() as log:
            proc = subprocess.Popen(command, cwd=cwd, stdout=log, stderr=subprocess.STDOUT,
                                    start_new_session=(os.name != "nt"))
            try:
                proc.wait(timeout=max(1, timeout))
            except subprocess.TimeoutExpired as exc:
                _terminate_process(proc)
                raise FoundationError(f"OCI command timed out after {timeout} seconds: {_tail(log, 4000)}") from exc
            output = _tail(log)
            if proc.returncode != 0:
                raise FoundationError(f"OCI command failed ({proc.returncode}): {output[-5000:]}")
            return proc.returncode, output

    def build(self, package_dir: Path, build_dir: Path, manifest: dict[str, Any], image_tag: str) -> dict[str, Any]:
        executable = self._require_cli()
        build_dir.mkdir(parents=True, exist_ok=True)
        context = build_dir / "context"
        if context.exists():
            shutil.rmtree(context)
        (context / "model").mkdir(parents=True)
        (context / "sdk" / "timepilot_model_sdk").mkdir(parents=True)
        shutil.copytree(package_dir, context / "model", dirs_exist_ok=True)
        shutil.copy2(self.sdk_dir / "__init__.py", context / "sdk" / "timepilot_model_sdk" / "__init__.py")
        shutil.copy2(self.runner, context / "runner.py")
        base = os.getenv("TIMEPILOT_MODEL_BASE_IMAGE", "python:3.12-slim")
        if not base or any(ch in base for ch in "\n\r;&|`$"):
            raise FoundationError("Invalid TIMEPILOT_MODEL_BASE_IMAGE")
        if os.getenv("TIMEPILOT_ENTERPRISE_MODE") == "1" and "@sha256:" not in base:
            raise FoundationError("Enterprise OCI builds require TIMEPILOT_MODEL_BASE_IMAGE pinned by sha256 digest")
        framework = str(manifest.get("spec", {}).get("runtime", {}).get("framework", "python")).lower()
        framework_module = {"pytorch": "torch", "tensorflow": "tensorflow", "jax": "jax",
                            "onnx": "onnxruntime", "lightgbm": "lightgbm", "xgboost": "xgboost"}.get(framework)
        runtime_python = str(manifest.get("spec", {}).get("runtime", {}).get("python", "3.12"))
        python_check = f"RUN python -c \"import sys; assert f'{{sys.version_info.major}}.{{sys.version_info.minor}}' == '{runtime_python}', 'Python runtime mismatch'\"\n"
        framework_check = f"RUN python -c \"import {framework_module}\"\n" if framework_module else ""
        dockerfile = f'''FROM {base}
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /opt/timepilot
COPY sdk /opt/timepilot_sdk
COPY runner.py /opt/timepilot/runner.py
COPY model /model
RUN if [ -s /model/requirements.lock ]; then python -m pip install --no-cache-dir --require-hashes -r /model/requirements.lock; fi
{python_check}{framework_check}WORKDIR /model
'''
        (context / "Dockerfile").write_text(dockerfile, encoding="utf-8")
        _, log = self._run([executable, "build", "--pull", "-t", image_tag, str(context)], timeout=1800)
        _, inspect = self._run([executable, "image", "inspect", "--format", "{{.Id}}", image_tag], timeout=30)
        digest = inspect.strip().splitlines()[-1]
        return {"provider": self.name, "status": "ready", "image_ref": image_tag,
                "image_digest": digest, "build_log": log, "trust_boundary": self.trust_boundary}

    def start_session(self, package_dir: Path, *, device: str = 'cpu', resources: dict | None = None,
                      image_ref: str | None = None, startup_timeout: int = 180) -> PersistentRuntimeSession:
        executable = self._require_cli()
        if not image_ref:
            raise FoundationError('OCI runtime image digest is required for a persistent model instance')
        resources = resources or {}
        memory_mb = int(resources.get('memory_mb', 2048))
        cpu_count = float(resources.get('cpu', 2))
        gpu_count = int(resources.get('gpu_count', 0)) if device == 'cuda' else 0
        cpu_threads = max(1, min(64, int(math.ceil(cpu_count))))
        container_name = f'tp-mh-svc-{uuid.uuid4().hex[:16]}'
        command = [executable, 'run', '--rm', '-i', '--name', container_name,
                   '--network', 'none', '--read-only', '--init', '--cap-drop', 'ALL',
                   '--security-opt', 'no-new-privileges', '--pids-limit', '128',
                   '--memory', f'{max(256, memory_mb)}m', '--memory-swap', f'{max(256, memory_mb)}m',
                   '--cpus', str(max(0.25, cpu_count)), '--user', '65534:65534',
                   '--ulimit', 'nofile=1024:1024', '--shm-size', '64m',
                   '--tmpfs', '/tmp:rw,noexec,nosuid,size=64m']
        if gpu_count:
            device_ids = os.getenv('TIMEPILOT_MODEL_GPU_DEVICE_IDS', '').strip()
            if device_ids:
                ids = [item.strip() for item in device_ids.split(',') if item.strip()]
                if len(ids) != gpu_count or any(not item.isdigit() for item in ids):
                    raise FoundationError('TIMEPILOT_MODEL_GPU_DEVICE_IDS must list exactly gpu_count numeric device IDs')
                command.extend(['--gpus', 'device=' + ','.join(ids)])
            else:
                command.extend(['--gpus', str(gpu_count)])
        for key in ('OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'OPENBLAS_NUM_THREADS',
                    'NUMEXPR_NUM_THREADS', 'NUMBA_NUM_THREADS', 'TF_NUM_INTRAOP_THREADS',
                    'TF_NUM_INTEROP_THREADS', 'VECLIB_MAXIMUM_THREADS', 'TIMEPILOT_MODEL_CPU_THREADS'):
            command.extend(['--env', f'{key}={cpu_threads}'])
        command.extend([image_ref, 'python', '-I', '/opt/timepilot/runner.py',
                        '--package', '/model', '--serve', '--device', device])
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, encoding='utf-8', bufsize=1,
                                   start_new_session=(os.name != 'nt'))
        return PersistentRuntimeSession(process, log_file=BoundedLogBuffer(process.stderr),
                                        startup_timeout=startup_timeout, provider_name=self.name,
                                        trust_boundary=self.trust_boundary, container_name=container_name,
                                        oci_command=executable)

    def predict(self, package_dir: Path, request: dict[str, Any], timeout: int,
                memory_mb: int, image_ref: str, cpu_count: float = 2.0,
                gpu_count: int = 0) -> dict[str, Any]:
        executable = self._require_cli()
        container_name = f"tp-mh-{uuid.uuid4().hex[:16]}"
        with tempfile.TemporaryDirectory(prefix="tp-model-oci-") as tmp:
            root = Path(tmp)
            input_dir, output_dir = root / "input", root / "output"
            input_dir.mkdir(); output_dir.mkdir()
            input_path = input_dir / "request.json"
            input_path.write_text(json.dumps(request, ensure_ascii=False, allow_nan=False), encoding="utf-8")
            try:
                os.chmod(output_dir, 0o777)
                os.chmod(input_dir, 0o755)
                os.chmod(input_path, 0o644)
            except OSError:
                pass
            cpu_threads = max(1, min(64, int(math.ceil(float(cpu_count)))))
            command = [executable, "run", "--rm", "--name", container_name,
                       "--network", "none", "--read-only", "--init",
                       "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                       "--pids-limit", "128", "--memory", f"{max(256, memory_mb)}m",
                       "--memory-swap", f"{max(256, memory_mb)}m",
                       "--cpus", str(max(0.25, cpu_count)), "--user", "65534:65534",
                       "--ulimit", "nofile=1024:1024", "--shm-size", "64m",
                       "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
                       "--mount", f"type=bind,src={input_path},dst=/input/request.json,readonly",
                       "--mount", f"type=bind,src={output_dir},dst=/output"]
            for key in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS",
                        "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS", "TF_NUM_INTRAOP_THREADS",
                        "TF_NUM_INTEROP_THREADS", "VECLIB_MAXIMUM_THREADS", "TIMEPILOT_MODEL_CPU_THREADS"):
                value = "1" if key == "TF_NUM_INTEROP_THREADS" else str(cpu_threads)
                command.extend(["--env", f"{key}={value}"])
            if gpu_count:
                device_ids = os.getenv("TIMEPILOT_MODEL_GPU_DEVICE_IDS", "").strip()
                if device_ids:
                    ids = [item.strip() for item in device_ids.split(",") if item.strip()]
                    if len(ids) != gpu_count or any(not item.isdigit() for item in ids):
                        raise FoundationError("TIMEPILOT_MODEL_GPU_DEVICE_IDS must list exactly gpu_count numeric device IDs")
                    command.extend(["--gpus", "device=" + ",".join(ids)])
                else:
                    command.extend(["--gpus", str(gpu_count)])
            command.extend([image_ref, "python", "-I", "/opt/timepilot/runner.py",
                            "--package", "/model", "--input", "/input/request.json",
                            "--output", "/output/response.json"])
            started = time.perf_counter()
            try:
                _, log = self._run(command, timeout=max(1, timeout))
            except FoundationError:
                try:
                    self._run([executable, "rm", "-f", container_name], timeout=15)
                except FoundationError:
                    pass
                raise
            result_path = output_dir / "response.json"
            if not result_path.is_file():
                raise FoundationError(f"OCI model runner returned no result: {log[-2000:]}")
            if result_path.stat().st_size > 32 * 1024 * 1024:
                raise FoundationError("OCI model runner output exceeds 32 MiB")
            response = json.loads(result_path.read_text(encoding="utf-8"))
            if response.get("status") != "success":
                raise FoundationError(f"Custom model failed: {response.get('error', {}).get('message', 'unknown error')}")
            response["inference_latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
            response["runtime_provider"] = self.name
            response["runtime_trust_boundary"] = self.trust_boundary
            return response
