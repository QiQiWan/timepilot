"""Small, stable SDK contract for TimePilot custom model adapters.

The SDK deliberately contains data containers only. It does not expose host
services, credentials, database handles, or privileged platform operations.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ModelContext:
    model_id: str
    model_version: str
    artifact_dir: Path
    device: str = "cpu"
    config: dict[str, Any] = field(default_factory=dict)

    def artifact(self, relative_path: str) -> Path:
        path = (self.artifact_dir / relative_path).resolve()
        root = self.artifact_dir.resolve()
        if path != root and root not in path.parents:
            raise ValueError("Artifact path escapes the model artifact directory")
        return path


@dataclass(frozen=True)
class ModelBatch:
    features: dict[str, Any]
    index: list[Any] = field(default_factory=list)
    schema: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    def __getitem__(self, key: str) -> Any:
        return self.features[key]


@dataclass(frozen=True)
class PredictionContext:
    request_id: str
    model_id: str
    model_version: str
    device: str = "cpu"
    parameters: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PredictionOutput:
    predictions: Any
    metadata: dict[str, Any] = field(default_factory=dict)


__all__ = ["ModelContext", "ModelBatch", "PredictionContext", "PredictionOutput"]
