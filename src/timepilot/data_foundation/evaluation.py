"""v0.41.5: verify same-fold model evidence against immutable TaskView anchors.

The comparison is computed from REAL validation predictions. It never fits,
changes approved tasks, generates a training label, or silently drops samples.
Only aggregated paired losses and bounded validation rows leave this function.
"""
from __future__ import annotations

import csv
import math
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from .contracts import FoundationError, content_sha
from timepilot.model_task_spec import canonical_sha
from timepilot.model_prediction_assets import FIELDS

MODELS = ('baseline', 'linear', 'forest')
MAX_VIEW_ROWS = 20_000
MAX_VALIDATION_ROWS = 60_000


def _valid_clock(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            raise ValueError('missing timezone')
        return parsed
    except (ValueError, TypeError) as exc:
        raise FoundationError('Validation row contains an invalid or timezone-naive decision time') from exc


def _finite_number(value, name):
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise FoundationError(f'Validation evidence has invalid {name}') from exc
    if not math.isfinite(result):
        raise FoundationError(f'Validation evidence has nonfinite {name}')
    return result


def _index(value, name):
    if not str(value).isdigit():
        raise FoundationError(f'Validation evidence has invalid {name}')
    return int(value)


def _round(value):
    return round(float(value), 8)


def compile_evaluation(*, view: dict, view_path: Path, run: dict, task: dict,
                       prediction_path: Path, prediction_asset: dict,
                       offset: int = 0, limit: int = 12, sample_id: str | None = None):
    """Reconcile signed outputs; raise on any incomplete/shifted comparison.

    Each (validation fold, sample_id) must have *one* prediction per model.
    The training-fold membership remains evidenced by the original run's
    train_index_sha256, not inferred from validation predictions.
    """
    if not 0 <= offset <= MAX_VALIDATION_ROWS or not 1 <= limit <= 50:
        raise FoundationError('Evaluation pagination must use offset 0..60000 and limit 1..50')
    if sample_id is not None and (len(sample_id) != 32 or any(c not in '0123456789abcdef' for c in sample_id)):
        raise FoundationError('Invalid evaluation sample_id')
    result = run.get('result')
    if (run.get('state') != 'succeeded' or run.get('effective_state') != 'succeeded'
            or not result or not prediction_asset):
        raise FoundationError('Only a verified, current, successful run can be evaluated')
    expected_source = view['data_sha256']
    if (run['source_sha256'] != expected_source or result['source_sha256'] != expected_source
            or task['spec']['asset_id'] != 'dfv_' + view['view_id']
            or result['spec_sha256'] != run['spec_sha256']
            or prediction_asset['source_sha256'] != expected_source
            or prediction_asset['result_sha256'] != run['result_sha256']):
        raise FoundationError('Evaluation source, task and run are not the same signed snapshot')
    if result.get('task_kind') not in ('tabular_regression', 'tabular_classification'):
        raise FoundationError('Comparison is only implemented for tabular adapters')
    classification = result['task_kind'] == 'tabular_classification'
    with (view_path / 'data.csv').open(newline='', encoding='utf-8') as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != view['columns']:
            raise FoundationError('Signed TaskView column order changed')
        samples = list(reader)
    if len(samples) != view['row_count'] or len(samples) > MAX_VIEW_ROWS:
        raise FoundationError('TaskView size does not match the signed model source')
    ids = [record.get('sample_id', '') for record in samples]
    if (len(set(ids)) != len(ids) or any(len(value) != 32 or
            any(ch not in '0123456789abcdef' for ch in value) for value in ids)):
        raise FoundationError('TaskView sample anchors are duplicated or invalid')
    if sample_id is not None and sample_id not in set(ids):
        raise KeyError('Sample not found in signed TaskView')
    anchor_evidence = result.get('sample_anchor_evidence')
    if anchor_evidence is not None and (
            anchor_evidence.get('sample_ids_sha256') != canonical_sha(ids) or
            anchor_evidence.get('count') != len(ids) or
            anchor_evidence.get('source_sha256') != expected_source):
        raise FoundationError('Run SampleAnchor signature disagrees with signed TaskView')
    positive = set(task['spec']['target']['positive_values']) if classification else set()
    negative = set(task['spec']['target']['negative_values']) if classification else set()
    if classification and (not positive or not negative or positive & negative):
        raise FoundationError('Current classification mapping is not approved')

    folds = result.get('folds') or []
    if not folds or len(folds) > 24 or [f['fold'] for f in folds] != list(range(1, len(folds) + 1)):
        raise FoundationError('Incomplete or unordered persisted validation folds')
    signed_protocol = {'source_sha256':expected_source,
        'spec_sha256':run['spec_sha256'],
        'split_kind':task['spec']['validation']['kind'],
        'folds':[{'train_index_sha256':f['train_index_sha256'],
                  'validation_index_sha256':f['validation_index_sha256']} for f in folds],
        'budget_sha256':canonical_sha(result['budget']),'seed':42}
    if result.get('comparison_protocol',{}).get('protocol_sha256') != canonical_sha(signed_protocol):
        raise FoundationError('Model comparison protocol signature mismatch')
    groups = defaultdict(list)
    with Path(prediction_path).open(newline='', encoding='utf-8') as stream:
        reader = csv.DictReader(stream)
        if tuple(reader.fieldnames or ()) != FIELDS:
            raise FoundationError('Validation prediction format changed')
        count = 0
        for item in reader:
            count += 1
            if count > MAX_VALIDATION_ROWS:
                raise FoundationError('Too many validation prediction rows')
            model = item['model']
            fold = _index(item['fold'], 'fold')
            pos = _index(item['source_row_index'], 'source_row_index')
            if model not in MODELS or not 1 <= fold <= len(folds) or pos >= len(samples):
                raise FoundationError('Unknown model/fold or out-of-range validation source row')
            original = samples[pos]
            expected_row_hash = canonical_sha({'source_sha256': expected_source, 'row_position': pos})
            if item['source_row_sha256'] != expected_row_hash:
                raise FoundationError('Prediction row is not linked to its signed source row')
            if view.get('anchor_kind') == 'row_independent':
                if item['decision_time_utc'] or original['decision_at']:
                    raise FoundationError('Independent-row evaluation must not invent a decision time')
            elif _valid_clock(item['decision_time_utc']) != _valid_clock(original['decision_at']):
                raise FoundationError('Prediction decision time does not match TaskView sample')
            actual = _finite_number(item['actual'], 'actual')
            predicted = _finite_number(item['prediction'], 'prediction')
            residual = _finite_number(item['residual'], 'residual')
            absolute_error = _finite_number(item['absolute_error'], 'absolute_error')
            if (abs(residual-(predicted-actual)) > 1e-6 or
                    abs(absolute_error-abs(residual)) > 1e-6):
                raise FoundationError('Prediction residual does not match signed actual/prediction')
            if classification:
                value = str(original['target']).strip()
                if value not in positive | negative or not 0 <= predicted <= 1:
                    raise FoundationError('Classification label or probability is invalid')
                truth = float(value in positive)
            else:
                truth = _finite_number(original['target'], 'TaskView target')
            if abs(actual-truth) > 1e-7:
                raise FoundationError('Validation actual differs from signed TaskView target')
            if item['source_row_index'] != str(pos):
                raise FoundationError('Noncanonical validation source row index')
            groups[(model, fold)].append({'position': pos, 'sample_id': ids[pos],
                                          'actual': actual, 'prediction': predicted,
                                          'absolute_error': absolute_error,
                                          'loss': (predicted-actual)**2 if classification else absolute_error})
    if count != prediction_asset['rows']:
        raise FoundationError('Prediction CSV row count differs from immutable asset')
    # Prevent a file being replaced during this read after the asset store's
    # initial verification. Do not publish derived evidence on mixed bytes.
    from .service import hash_file
    if (hash_file(view_path/'data.csv') != view['data_sha256'] or
            hash_file(Path(prediction_path)) != prediction_asset['csv_sha256']):
        raise FoundationError('Input signature changed during evaluation scan')
    fold_summary = []
    sampled = []
    slices = defaultdict(list)
    unique_samples = set()
    primary = result.get('primary_metric')
    if primary != ('average_precision' if classification else 'mae'):
        raise FoundationError('Evaluation primary metric differs from the signed task family')
    for f in folds:
        fold = f['fold']
        cohorts = [groups.get((model, fold), []) for model in MODELS]
        if any(len(rows) < 1 for rows in cohorts):
            raise FoundationError('A comparator is missing an entire validation fold')
        positions = [row['position'] for row in cohorts[0]]
        keys = [(row['position'], row['sample_id']) for row in cohorts[0]]
        if len(set(keys)) != len(keys):
            raise FoundationError('Duplicated validation anchor in a fold')
        if (canonical_sha(positions) != f['validation_index_sha256'] or
                len(positions) != f['validation_rows']):
            raise FoundationError('Validation index hash or fold count mismatch')
        if (f.get('validation_sample_ids_sha256') and
                canonical_sha([row['sample_id'] for row in cohorts[0]]) != f['validation_sample_ids_sha256']):
            raise FoundationError('Validation SampleAnchor SHA256 mismatch')
        if any([(r['position'], r['sample_id']) for r in other] != keys for other in cohorts[1:]):
            raise FoundationError('Comparator predictions are not paired on identical rows and order')
        if any([r['actual'] for r in other] != [r['actual'] for r in cohorts[0]] for other in cohorts[1:]):
            raise FoundationError('Comparator label values differ within the same validation fold')
        # Re-check persisted primary-fold metric on the identical source rows.
        if classification:
            from sklearn.metrics import average_precision_score
        metric_values = {}
        for name, records in zip(MODELS, cohorts):
            measured = (float(average_precision_score([r['actual'] for r in records],
                         [r['prediction'] for r in records])) if classification else
                        sum(r['absolute_error'] for r in records) / len(records))
            scored = result['fold_scores'][name][fold-1][primary]
            if scored is None or abs(measured-float(scored)) > 2e-6:
                raise FoundationError('Recalculated fold metric differs from saved result')
            metric_values[name] = _round(measured)
        baseline = cohorts[0]
        paired = {}
        for name, records in zip(MODELS, cohorts):
            gains = [b['loss']-p['loss'] for b,p in zip(baseline,records)]
            paired[name] = {'paired_rows':len(gains),
                'mean_loss':_round(sum(r['loss'] for r in records)/len(records)),
                'mean_loss_improvement_vs_baseline':_round(sum(gains)/len(gains)),
                'win_rate_vs_baseline':_round(sum(v>0 for v in gains)/len(gains))}
        improvement = {name:_round(metric_values[name]-metric_values['baseline']
                         if classification else metric_values['baseline']-metric_values[name])
                       for name in MODELS}
        fold_summary.append({'fold':fold,'validation_rows':len(keys),
            'primary_metric_improvement_vs_baseline':improvement,
            'train_rows':f['train_rows'],'cutoff_utc':f.get('cutoff_utc'),
            'train_index_sha256':f['train_index_sha256'],
            'validation_index_sha256':f['validation_index_sha256'],
            'validation_sample_ids_sha256':canonical_sha([r['sample_id'] for r in baseline]),
            'primary_metric':metric_values,'paired_loss':paired})
        for i, a in enumerate(baseline):
            unique_samples.add(a['sample_id'])
            sampled.append({'sample_id':a['sample_id'],'fold':fold,
                'decision_at':samples[a['position']]['decision_at'],
                'actual':_round(a['actual']),
                'predictions':{name:_round(records[i]['prediction']) for name,records in zip(MODELS,cohorts)},
                'absolute_errors':{name:_round(records[i]['absolute_error']) for name,records in zip(MODELS,cohorts)}})
            base = samples[a['position']]
            dimensions = (('device', base.get('entity_id') if view.get('group_key_confirmed') or view.get('anchor_kind') != 'row_independent' else None),
                          ('month', _valid_clock(base['decision_at']).strftime('%Y-%m')
                           if view.get('anchor_kind') != 'row_independent' else None))
            for dim, value in dimensions:
                if value is not None and str(value).strip():
                    slices[(dim, str(value))].append({
                        'fold': fold,
                        'losses': {name: records[i]['loss'] for name, records in zip(MODELS, cohorts)}})
    # Diagnostics are separate from claims of cross-group generalization.
    # Suppress small groups to avoid unstable and unnecessarily granular output.
    by_dimension = {'device': [], 'month': []}
    for (dimension, value), entries in sorted(slices.items()):
        if len(entries) < 15:
            continue
        loss = {name: sum(x['losses'][name] for x in entries)/len(entries) for name in MODELS}
        by_dimension[dimension].append({
            'value':value, 'validation_positions':len(entries),
            'folds':sorted({x['fold'] for x in entries}),
            'mean_loss':{name:_round(loss[name]) for name in MODELS},
            'improvement_vs_baseline':{name:_round(loss['baseline']-loss[name]) for name in MODELS}})
    for name in by_dimension:
        by_dimension[name].sort(key=lambda x:(-x['validation_positions'],x['value']))
        by_dimension[name] = by_dimension[name][:20]
    page = [record for record in sampled if sample_id is None or record['sample_id'] == sample_id]
    selected_page = page[offset:offset+limit]
    loss_label = 'brier_probability_loss' if classification else 'absolute_error'
    summary = {'schema_version':'tp-paired-evaluation-1.0',
        'status':'verified','view_id':view['view_id'],'bundle_id':view['bundle_id'],
        'task_id':run['task_id'],'run_id':run['run_id'],
        'source_sha256':expected_source, 'lineage_sha256':view['lineage_sha256'],
        'result_sha256':run['result_sha256'],
        'prediction_manifest_sha256':prediction_asset['manifest_sha256'],
        'protocol_sha256':result['comparison_protocol']['protocol_sha256'],
        'fold_count':len(folds),'validation_predictions':count,
        'paired_validation_rows':len(sampled),'unique_sample_count':len(unique_samples),
        'models':list(MODELS),'primary_metric':primary,
        'model_primary_mean':result['summary'],'primary_metric_scope':result['metric_scope'],
        'paired_loss_name':loss_label,
        'paired_loss_scope':'same-sample-per-fold; repeated fold validations remain separate',
        'fold_comparisons':fold_summary,
        'slice_diagnostics':by_dimension,
        'slice_minimum_positions':15,
        'validation_protocol':task['spec']['validation']['kind'],
        'cross_device_holdout':task['spec']['validation']['kind']=='leave_device_out',
        'cross_month_holdout':task['spec']['validation']['kind']=='leave_month_out',
        'interpretation':'Retrospective paired validation on signed folds; no claim of causal or deployment improvement.'}
    summary['evaluation_sha256'] = content_sha(summary)
    summary['samples'] = {'offset':offset,'limit':limit,'total':len(page),
        'items':selected_page,'next_offset':(offset+len(selected_page) if offset+len(selected_page)<len(page) else None)}
    return summary
