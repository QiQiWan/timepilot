#!/usr/bin/env python3
"""Benchmark an already registered Model Hub package through the CPU job path.

Example:
  python scripts/benchmark_model_cpu.py --home ./runtime --project-id demo \
    --model-id sales-forecast --version 1.0.0 --input benchmark-request.json

The runtime provider must be configured before running this command. For local
trusted development use TIMEPILOT_MODEL_RUNTIME=local-dev and
TIMEPILOT_MODEL_RUNTIME_ALLOW_UNSAFE=1. Production should use the configured OCI
provider. This command does not start an embedded worker thread.
"""
from __future__ import annotations

import argparse
import copy
import json
import platform
import statistics
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from timepilot.api import create_app
from timepilot.data_foundation.model_hub import ModelHub
from timepilot.model_runtime.benchmark import batch_size, percentile


def _process_stats(pid: int | None) -> tuple[int | None, float | None]:
    if not pid:
        return None, None
    try:
        import psutil
        process = psutil.Process(pid)
        memory = int(process.memory_info().rss)
        cpu = process.cpu_times()
        return memory, float(cpu.user + cpu.system)
    except Exception:
        return None, None


def _run_one(jobs, project_id: str, model_id: str, version: str, base_request: dict,
             timeout_seconds: float) -> dict:
    request = copy.deepcopy(base_request)
    request["device"] = "cpu"
    request["request_id"] = "cpu-benchmark-" + uuid.uuid4().hex
    submitted = jobs.submit(project_id, model_id, version, request)
    started = time.perf_counter()
    deadline = started + timeout_seconds
    while True:
        jobs.work_once()
        current = jobs.get(project_id, submitted["job_id"])
        if current["status"] == "succeeded":
            wall_ms = (time.perf_counter() - started) * 1000
            result = current.get("result") or {}
            return {
                "job_id": current["job_id"],
                "wall_ms": round(wall_ms, 3),
                "inference_latency_ms": float(result.get("inference_latency_ms") or wall_ms),
                "run_id": result.get("run_id"),
                "output_sha256": result.get("output_sha256"),
            }
        if current["status"] in ("failed", "cancelled"):
            raise RuntimeError(f"Benchmark inference {current['status']}: {current.get('error')}")
        if time.perf_counter() >= deadline:
            raise TimeoutError(f"Benchmark inference did not finish within {timeout_seconds:g} seconds")
        time.sleep(0.02)


