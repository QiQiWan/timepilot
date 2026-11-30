"""Reproducible synthetic graph/event/forecast fixtures with independently stated oracle.

Every value is constructed for temporal correctness testing, never for claiming
real-world accuracy.  Byte-identical inputs produce byte-identical checksums.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path


def stamp(day: int) -> str:
    return f'2026-01-{day:02d}T00:00:00+00:00'


def make_csv(path: Path, records: list[dict]) -> dict:
    with path.open('w', encoding='utf-8', newline='') as fp:
        writer = csv.DictWriter(fp, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)
    return {'rows': len(records), 'bytes': path.stat().st_size,
            'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def generate(output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    records = {
        'samples.csv': [
            {'sample_id': f'o{i}', 'device_id': 'd1', 'decision_at': stamp(d),
             'target_at': stamp(t), 'known_at': stamp(d-1),
             'target': i, 'label_mature_at': stamp(16)}
            for i, (d, t) in enumerate(((3, 5), (6, 7), (8, 10), (12, 15)), 1)
        ],
        'graph_edges.csv': [
            {'edge_id': edge, 'source_id': src, 'target_id': dest, 'kind': 'flow',
             'known_at': stamp(known), 'valid_from': stamp(start), 'valid_to': stamp(end)}
            for edge, src, dest, known, start, end in (
                ('e1', 'd1', 'd2', 1, 1, 6), ('e2', 'd1', 'd3', 5, 5, 20),
                ('e3', 'd2', 'd1', 4, 4, 20), ('e4', 'd1', 'd3', 5, 5, 20),
                ('e5', 'd1', 'd4', 9, 7, 20), ('e6', 'd1', 'd5', 1, 1, 2),
            )
        ],
        'planned_events.csv': [
            {'event_id': event, 'device_id': 'd1', 'event_type': 'shutdown',
             'start_at': stamp(start), 'end_at': stamp(end), 'known_at': stamp(known)}
            for event, start, end, known in (('p1', 2, 10, 1), ('p2', 7, 13, 9))
        ],
        'published_forecasts.csv': [
            {'forecast_id': name, 'device_id': 'd1', 'target_at': stamp(target),
             'known_at': stamp(known), 'measure': value}
            for name, target, known, value in (
                ('f1', 5, 1, 10), ('f2', 5, 4, 99), ('f3', 7, 5, 12),
                ('f4', 10, 9, 99), ('f5', 15, 11, 14),
            )
        ],
        'negative_future_actual.csv': [
            {'weather_id': f'a{j}', 'device_id': 'd1', 'valid_at': stamp(t),
             'known_at': stamp(k), 'actual_weather': v}
            for j, (t, k, v) in enumerate(((5, 6, 60), (7, 8, 70)), 1)
        ],
        'negative_graph_wrong_namespace.csv': [
            {'edge_id': 'foreign-1', 'source_id': 'd1', 'target_id': 'd9',
             'entity_namespace': 'another_company', 'known_at': stamp(1),
             'valid_from': stamp(1), 'valid_to': stamp(20)}
        ],
    }
    files = {name: make_csv(output / name, rows) for name, rows in records.items()}
    oracle = {
        'sample_id': ['o1', 'o2', 'o3', 'o4'],
        'out_degree': [1, 1, 1, 2],
        'in_degree': [0, 1, 1, 1],
        'planned_event_active_count': [1, 1, 1, 1],
        'planned_event_overlap_seconds_7d': [86400, 345600, 518400, 864000],
        'published_external_value': [10, 12, None, 14],
        'all_future_publications_excluded': True,
        'duplicate_neighbors_count_once': True,
        'post_hoc_actuals_excluded_from_forecast_features': True,
        'label_mature_at_requires_separate_training_fold_check': True,
        'purpose': 'synthetic correctness oracle, not empirical performance',
    }
    (output / 'ORACLE.json').write_text(json.dumps(oracle, indent=2) + '\n', encoding='utf-8')
    files['ORACLE.json'] = {'bytes': (output/'ORACLE.json').stat().st_size,
        'sha256': hashlib.sha256((output/'ORACLE.json').read_bytes()).hexdigest()}
    manifest = {'schema': 'tp-synthetic-v0413', 'kind': 'synthetic_not_empirical',
                'fixed_seed': 'explicit_oracle_no_randomness', 'files': files,
                'note': 'Temporal labels, forecasts, dynamic graph and deliberate negative data'}
    (output / 'MANIFEST.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(generate(args.out), indent=2))


if __name__ == '__main__':
    main()
