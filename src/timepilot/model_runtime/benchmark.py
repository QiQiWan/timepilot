"""Small, reproducible CPU inference benchmark helpers for Model Hub."""
from __future__ import annotations

import math
from typing import Iterable


def percentile(values: Iterable[float], q: float) -> float | None:
    """Return a linearly interpolated percentile for q in [0, 1]."""
    if not 0 <= q <= 1:
        raise ValueError("q must be between 0 and 1")
    ordered = sorted(float(value) for value in values)
    if not ordered:
        return None
    if any(not math.isfinite(value) for value in ordered):
        raise ValueError("benchmark values must be finite")
    position = (len(ordered) - 1) * q
    lower = int(math.floor(position))
    upper = int(math.ceil(position))
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def batch_size(request: dict) -> int:
    """Infer sample count and reject misaligned top-level batch arrays."""
    input_doc = request.get("input")
    if not isinstance(input_doc, dict):
        raise ValueError("benchmark request must contain an input object")
    lengths: dict[str, int] = {}
    index = input_doc.get("index")
    if isinstance(index, list):
        lengths["index"] = len(index)
    features = input_doc.get("features", {})
    if isinstance(features, dict):
        for name, value in features.items():
            if isinstance(value, list):
                lengths[f"features.{name}"] = len(value)
    metadata = input_doc.get("metadata", {})
    if isinstance(metadata, dict):
        for name, value in metadata.items():
            if isinstance(value, list):
                lengths[f"metadata.{name}"] = len(value)
    if len(set(lengths.values())) > 1:
        raise ValueError("batch arrays have inconsistent sample counts: " + repr(lengths))
    if lengths and next(iter(lengths.values())) == 0:
        raise ValueError("benchmark input batch must contain at least one sample")
    return next(iter(lengths.values()), 1)
