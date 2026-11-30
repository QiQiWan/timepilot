"""Real Arrow -> Parquet -> DuckDB numeric parity, optionally signed Perspective.

This gate explicitly reports 'blocked' when native dependencies are absent; it
never uses pandas/CSV substitutes and never certifies a remote target machine.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import importlib
import json
import math
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IDENTIFIER = re.compile(r'[A-Za-z_][A-Za-z0-9_]*\Z')


def _hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def run(csv_source: Path, column: str, *, require_bundle: bool = False) -> dict:
    if not IDENTIFIER.fullmatch(column):
        raise ValueError('Invalid or unsafe numeric column identifier')
    if not csv_source.is_file():
        raise FileNotFoundError(csv_source)
    with csv_source.open(newline='', encoding='utf-8-sig') as stream:
        reader = csv.DictReader(stream)
        if column not in (reader.fieldnames or []) or not reader.fieldnames:
            raise ValueError('Requested numeric field is absent')
        expected_count = 0
        expected_sum = 0.0
        for row in reader:
            if None in row or row[column] in (None, ''):
                raise ValueError('Malformed or blank numeric input')
            value = float(row[column])
            if not math.isfinite(value):
                raise ValueError('Non-finite numeric input')
            expected_count += 1
            expected_sum += value
    receipt = {'schema_version': 'tp-physical-data-gate-1.0', 'status': 'blocked',
               'scope': 'actual Arrow streaming Parquet writer and DuckDB reader on this machine',
               'source_sha256': _hash(csv_source), 'numeric_column': column,
               'csv_rows': expected_count, 'csv_sum': expected_sum,
               'parquet_sha256': None, 'duckdb_rows': None, 'duckdb_sum': None,
               'native_perspective_bundle': 'not_checked', 'reason': None}
    try:
        pa_csv = importlib.import_module('pyarrow.csv')
        pa_parquet = importlib.import_module('pyarrow.parquet')
        duckdb = importlib.import_module('duckdb')
    except ImportError as exc:
        receipt['reason'] = 'Missing native Python dependency: ' + str(exc)
        return receipt
    with tempfile.TemporaryDirectory(prefix='tp-real-parquet-') as tmp:
        parquet_path = Path(tmp) / 'snapshot.parquet'
        reader = pa_csv.open_csv(str(csv_source), read_options=pa_csv.ReadOptions(block_size=1024 * 1024))
        writer = None
        try:
            for batch in reader:
                if writer is None:
                    writer = pa_parquet.ParquetWriter(str(parquet_path), batch.schema)
                writer.write_batch(batch)
        finally:
            if writer is not None:
                writer.close()
        if writer is None:
            raise ValueError('Empty Arrow/Parquet stream')
        receipt['parquet_sha256'] = _hash(parquet_path)
        # Quoted identifiers are safe: identifier must match IDENTIFIER above.
        conn = duckdb.connect(':memory:')
        try:
            sql = f'SELECT count(*), sum(CAST("{column}" AS DOUBLE)) FROM read_parquet(?)'
            found_rows, found_sum = conn.execute(sql, [str(parquet_path)]).fetchone()
        finally:
            conn.close()
        receipt['duckdb_rows'] = found_rows
        receipt['duckdb_sum'] = found_sum
        if (found_rows != expected_count or
                not math.isclose(float(found_sum), expected_sum, rel_tol=1e-11, abs_tol=1e-5)):
            receipt['status'] = 'failed'
            receipt['reason'] = 'DuckDB Parquet result differs from independent CSV aggregate'
            return receipt
    if require_bundle:
        sys.path.insert(0, str(ROOT / 'src'))
        try:
            from timepilot.native_bi_bundle import bundle_status, frontend_matches_bundle
            target = ROOT / 'src/timepilot/static/native-bi'
            bundle = bundle_status(target)
            if not bundle['ready'] or not frontend_matches_bundle(target, ROOT / 'frontend/native-bi'):
                receipt['reason'] = 'Native Perspective JS/WASM bundle absent or signature mismatch'
                receipt['native_perspective_bundle'] = 'blocked'
                return receipt
            receipt['native_perspective_bundle'] = 'signed_present'
        except (ImportError, OSError, KeyError, ValueError) as exc:
            receipt['native_perspective_bundle'] = 'blocked'
            receipt['reason'] = 'Native bundle verification failed: ' + str(exc)
            return receipt
    receipt['status'] = 'passed'
    receipt['reason'] = ''
    return receipt


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--csv', type=Path, required=True)
    parser.add_argument('--column', default='produced_units')
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--require-bundle', action='store_true')
    args = parser.parse_args()
    try:
        result = run(args.csv, args.column, require_bundle=args.require_bundle)
    except (ValueError, FileNotFoundError, OSError, TypeError, RuntimeError) as exc:
        result = {'schema_version': 'tp-physical-data-gate-1.0', 'status': 'failed',
                  'reason': f'{type(exc).__name__}: {exc}'}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'status': result['status'], 'reason': result.get('reason')}, ensure_ascii=False))
    return 0 if result['status'] == 'passed' else 2 if result['status'] == 'blocked' else 1


if __name__ == '__main__':
    raise SystemExit(main())
