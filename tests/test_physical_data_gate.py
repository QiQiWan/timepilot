"""Native acceptance refuses to claim a pass when Arrow/DuckDB are unavailable."""
from __future__ import annotations

import csv
import importlib.util
import pytest

from scripts.physical_data_gate import run


def test_real_native_data_gate_is_true_or_explicitly_blocked(tmp_path):
    p = tmp_path / 'records.csv'
    with p.open('w', newline='', encoding='utf-8') as out:
        writer = csv.DictWriter(out, fieldnames=['sample_id','produced_units'])
        writer.writeheader()
        writer.writerows([{'sample_id':'A','produced_units':'5'},
                          {'sample_id':'B','produced_units':'7'}])
    check = run(p, 'produced_units')
    assert check['csv_rows'] == 2
    if importlib.util.find_spec('pyarrow') is None or importlib.util.find_spec('duckdb') is None:
        assert check['status'] == 'blocked'
        assert check['parquet_sha256'] is None
    else:
        assert check['status'] == 'passed', check
        assert check['duckdb_rows'] == 2
        assert check['duckdb_sum'] == pytest.approx(12)


def test_disallow_raw_sql_column_expression(tmp_path):
    path = tmp_path/'sample.csv'
    path.write_text('produced_units\n1\n', encoding='utf-8')
    with pytest.raises(ValueError, match='unsafe'):
        run(path, 'produced_units) FROM secrets;--')
