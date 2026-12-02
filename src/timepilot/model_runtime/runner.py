"""Subprocess entrypoint for a TimePilot Python adapter.

The one-shot mode is retained for compatibility. ``--serve`` loads the model
once and then handles newline-delimited JSON requests until shutdown/EOF. User
code stdout is redirected to stderr so the stdout stream remains a protocol.
This process is not a security boundary; production execution uses OCI.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib.util
import json
import sys
import traceback
sys.dont_write_bytecode = True
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

import yaml

for _sdk_path in (str(Path(__file__).resolve().parents[2]), "/opt/timepilot_sdk"):
    if _sdk_path not in sys.path:
        sys.path.insert(0, _sdk_path)


def _jsonable(value: Any) -> Any:
    if is_dataclass(value):
        return _jsonable(asdict(value))
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, "detach") and hasattr(value, "cpu"):
        return _jsonable(value.detach().cpu().tolist())
    if hasattr(value, "tolist"):
        return _jsonable(value.tolist())
    raise TypeError(f"Unsupported prediction output type: {type(value).__name__}")


def _load_class(package: Path, entrypoint: str):
    relative, symbol = entrypoint.split(":", 1)
    source = (package / relative).resolve()
    if package.resolve() not in source.parents:
        raise ValueError("Model entrypoint escapes package root")
    if not source.is_file():
        raise FileNotFoundError(f"Model entrypoint not found: {relative}")
    for path in (str(package.resolve()), str(source.parent.resolve()), "/opt/timepilot_sdk", "/opt/timepilot"):
        if path not in sys.path:
            sys.path.insert(0, path)
    module_name = "timepilot_custom_model"
    spec = importlib.util.spec_from_file_location(module_name, source)
    if spec is None or spec.loader is None:
        raise ImportError("Cannot load model entrypoint")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    model_class = getattr(module, symbol, None)
    if not isinstance(model_class, type):
        raise TypeError(f"Entrypoint {symbol!r} is not a class")
    return model_class


class LoadedAdapter:
    """One loaded model instance; reused across requests in serve mode."""

    def __init__(self, package: Path, device: str):
        from timepilot_model_sdk import ModelContext
        manifest = yaml.safe_load((package / "manifest.yaml").read_text(encoding="utf-8"))
        implementation = manifest["spec"]["implementation"]
        if implementation.get("type") != "python_adapter":
            raise ValueError("This runner currently executes python_adapter packages only")
        model_class = _load_class(package, implementation["entrypoint"])
        self.model = model_class()
        metadata = manifest["metadata"]
        spec = manifest["spec"]
        runtime = spec.get("runtime", {})
        self.context = ModelContext(
            model_id=str(metadata["name"]),
            model_version=str(metadata["version"]),
            artifact_dir=package / str(spec.get("artifacts", {}).get("directory", "artifacts")),
            device=device,
            config=dict(runtime.get("config", {})),
        )
        self.device = device
        self.closed = False
        self.model.load(self.context)
        self._health = self.health()
        if isinstance(self._health, dict) and self._health.get("ready") is False:
            raise RuntimeError("Model health check reported not ready")
        if self._health is False:
            raise RuntimeError("Model health check reported not ready")

    def health(self) -> dict:
        result = self.model.health()
        if result is False:
            return {"ready": False}
        if isinstance(result, dict):
            return _jsonable(result)
        return {"ready": True}

    def predict(self, request: dict[str, Any]) -> dict:
        from timepilot_model_sdk import ModelBatch, PredictionContext, PredictionOutput
        device = str(request.get("device", self.device))
        if device != self.device:
            raise ValueError(f"Runtime instance device is {self.device}, request asked for {device}")
        raw_input = request["input"]
        batch = ModelBatch(
            features=dict(raw_input.get("features", {})),
            index=list(raw_input.get("index", [])),
            schema=dict(raw_input.get("schema", {})),
            metadata=dict(raw_input.get("metadata", {})),
        )
        context = PredictionContext(
            request_id=str(request.get("request_id", "")),
            model_id=self.context.model_id,
            model_version=self.context.model_version,
            device=device,
            parameters=dict(request.get("parameters", {})),
            metadata=dict(raw_input.get("metadata", {})),
        )
        result = self.model.predict(batch, context)
        if asyncio.iscoroutine(result) or hasattr(result, "__await__"):
            raise TypeError("Async predict is not supported by this adapter protocol")
        if isinstance(result, PredictionOutput):
            output = {"predictions": _jsonable(result.predictions), "metadata": _jsonable(result.metadata)}
        elif isinstance(result, dict):
            output = _jsonable(result)
        else:
            output = {"predictions": _jsonable(result), "metadata": {}}
        return {"output": output, "health": self.health()}

    def close(self):
        if not self.closed:
            self.closed = True
            try:
                self.model.close()
            except Exception:
                pass


def _configure_cpu_threads(package: Path | None = None) -> int:
    """Apply the model manifest CPU budget to common numerical runtimes."""
    import os
    try:
        threads = int(os.getenv("TIMEPILOT_MODEL_CPU_THREADS", "1"))
    except ValueError:
        threads = 1
    threads = max(1, min(64, threads))
    for key in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS",
                "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "NUMBA_NUM_THREADS",
                "TF_NUM_INTRAOP_THREADS"):
        os.environ[key] = str(threads)
    os.environ["TF_NUM_INTEROP_THREADS"] = "1"
    framework = ""
    if package is not None:
        manifest = yaml.safe_load((package / "manifest.yaml").read_text(encoding="utf-8"))
        framework = str(manifest.get("spec", {}).get("runtime", {}).get("framework", "")).lower()
    if framework in {"torch", "pytorch", "pytorch-cpu", "pytorch-cuda"}:
        try:
            import torch
            torch.set_num_threads(threads)
            try:
                torch.set_num_interop_threads(1)
            except RuntimeError:
                # PyTorch only permits setting inter-op threads before parallel work.
                pass
        except ImportError as exc:
            raise RuntimeError("Model manifest declares PyTorch but torch is unavailable") from exc
    return threads


def execute(package: Path, request: dict[str, Any]) -> dict[str, Any]:
    _configure_cpu_threads(package)
    loaded = None
    try:
        loaded = LoadedAdapter(package, str(request.get("device", "cpu")))
        return loaded.predict(request)
    finally:
        if loaded is not None:
            loaded.close()


def serve(package: Path, device: str) -> int:
    _configure_cpu_threads(package)
    loaded = None
    output = sys.stdout
    try:
        # Model code may print during import/load/predict; keep stdout protocol-only.
        with contextlib.redirect_stdout(sys.stderr):
            loaded = LoadedAdapter(package, device)
        ready_line = json.dumps({"type": "ready", "status": "ready", "health": loaded._health}, allow_nan=False)
        output.write(ready_line + "\n")
        output.flush()
        for line in sys.stdin:
            if not line.strip():
                continue
            request_id = None
            try:
                envelope = json.loads(line)
                request_id = str(envelope.get("id", ""))
                op = envelope.get("op", "predict")
                if op == "shutdown":
                    break
                if op == "health":
                    with contextlib.redirect_stdout(sys.stderr):
                        health = loaded.health()
                    response = {"id": request_id, "status": "success", "health": health}
                elif op == "predict":
                    with contextlib.redirect_stdout(sys.stderr):
                        result = loaded.predict(envelope["request"])
                    response = {"id": request_id, "status": "success", **result}
                else:
                    raise ValueError("Unknown runtime operation")
            except Exception as exc:
                response = {"id": request_id, "status": "failed",
                            "error": {"type": type(exc).__name__, "message": str(exc)[:2000]}}
            response_line = json.dumps(response, ensure_ascii=False, allow_nan=False)
            if len(response_line.encode('utf-8')) > 32 * 1024 * 1024:
                response_line = json.dumps({"id": request_id, "status": "failed",
                    "error": {"type": "OutputLimitExceeded", "message": "Model output exceeds 32 MiB"}})
            output.write(response_line + "\n")
            output.flush()
        return 0
    except Exception as exc:
        output.write(json.dumps({"type": "startup_error", "status": "failed",
                                 "error": {"type": type(exc).__name__, "message": str(exc)[:2000]}},
                                ensure_ascii=False, allow_nan=False) + "\n")
        output.flush()
        return 1
    finally:
        if loaded is not None:
            with contextlib.redirect_stdout(sys.stderr):
                loaded.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--package", required=True)
    parser.add_argument("--input")
    parser.add_argument("--output")
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    args = parser.parse_args()
    package = Path(args.package).resolve()
    if args.serve:
        return serve(package, args.device)
    if not args.input or not args.output:
        parser.error("--input and --output are required unless --serve is used")
    output_path = Path(args.output)
    try:
        request = json.loads(Path(args.input).read_text(encoding="utf-8"))
        with contextlib.redirect_stdout(sys.stderr):
            result = execute(package, request)
        response = {"status": "success", **result}
        output_path.write_text(json.dumps(response, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        return 0
    except Exception as exc:
        response = {"status": "failed", "error": {"type": type(exc).__name__, "message": str(exc)[:2000]},
                    "traceback": traceback.format_exc(limit=12)[-12000:]}
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(response, ensure_ascii=False), encoding="utf-8")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