def run_benchmark(args) -> dict:
    request = json.loads(args.input.read_text(encoding="utf-8"))
    if not isinstance(request, dict):
        raise ValueError("input JSON root must be an object")
    request["device"] = "cpu"
    rows = batch_size(request)
    if args.warmup < 0 or args.iterations < 1 or args.timeout <= 0:
        raise ValueError("warmup must be >= 0, iterations >= 1 and timeout > 0")

    app = create_app(home=args.home, embedded_worker=False)
    jobs = app.state.model_inference_jobs
    service = app.state.data_foundation
    hub = ModelHub(service)
    started_build = time.perf_counter()
    build = hub.build(args.project_id, args.model_id, args.version)
    build_ms = (time.perf_counter() - started_build) * 1000
    if build.get("status") != "ready":
        raise RuntimeError("Model runtime build did not reach ready state")
    version_doc = hub.get_version(args.project_id, args.model_id, args.version)

    warmup_runs = []
    measured_runs = []
    cold_start_wall_ms = None
    peak_rss = None
    cpu_before = None
    cpu_after = None
    runtime_pid = None
    try:
        for index in range(args.warmup):
            sample = _run_one(jobs, args.project_id, args.model_id, args.version, request, args.timeout)
            warmup_runs.append(sample)
            if index == 0:
                cold_start_wall_ms = sample["wall_ms"]
        instances = hub.list_runtime_instances(args.project_id, limit=100).get("items", [])
        matching = [item for item in instances if item.get("model_id") == args.model_id
                    and item.get("version") == args.version and item.get("status") == "ready"]
        if matching and matching[-1].get("provider") == "local-dev":
            runtime_pid = matching[-1].get("pid")
            peak_rss, cpu_before = _process_stats(runtime_pid)
        measured_started = time.perf_counter()
        for _ in range(args.iterations):
            sample = _run_one(jobs, args.project_id, args.model_id, args.version, request, args.timeout)
            measured_runs.append(sample)
            memory, cpu_now = _process_stats(runtime_pid)
            if memory is not None:
                peak_rss = max(peak_rss or 0, memory)
            if cpu_now is not None:
                cpu_after = cpu_now
        measured_wall_ms = (time.perf_counter() - measured_started) * 1000
    finally:
        jobs.close()

    if args.warmup == 0 and measured_runs:
        cold_start_wall_ms = measured_runs[0]["wall_ms"]
    latencies = [item["inference_latency_ms"] for item in measured_runs]
    wall_latencies = [item["wall_ms"] for item in measured_runs]
    inference_seconds = sum(latencies) / 1000
    wall_seconds = measured_wall_ms / 1000
    report = {
        "format": "timepilot-model-cpu-benchmark-v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "model": {"model_id": args.model_id, "version": args.version,
                  "package_sha256": version_doc.get("package_sha256")},
        "runtime": {"provider": build.get("provider"), "device": "cpu",
                    "python": platform.python_version(), "platform": platform.platform(),
                    "logical_cpu_count": __import__("os").cpu_count()},
        "workload": {"batch_rows": rows, "warmup_iterations": args.warmup,
                     "measured_iterations": args.iterations},
        "timing": {
            "build_ms": round(build_ms, 3),
            "cold_start_wall_ms": cold_start_wall_ms,
            "warm_inference_latency_ms": {
                "min": round(min(latencies), 3),
                "mean": round(statistics.mean(latencies), 3),
                "p50": round(percentile(latencies, 0.50), 3),
                "p95": round(percentile(latencies, 0.95), 3),
                "p99": round(percentile(latencies, 0.99), 3),
                "max": round(max(latencies), 3),
            },
            "end_to_end_wall_ms": {
                "mean": round(statistics.mean(wall_latencies), 3),
                "p50": round(percentile(wall_latencies, 0.50), 3),
                "p95": round(percentile(wall_latencies, 0.95), 3),
            },
            "inference_rows_per_second": round(rows * len(measured_runs) / inference_seconds, 3)
                if inference_seconds > 0 else None,
            "end_to_end_rows_per_second": round(rows * len(measured_runs) / wall_seconds, 3)
                if wall_seconds > 0 else None,
            "runtime_process_cpu_seconds": round(max(0.0, cpu_after - cpu_before), 6)
                if cpu_before is not None and cpu_after is not None else None,
            "runtime_process_peak_rss_bytes": peak_rss,
        },
        "warmup_runs": warmup_runs,
        "measured_runs": measured_runs,
        "notes": [
            "CPU-only benchmark; GPU scheduling is intentionally disabled in this release.",
            "inference_latency_ms measures the persistent runtime request round-trip.",
            "end_to_end_wall_ms includes job queue and worker execution overhead.",
            "runtime process RSS/CPU metrics are collected only when psutil can inspect a local-dev child process.",
        ],
    }
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark a TimePilot Model Hub version on CPU")
    parser.add_argument("--home", type=Path, default=None)
    parser.add_argument("--project-id", required=True)
    parser.add_argument("--model-id", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--input", type=Path, required=True, help="JSON inference request containing input.features")
    parser.add_argument("--warmup", type=int, default=2)
    parser.add_argument("--iterations", type=int, default=10)
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument("--output", type=Path, default=Path("model_cpu_benchmark.json"))
    args = parser.parse_args()
    report = run_benchmark(args)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(args.output), "model": report["model"],
                      "timing": report["timing"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
