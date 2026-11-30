"""TimePilot regression: an anchor's late-published fields must not leak as X."""
from __future__ import annotations

import pytest
from timepilot.data_foundation.contracts import (
    AssetSemantic, FeatureRule, FieldRule, FoundationError, TaskViewInput,
)
from timepilot.data_foundation.task_views import compile_task_view


def _compile(*, known="2026-01-03T00:00:00Z", observed="2026-01-02T00:00:00Z",
             direct=True, record_mode="observed"):
    cols = ["id", "unit", "obs", "decision", "published", "mature", "y", "sensor"]
    sem = AssetSemantic(
        asset_id="verified", version_id="v1", shapes=["panel"], grain="device decision",
        fields=[FieldRule(source_column=name, status="confirmed",
                          semantic_type="label" if name == "y" else "measurement" if name == "sensor" else "unknown",
                          physical_type="number" if name in ("y", "sensor") else "text") for name in cols],
        primary_key=["id"], entity_key="unit", entity_namespace="machines",
        event_time="obs", known_at="published", label_mature_at="mature",
        time_zone="UTC", availability="known_time", record_mode=record_mode,
        confirmed=True, review_note="Original reporting and publication clocks independently reviewed",
    )
    features = [FeatureRule(name="sensor_x", source_alias="sample", operation="direct", column="sensor")]
    if not direct:
        features = [FeatureRule(name="past_count", source_alias="sample", operation="history_count", lookback_seconds=86400 * 5)]
    spec = TaskViewInput(bundle_id="b" * 24, anchor_alias="sample", anchor_id="id",
                         decision_at="decision", target_column="y", training_cutoff="2026-03-01T00:00:00Z",
                         features=features, confirm=True)
    row = dict(id="r1", unit="M1", obs=observed, decision="2026-01-02T00:00:00Z",
               published=known, mature="2026-01-05T00:00:00Z", y="1", sensor="7")
    return compile_task_view(specification=spec, bundle={"bundle_id":"b" * 24, "relations": []},
        assets={"sample": {"semantic": sem, "data_sha256": "a" * 64}}, rows={"sample": [(1, row)]})


def test_late_published_anchor_direct_x_is_blocked():
    with pytest.raises(FoundationError, match="publication is later"):
        _compile()


def test_past_only_histories_do_not_require_anchor_label_publication_at_decision():
    view = _compile(direct=False)
    assert view["row_count"] == 1
    assert view["rows"][0]["past_count"] is None


def test_observed_after_decision_is_blocked_even_when_predeclared_published():
    with pytest.raises(FoundationError, match="future event"):
        _compile(known="2026-01-01T00:00:00Z", observed="2026-01-04T00:00:00Z")


def test_available_observed_direct_x_is_permitted():
    view = _compile(known="2026-01-01T00:00:00Z")
    assert view["rows"][0]["sensor_x"] == "7"
    assert view["rows"][0]["feature_available_at"] <= view["rows"][0]["decision_at"]
