"""Actual TaskView compilation agrees with independent synthetic numeric oracle."""
from scripts.generate_scale_data import generate
from scripts.accept_scale_taskview import check_scale_taskview


def test_real_compiler_matches_oracle_and_signed_lineage(tmp_path):
    generate(tmp_path, 100)
    result = check_scale_taskview(tmp_path, 100)
    assert result['status'] == 'passed'
    assert result['rows'] == result['lineage_count'] == 100
    assert len(result['taskview_source_snapshot_sha256']) == 64
