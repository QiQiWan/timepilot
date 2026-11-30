"""Industrial acceptance tests: fixed oracles and actual TimePilot execution."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from generate_industrial_cases_v0419 import generate, verify


def test_generated_bytes_and_manifest_are_reproducible(tmp_path):
    first, second = tmp_path / 'a', tmp_path / 'b'
    assert generate(first) == generate(second)
    assert (first / 'MANIFEST.json').read_bytes() == (second / 'MANIFEST.json').read_bytes()
    assert verify(first) == verify(second)
    assert sorted(p.name for p in first.iterdir()) == sorted(p.name for p in second.iterdir())


def test_tampering_fails_before_asset_registration(tmp_path):
    generate(tmp_path)
    target = tmp_path / 'quality_batches.csv'
    target.write_bytes(target.read_bytes() + b'\nchanged')
    with pytest.raises(ValueError, match='tampered'):
        verify(tmp_path)


def test_independent_oracle_and_shape(tmp_path):
    manifest = generate(tmp_path)
    oracle = json.loads((tmp_path / 'ORACLE.json').read_text(encoding='utf-8'))
    assert manifest['files']['quality_batches.csv']['row_count'] == oracle['quality_rows'] == 240
    assert manifest['files']['device_panel.csv']['row_count'] == oracle['panel_rows'] == 320
    assert manifest['files']['legacy_reported_series.csv']['row_count'] == oracle['legacy_rows'] == 115
    assert oracle['panel_entities'] == 4
    assert oracle['panel_first_device_expected']['R01_004']['history_mean_7d'] == 101.2
    assert oracle['late_repair']['day_15_visible_count'] == 1
    assert len(manifest['files']) == 9


def test_actual_compiler_train_worker_and_project_http(tmp_path):
    from accept_industrial_workflow_v0419 import run

    inputs = tmp_path / 'inputs'
    generate(inputs)
    report = run(inputs, tmp_path / 'runtime')
    assert report['status'] == 'passed_source_and_real_http'
    assert report['quality']['sample_rows'] == 240
    assert report['multi_source_panel']['sample_rows'] == 320
    assert report['quality']['evaluation'] == 'verified'
    assert report['multi_source_panel']['evaluation'] == 'verified'
    assert report['real_project_api']['source_rows'] == 115
    assert report['real_project_api']['status'] == 'passed_real_http'
    assert 'immature training label blocked' in report['negative_checks']
    assert 'not_executed' in report['native_bi_full_app']
