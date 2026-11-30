"""Deterministic, bounded-memory industrial CSV scale fixtures.

Use this to measure ingestion and query paths, not to claim model accuracy or to
circumvent the TaskView 20,000-sample compilation limit. All files are synthetic.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

FIELDS = ('sample_id', 'device_id', 'decision_at', 'known_at', 'label_mature_at',
          'temperature_c', 'load_kw', 'produced_units')
START = datetime(2025, 1, 1, tzinfo=timezone.utc)
SCHEMA = 'tp-industrial-scale-1.0'
MAX_ROWS = 1_000_000


def expected_target(index: int) -> int:
    return 100 + index % 53 + 3 * (index % 8)


def stable_row(index: int) -> dict[str, str]:
    moment = START + timedelta(minutes=index)
    t = moment.isoformat().replace('+00:00', 'Z')
    known = (moment - timedelta(minutes=5)).isoformat().replace('+00:00', 'Z')
    mature = (moment + timedelta(hours=2)).isoformat().replace('+00:00', 'Z')
    return {'sample_id': f'S{index:07d}', 'device_id': f'M{index % 64:02d}',
            'decision_at': t, 'known_at': known, 'label_mature_at': mature,
            'temperature_c': f'{18 + (index % 47) * 0.25:.2f}',
            'load_kw': f'{5 + (index % 31) * 0.125:.3f}',
            'produced_units': str(expected_target(index))}


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def generate(out: Path, count: int) -> dict:
    if not 1 <= count <= MAX_ROWS:
        raise ValueError('Supported synthetic scale is 1..1,000,000 records')
    out.mkdir(parents=True, exist_ok=True)
    name = f'device_panel_{count}.csv'
    destination = out / name
    tmp = out / (name + '.partial')
    target_sum = 0
    try:
        with tmp.open('w', newline='', encoding='utf-8') as stream:
            writer = csv.DictWriter(stream, fieldnames=FIELDS, lineterminator='\n')
            writer.writeheader()
            for index in range(count):
                row = stable_row(index)
                writer.writerow(row)
                target_sum += expected_target(index)
        tmp.replace(destination)
    finally:
        tmp.unlink(missing_ok=True)
    result = {
        'schema_version': SCHEMA, 'provenance': 'deterministic synthetic; no physical model accuracy claim',
        'dataset': name, 'rows': count, 'sha256': _sha(destination),
        'columns': list(FIELDS), 'sum_produced_units': target_sum,
        'first': stable_row(0), 'last': stable_row(count - 1),
        'bytes': destination.stat().st_size,
        'taskview_max_rows': 20_000, 'taskview_supported': count <= 20_000,
        'native_duckdb_bi_test_required': True,
    }
    (out / f'ORACLE_{count}.json').write_text(json.dumps(result, sort_keys=True, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return result


def verify(out: Path, count: int) -> dict:
    if not 1 <= count <= MAX_ROWS:
        raise ValueError('Unsupported synthetic row count')
    oracle = json.loads((out / f'ORACLE_{count}.json').read_text(encoding='utf-8'))
    expected_name = f'device_panel_{count}.csv'
    if (oracle.get('schema_version') != SCHEMA or oracle.get('rows') != count
            or oracle.get('dataset') != expected_name or oracle.get('columns') != list(FIELDS)
            or oracle.get('first') != stable_row(0) or oracle.get('last') != stable_row(count - 1)
            or oracle.get('taskview_supported') != (count <= 20_000)):
        raise ValueError('Incompatible scale oracle')
    destination = out / expected_name
    if destination.stat().st_size != oracle.get('bytes'):
        raise ValueError('Synthetic data SHA256/size mismatch')
    if _sha(destination) != oracle['sha256']:
        raise ValueError('Synthetic data SHA256 mismatch')
    total = 0
    group_count = Counter()
    scanned = 0
    with destination.open(newline='', encoding='utf-8') as stream:
        reader = csv.DictReader(stream)
        if tuple(reader.fieldnames or []) != FIELDS:
            raise ValueError('Unexpected source columns')
        for number, row in enumerate(reader):
            if number >= count or row != stable_row(number):
                raise ValueError(f'Unexpected field or row order at {number}')
            scanned += 1
            total += int(row['produced_units'])
            group_count[row['device_id']] += 1
    if scanned != count or total != oracle['sum_produced_units'] or _sha(destination) != oracle['sha256']:
        raise ValueError('Synthetic count or aggregate differs from oracle')
    return {'rows': count, 'sha256': oracle['sha256'], 'sum_produced_units': total,
            'entity_count': len(group_count), 'verified': True,
            'taskview_supported': oracle['taskview_supported']}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--rows', type=int, nargs='+', default=[20_000],
                        help='one or more sizes, up to 1,000,000 each')
    parser.add_argument('--verify-only', action='store_true')
    args = parser.parse_args()
    results = []
    for count in args.rows:
        if not args.verify_only:
            generate(args.out, count)
        results.append(verify(args.out, count))
    print(json.dumps({'status': 'verified', 'results': results}, ensure_ascii=False))


if __name__ == '__main__':
    main()
