"""Streaming scale fixture and fail-closed TaskView size tests."""
import csv
import pytest

from timepilot.data_foundation.contracts import FoundationError
from timepilot.data_foundation.task_views import read_verified_csv
from scripts.generate_scale_data import FIELDS, generate, stable_row, verify


def test_fixture_is_deterministic_and_verified(tmp_path):
    manifest = generate(tmp_path, 240)
    first = (tmp_path / manifest['dataset']).read_bytes()
    assert verify(tmp_path, 240)['rows'] == 240
    generate(tmp_path, 240)
    assert (tmp_path / manifest['dataset']).read_bytes() == first
    assert stable_row(239)['device_id'] == 'M47'


def test_short_limit_rejects_before_full_source_scan(tmp_path):
    manifest = generate(tmp_path, 25)
    path = tmp_path / manifest['dataset']
    with pytest.raises(FoundationError, match='TaskView max_rows=20'):
        read_verified_csv(path, expected_columns=list(FIELDS), max_rows=20)
    assert len(read_verified_csv(path, expected_columns=list(FIELDS), max_rows=30)) == 25


def test_a_row_mutation_breaks_independent_verification(tmp_path):
    manifest = generate(tmp_path, 25)
    path = tmp_path / manifest['dataset']
    with path.open('a', encoding='utf-8') as fd:
        fd.write('bad-record\n')
    with pytest.raises(ValueError, match='SHA256'):
        verify(tmp_path, 25)
