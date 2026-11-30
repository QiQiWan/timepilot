"""Bounded, read-only inspection of a project-authorized immutable CSV asset.

This provides *sample* quality evidence for human review, not approval or a
substitute for the enterprise full-data quality runner. No arbitrary file path,
SQL query, expression or source-row value enters the public API response.
"""
from __future__ import annotations

import csv
import hashlib
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .adapter import inspect_enterprise_contract


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def _valid_type(value: str, field: dict) -> bool:
    if value == '':
        return bool(field.get('nullable', True))
    kind = field['type']
    try:
        if kind == 'int64':
            integer = int(value)
            return str(integer) == value and -(2**63) <= integer < 2**63
        if kind in ('float64', 'decimal'):
            number = Decimal(value)
            return number.is_finite()
        if kind == 'timestamp':
            dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
            return dt.tzinfo is not None
        if kind == 'date':
            date.fromisoformat(value)
            return True
        if kind == 'boolean':
            return value.lower() in ('true', 'false', '0', '1')
        if kind in ('binary', 'list', 'struct'):
            return False  # no reviewed CSV encoding for composite values
        return True
    except (ValueError, InvalidOperation, OverflowError, TypeError):
        return False


def profile_signed_csv(*, path: Path, manifest: dict, contract: dict,
                       asset_id: str, version_id: str,
                       column_map: dict | None = None, max_rows: int = 1000):
    if not 1 <= max_rows <= 5000:
        raise ValueError('Sample row budget must be 1..5000')
    expected = manifest['data_sha256']
    if not re.fullmatch(r'[0-9a-f]{64}', str(expected)):
        raise ValueError('Invalid asset signature')
    if path.is_symlink() or not path.is_file():
        raise ValueError('Source asset is unavailable or a symlink')
    if _sha256(path) != expected:
        raise ValueError('Signed source file hash mismatch before data review')
    mapping = column_map or {}
    source_columns = [f['name'] for f in manifest['columns']]
    preview = inspect_enterprise_contract(contract, asset_id=asset_id,
        version_id=version_id, source_columns=source_columns,
        source_sha256=expected, column_map=mapping)
    lookup = {field['name']: mapping.get(field['name'], field.get('source_field', field['name']))
              for field in contract.get('fields', [])}
    fields = {field['name']: field for field in contract.get('fields', [])}
    stats = {name: {'source_column': col, 'sample_nulls': 0, 'sample_type_errors': 0,
                    'sample_checked': 0}
             for name, col in lookup.items() if col in source_columns}
    primary_cols = [lookup.get(k) for k in contract.get('keys', {}).get('primary_key', [])]
    seen = set()
    duplicate_primary = 0
    invalid_primary = 0
    processed = 0
    truncated = False
    with path.open('r', encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != source_columns or len(reader.fieldnames) != len(set(reader.fieldnames)):
            raise ValueError('Signed source CSV header disagrees with asset manifest')
        for row in reader:
            if None in row:
                raise ValueError('Malformed CSV row with unexpected extra values')
            if processed >= max_rows:
                truncated = True
                break
            processed += 1
            for name, col in lookup.items():
                if name not in stats:
                    continue
                val = row[col]
                stat = stats[name]
                stat['sample_checked'] += 1
                if not val:
                    stat['sample_nulls'] += 1
                if val is None or not _valid_type(val, fields[name]):
                    stat['sample_type_errors'] += 1
            if primary_cols and all(col in row for col in primary_cols):
                key = tuple(row[c] for c in primary_cols)
                if any(v is None or v == '' for v in key):
                    invalid_primary += 1
                elif key in seen:
                    duplicate_primary += 1
                else:
                    seen.add(key)
    if _sha256(path) != expected:
        raise ValueError('Signed source file changed during data review')
    if not truncated and processed != manifest['row_count']:
        raise ValueError('Source row count disagrees with signed manifest')
    concerns = list(preview['issues'])
    if duplicate_primary:
        concerns.append(f'{duplicate_primary} duplicate primary keys within sampled rows')
    if invalid_primary:
        concerns.append(f'{invalid_primary} empty primary keys within sampled rows')
    for name, stat in stats.items():
        if stat['sample_type_errors']:
            concerns.append(f'{name}: {stat["sample_type_errors"]} invalid or missing typed values in sample')
    if truncated:
        concerns.append('Only a bounded sample was reviewed; the remaining source rows have not been checked')
    # Quality *rules* and mapping semantic safety require full protocol review.
    # A sample can never produce a publication approval or a clean PASS receipt.
    return {
        'status': 'blocked' if concerns else 'review_required',
        'review_mode': 'sample_only_read_only_no_approval',
        'sample_rows': processed, 'source_rows': manifest['row_count'],
        'complete_scan': not truncated,
        'sample_limit': max_rows,
        'enterprise_contract_sha256': preview['enterprise_contract_sha256'],
        'standards_profile_sha256': preview['standards_profile_sha256'],
        'source_sha256': expected,
        'fields': stats,
        'sample_duplicate_primary_keys': duplicate_primary,
        'sample_null_primary_keys': invalid_primary,
        'issues': concerns,
        'can_auto_confirm': False,
        'warning': '抽样质量检查用于定位问题，未执行企业全量质量规则、业务审批或跨表校验。'
    }
