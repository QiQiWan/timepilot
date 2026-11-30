"""Independent byte signatures and frozen temporal oracle for v0.41.3 fixture."""
import csv
import hashlib
import json
from scripts.generate_data_foundation_cases_v0413 import generate


def test_synthetic_oracle_reproducible_with_negative_cases(tmp_path):
    folder = tmp_path / 'fixtures'
    manifest = generate(folder)
    first = (folder / 'MANIFEST.json').read_bytes()
    assert first == (folder / 'MANIFEST.json').read_bytes()
    assert generate(folder) == manifest
    assert (folder / 'MANIFEST.json').read_bytes() == first
    for filename, data in manifest['files'].items():
        content = (folder / filename).read_bytes()
        assert data['sha256'] == hashlib.sha256(content).hexdigest()
    oracle = json.loads((folder / 'ORACLE.json').read_text())
    assert oracle['out_degree'] == [1, 1, 1, 2]
    assert oracle['published_external_value'] == [10, 12, None, 14]
    with (folder / 'negative_future_actual.csv').open(newline='', encoding='utf-8') as stream:
        negatives = list(csv.DictReader(stream))
    assert all(row['known_at'] > row['valid_at'] for row in negatives)
    assert manifest['kind'] == 'synthetic_not_empirical'
