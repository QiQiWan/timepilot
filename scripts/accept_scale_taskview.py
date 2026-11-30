"""Real 20k TaskView compiler check using signed deterministic industrial CSV.

No database API, model training, DuckDB or Perspective is implied by this check.
Those are independent release gates and must be reported separately.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / 'scripts'))

from generate_scale_data import FIELDS, verify, stable_row
from timepilot.data_foundation.contracts import AssetSemantic, FeatureRule, FieldRule, TaskViewInput
from timepilot.data_foundation.task_views import compile_task_view, read_verified_csv


def check_scale_taskview(directory: Path, rows: int = 20_000) -> dict:
    oracle = verify(directory, rows)
    source = directory / f'device_panel_{rows}.csv'
    start = time.monotonic()
    data = read_verified_csv(source, expected_columns=list(FIELDS), max_rows=20_000)
    semantic_types = {"sample_id":"identifier","device_id":"identifier",
                      "decision_at":"time","known_at":"time","label_mature_at":"time",
                      "temperature_c":"measurement","load_kw":"measurement","produced_units":"label"}
    fields = [FieldRule(source_column=c, semantic_type=semantic_types[c], status='confirmed',
                        physical_type='float' if c in ('temperature_c', 'load_kw') else 'integer'
                        if c == 'produced_units' else 'text') for c in FIELDS]
    semantic = AssetSemantic(asset_id='scale_synthetic',version_id='v1',shapes=['panel'],
                             grain='one minute factory decision per source row',fields=fields,
                             primary_key=['sample_id'],entity_key='device_id',
                             entity_namespace='synthetic_factory',event_time='decision_at',
                             known_at='known_at',label_mature_at='label_mature_at',
                             time_zone='UTC',availability='known_time',record_mode='observed',
                             confirmed=True,review_note='Test fixture clocks and columns verified against deterministic generator')
    specification = TaskViewInput(bundle_id='b'*24,anchor_alias='source',anchor_id='sample_id',
                                  decision_at='decision_at',target_column='produced_units',
                                  training_cutoff='2026-01-01T00:00:00Z',max_rows=20_000,
                                  features=[FeatureRule(name='temperature_x',source_alias='source',
                                                        operation='direct',column='temperature_c'),
                                            FeatureRule(name='load_x',source_alias='source',
                                                        operation='direct',column='load_kw')])
    snapshot = compile_task_view(specification=specification,
        bundle={'bundle_id':'b'*24,'relations':[]},
        assets={'source':{'semantic':semantic,'data_sha256':oracle['sha256']}},
        rows={'source':data})
    actual_sum = sum(int(item['target']) for item in snapshot['rows'])
    if snapshot['row_count'] != rows or actual_sum != oracle['sum_produced_units']:
        raise AssertionError('Compiled TaskView row count / target aggregate does not match independent oracle')
    if not all(item['feature_available_at'] <= item['decision_at'] for item in snapshot['rows']):
        raise AssertionError('Compiled direct feature contains a future availability timestamp')
    for item in snapshot['rows']:
        expected = stable_row(int(item['source_row']) - 1)
        if (float(item['target']) != float(expected['produced_units'])
                or float(item['temperature_x']) != float(expected['temperature_c'])
                or float(item['load_x']) != float(expected['load_kw'])
                or item['entity_id'] != expected['device_id']):
            raise AssertionError('Compiled feature/target/entity differs from per-row oracle')
    if len({row['sample_id'] for row in snapshot['rows']}) != rows or len(snapshot['lineage']) != rows:
        raise AssertionError('TaskView sample identity or lineage coverage mismatch')
    return {'status':'passed','schema_version':'tp-scale-compiler-check-1.0',
            'source_sha256':oracle['sha256'], 'rows':rows,
            'target_sum':actual_sum, 'lineage_count':len(snapshot['lineage']),
            'sample_id_count':rows,
            'taskview_source_snapshot_sha256':snapshot['source_snapshot_sha256'],
            'compiler_seconds':round(time.monotonic()-start,3),
            'scope':'20k in-memory signed TaskView compiler only; no model or native BI'}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--input',type=Path,required=True)
    parser.add_argument('--rows',type=int,default=20_000)
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    try:
        outcome=check_scale_taskview(args.input,args.rows)
    except (ValueError,AssertionError,FileNotFoundError) as exc:
        outcome={'status':'failed', 'error':f'{type(exc).__name__}: {exc}'}
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(outcome,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'status':outcome['status'],'rows':outcome.get('rows')},ensure_ascii=False))
    return 0 if outcome['status']=='passed' else 1


if __name__=='__main__':
    raise SystemExit(main())
