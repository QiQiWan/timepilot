"""Deterministic industrial acceptance data: static quality, panels and PIT hazards.

The data are synthetic and intended for software tests. No reported model
accuracy from these files constitutes a real-world manufacturing result.
Generation uses only the stdlib, no private data or online services.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

GENERATOR_VERSION = 'tp-industrial-acceptance-1.0'
START = datetime(2025, 1, 1, tzinfo=timezone.utc)


def iso(day: int) -> str:
    return (START + timedelta(days=day)).isoformat().replace('+00:00', 'Z')


def write_csv(path: Path, records: list[dict]) -> dict:
    if not records:
        raise ValueError('Synthetic datasets may not be empty')
    with path.open('w', newline='', encoding='utf-8') as dst:
        writer = csv.DictWriter(dst, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)
    return {'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'row_count': len(records), 'bytes': path.stat().st_size,
            'columns': list(records[0])}


def generate(destination: Path) -> dict:
    """Recreate every fixture byte-for-byte, including the signed manifest."""
    destination.mkdir(parents=True, exist_ok=True)
    static = []
    for idx in range(240):
        device = idx % 6
        temp = 18.0 + (idx * 7 % 37) * 0.4 + device * 0.3
        pressure = 2.0 + (idx * 11 % 19) * 0.13
        signal = temp + 2.7 * pressure
        static.append({'batch_id': f'B{idx + 1:04d}', 'device_id': f'M{device + 1:02d}',
                       'temperature_c': f'{temp:.3f}', 'pressure_bar': f'{pressure:.3f}',
                       'defect': int(signal > 35.0 or (idx % 41 == 0))})

    panel = []
    for day in range(80):
        for device in range(4):
            panel.append({'record_id': f'R{device + 1:02d}_{day + 1:03d}',
                          'device_id': f'M{device + 1:02d}',
                          'observed_at': iso(day), 'known_at': iso(day),
                          'target_at': iso(day + 1), 'label_mature_at': iso(day + 2),
                          'temperature_c': f'{20 + device * 0.5 + (day % 9) * 0.3:.3f}',
                          'produced_units': f'{100 + 2 * device + 0.4 * day + 2 * (day % 7):.3f}'})

    devices = []
    for device in range(4):
        for stage in range(2):
            devices.append({'version_id': f'V{device + 1}_{stage + 1}',
                            'device_id': f'M{device + 1:02d}',
                            'known_at': iso(0 if stage == 0 else 37),
                            'valid_from': iso(0 if stage == 0 else 40),
                            'valid_to': iso(40 if stage == 0 else 85),
                            'rated_capacity': f'{125 + device * 5 + stage * 15:.2f}'})

    events = []
    for device in range(4):
        events.extend([
            {'event_id': f'EV{device + 1}_1', 'device_id': f'M{device + 1:02d}',
             'event_time': iso(10), 'known_at': iso(10), 'kind': 'maintenance'},
            {'event_id': f'EV{device + 1}_2', 'device_id': f'M{device + 1:02d}',
             'event_time': iso(12), 'known_at': iso(20), 'kind': 'maintenance'},
        ])

    # A legacy-compatible series in which the publication clock is explicitly
    # the publication/maturity of the reported target. This is NOT inferred
    # from the separate sensor clock in device_panel.csv.
    legacy = []
    for day in range(115):
        legacy.append({'Time': iso(day), 'device_id': 'LEGACY_M01',
                       'produced_units': f'{95.0 + day * 0.3 + (day % 7) * 0.7:.3f}',
                       'available_at': iso(day + 2),
                       'source_name': 'synthetic_verified_legacy'})

    # Intentional invalid inputs are NEVER auto-approved or published.
    late_target = [dict(row) for row in panel[:16]]
    late_target[0]['label_mature_at'] = iso(100)
    missing_publication = [dict(row) for row in panel[:16]]
    missing_publication[0]['known_at'] = ''
    overlap = [dict(row) for row in devices]
    overlap[1]['valid_from'] = iso(35)

    data = {
        'quality_batches.csv': static,
        'legacy_reported_series.csv': legacy,
        'device_panel.csv': panel,
        'device_dimensions.csv': devices,
        'maintenance_events.csv': events,
        'negative_late_label.csv': late_target,
        'negative_missing_publication.csv': missing_publication,
        'negative_overlapping_dimension.csv': overlap,
    }
    files = {name: write_csv(destination / name, rows) for name, rows in data.items()}
    oracle = {
        'purpose': 'independent software correctness checks; synthetic observations only',
        'quality_rows': 240,
        'quality_group_count': 6,
        'quality_positive': sum(int(row['defect']) for row in static),
        'panel_rows': 320,
        'legacy_rows': 115,
        'panel_entities': 4,
        'panel_first_device_expected': {
            'R01_001': {'produced_units': 100.0, 'history_mean_7d': None},
            'R01_002': {'produced_units': 102.4, 'history_mean_7d': None},
            'R01_003': {'produced_units': 104.8, 'history_mean_7d': 100.0},
            'R01_004': {'produced_units': 107.2, 'history_mean_7d': 101.2},
        },
        'dimension_capacity': {'M01_day39': 125.0, 'M01_day40': 140.0},
        'late_repair': {'day_15_visible_count': 1, 'day_21_visible_count': 2},
        'negative_tests': [
            'late label must not leak into history or training',
            'unknown publication time must fail closed',
            'overlapping active dimensions must not multiply samples',
        ],
    }
    oracle_path = destination / 'ORACLE.json'
    oracle_path.write_text(json.dumps(oracle, ensure_ascii=False, indent=2, sort_keys=True) + '\n',
                           encoding='utf-8')
    files['ORACLE.json'] = {'sha256': hashlib.sha256(oracle_path.read_bytes()).hexdigest(),
                            'bytes': oracle_path.stat().st_size}
    manifest = {'schema_version': GENERATOR_VERSION, 'seed': 'explicit formulas; no randomness',
                'time_zone': 'UTC', 'provenance': 'synthetic', 'files': files,
                'warning': 'Synthetic demonstration data; not measured production performance'}
    (destination / 'MANIFEST.json').write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + '\n', encoding='utf-8')
    return manifest


def verify(destination: Path) -> dict:
    manifest = json.loads((destination / 'MANIFEST.json').read_text(encoding='utf-8'))
    if manifest['schema_version'] != GENERATOR_VERSION:
        raise ValueError('Incompatible synthetic acceptance schema')
    for name, entry in manifest['files'].items():
        path = destination / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != entry['sha256']:
            raise ValueError(f'Synthetic input missing or tampered: {name}')
        if name.endswith('.csv'):
            with path.open(newline='', encoding='utf-8') as stream:
                reader = csv.DictReader(stream)
                if reader.fieldnames != entry['columns'] or sum(1 for _ in reader) != entry['row_count']:
                    raise ValueError(f'Synthetic row count/schema changed: {name}')
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    generated = generate(args.out)
    verify(args.out)
    print(json.dumps({'status': 'verified', 'files': len(generated['files']),
                      'destination': str(args.out)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
