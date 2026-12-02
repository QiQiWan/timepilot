# PyTorch MLP model package

This package demonstrates a CPU-capable PyTorch `state_dict` model and a custom
Python adapter. The adapter loads the weight file with `weights_only=True` and
returns one numeric prediction per input row.

Input example: `benchmark-request.json`.

For a reproducible OCI build, administrators should set
`TIMEPILOT_MODEL_BASE_IMAGE` to an approved, immutable image digest containing
Python 3.12 and the required CPU PyTorch version. GPU allocation is disabled in
the current CPU-first Model Hub release.

After importing this package into a project, use the returned `model_id` and
run `scripts/benchmark_model_cpu.py` with the example request to measure cold
start, warm inference latency, end-to-end task latency, throughput and local
runtime process memory.
