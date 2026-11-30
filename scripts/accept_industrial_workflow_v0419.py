"""Source-level real-compiler/real-sklearn acceptance against signed synthetic CSVs.

Static and multi-source inputs use an explicitly marked in-memory *source
catalog adapter* because the optional native BI stack is not available in all
CI environments. There is no model, compiler, HTTP or signature mock: actual
DataFoundationService, FastAPI endpoints, SQLite, worker and evidence compiler
are exercised. A separate real full-app upload probe is provided below.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from generate_industrial_cases_v0419 import verify, iso
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import (
    AssetSemantic, FieldRule, AssetBinding, DatasetBundleInput,
    TaskViewInput, FeatureRule, RelationRule, ViewModelRequest, FoundationError)
from timepilot.data_foundation.service import DataFoundationService
from timepilot.data_foundation.model_bridge import TaskViewModelBridge
from timepilot.modeling_workflow import ModelingWorkbench
from timepilot.model_task_store import ModelTaskStore
from timepilot.model_task_execution import ModelTaskRunService


class ScopedCatalog:
    """Only a test project identity and real SQLite storage; never skip authorization."""
    def __init__(self, path: Path):
        self.home = self.root = path
        self._lock = threading.RLock()
        self.dbfile = self.db_file = path / 'catalog.sqlite3'
        with self._db() as db:
            db.execute('CREATE TABLE projects(id TEXT PRIMARY KEY)')
            db.executemany('INSERT INTO projects(id) VALUES(?)', [('factory',), ('other',)])

    def _db(self):
        db = sqlite3.connect(self.dbfile, timeout=15)
        db.row_factory = sqlite3.Row
        return db

    def get(self, pid):
        if pid not in ('factory', 'other'):
            raise KeyError('Unknown project')
        return {'id': pid}

    writable = get

    def _id(self, pid):
        self.get(pid)
        return pid


class SignedFiles:
    """Test-only asset connector, rechecking the source bytes on every read."""
    def __init__(self, source_dir: Path):
        self.source_dir = source_dir
        self.files = {}
        manifest = verify(source_dir)
        for filename, info in manifest['files'].items():
            if filename.endswith('.csv'):
                self.files[Path(filename).stem] = (source_dir / filename, info)

    def _physical(self, pid, aid, version):
        if pid != 'factory' or version != 'v1' or aid not in self.files:
            raise KeyError('Project has no matching signed source version')
        path, info = self.files[aid]
        if hashlib.sha256(path.read_bytes()).hexdigest() != info['sha256']:
            raise FoundationError('Source SHA256 mismatch')
        return ({'asset_id': aid},
                {'version_id': 'v1', 'data_sha256': info['sha256']},
                {'row_count': info['row_count'], 'data_sha256': info['sha256'],
                 'columns': [{'name': field} for field in info['columns']]}, path)


def binding(service, name, *, alias, shape, grain, numeric=(), label=(), primary=(),
            entity=None, namespace=None, event=None, known=None, maturity=None,
            validity=None, availability='known_time'):
    src = service._source('factory', name, 'v1')
    fields = [FieldRule(source_column=c, status='confirmed',
                        semantic_type=('label' if c in label else 'identifier' if c in primary or c == entity
                                       else 'time' if c in (event, known, maturity, *(validity or ()))
                                       else 'measurement'),
                        physical_type='float' if c in numeric else 'string')
              for c in src['columns']]
    sem = AssetSemantic(asset_id=name, version_id='v1', shapes=[shape], grain=grain,
                        fields=fields, primary_key=list(primary), entity_key=entity,
                        entity_namespace=namespace, event_time=event, known_at=known,
                        label_mature_at=maturity, time_zone='UTC' if event or known or maturity else None,
                        valid_from=validity[0] if validity else None,
                        valid_to=validity[1] if validity else None,
                        availability=availability, confirmed=True,
                        review_note='Synthetic benchmark confirmed clocks and fields')
    result = service.register_semantic('factory', sem)
    return AssetBinding(alias=alias, asset_id=name, version_id='v1',
                        semantic_sha256=result['semantic_sha256'])


def run_case(service, catalog, spec, oracle, *, task_kind, validation, features,
             binary=False, fold_count=3):
    preview = service.preview_view('factory', spec)
    assert preview['row_count'] == oracle['row_count'], 'Actual sample count differs from oracle'
    published = service.publish_view('factory', spec)
    assert published['source_snapshot_sha256'] == preview['source_snapshot_sha256']
    assert len(published['source_snapshot_sha256']) == 64
    assert service.publish_view('factory', spec)['view_id'] == published['view_id']
    assert service.view('factory', published['view_id'])['row_count'] == oracle['row_count']
    modeling = ModelingWorkbench.__new__(ModelingWorkbench)
    modeling.catalog = catalog
    modeling.home = catalog.home / 'modeling'
    modeling.home.mkdir(exist_ok=True)
    modeling._lock = threading.RLock()
    modeling.data_foundation = service
    tasks = ModelTaskStore(catalog, modeling)
    runs = ModelTaskRunService(tasks, modeling)
    bridge = TaskViewModelBridge(service, tasks, runs)
    api = FastAPI()
    api.include_router(create_data_foundation_router(service, bridge))
    url = f'/api/v1/projects/factory/data-foundation/task-views/{published["view_id"]}'
    with TestClient(api) as client:
        assert client.get(url).status_code == 200
        assert client.get(url.replace('/factory/', '/other/')).status_code == 404
        assert client.get(url + '/model-task/preview').status_code == 200
    request = ViewModelRequest(name='Synthetic acceptance ' + task_kind,
                               task_kind=task_kind, features=features,
                               positive_values=['1'] if binary else [],
                               negative_values=['0'] if binary else [],
                               validation_kind=validation, folds=fold_count,
                               confirm_target=True, confirm_availability=True,
                               confirm_split=True, queue_after_approval=True)
    queued = bridge.register_task('factory', published['view_id'], request)
    assert queued['status'] == 'queued', queued
    assert runs.work_once() is True
    execution = runs.get('factory', queued['run']['run_id'])
    assert execution['effective_state'] == 'succeeded', execution.get('error_message')
    evidence = bridge.evaluation('factory', published['view_id'])
    assert evidence['status'] == 'verified', evidence
    rows = service.view_rows('factory', published['view_id'], limit=50)['items']
    first = rows[0]
    lineage = service.view('factory', published['view_id'], sample_id=first['sample_id'])
    assert lineage['sample_lineage']['source_rows']
    return ({'sample_rows': preview['row_count'], 'view_id': published['view_id'],
             'source_snapshot_sha256': published['source_snapshot_sha256'],
             'model_task_id': queued['model_task_id'], 'run_id': queued['run']['run_id'],
             'metric': execution['result']['primary_metric'],
             'metric_scope': execution['result'].get('metric_scope'),
             'validation': validation, 'evaluation': evidence['status'],
             'sample_trace_count': len(lineage['sample_lineage']['source_rows'])},
            preview, rows)


def run_real_project_api(source_dir: Path, workspace: Path) -> dict:
    """Real local FastAPI application: project -> upload -> import -> signed model.

    Uses the real SmartImportService, ProjectCatalog and worker with NO test
    doubles. The optional generic-table native BI publication is a separate
    gate and is intentionally not claimed here.
    """
    from timepilot.api import create_app
    from timepilot.data_assets import asset_id_for

    app = create_app(home=workspace / 'real_project', embedded_worker=False)
    file = source_dir / 'legacy_reported_series.csv'

    def checked(response, code):
        if response.status_code != code:
            raise AssertionError(f'HTTP {response.status_code} != {code}: {response.text[:550]}')
        return response.json()

    with TestClient(app) as client:
        pid = checked(client.post('/api/v1/projects',
                                  json={'name': 'Synthetic legacy-series E2E'}), 201)['id']
        other = checked(client.post('/api/v1/projects',
                                    json={'name': 'Unrelated project'}), 201)['id']
        upload = checked(client.post(f'/api/v1/projects/{pid}/imports',
                                     files=[('files', (file.name, file.read_bytes(), 'text/csv'))]), 201)
        iid = upload['import_id']
        candidates = checked(client.get(f'/api/v1/projects/{pid}/imports/{iid}'), 200)['candidates']
        assert len(candidates) == 1 and candidates[0]['kind'] == 'ordinary_timeseries'
        candidate = candidates[0]['candidate_id']
        assert client.get(f'/api/v1/projects/{other}/imports/{iid}').status_code == 404
        raw = checked(client.post(f'/api/v1/smart-import/imports/{iid}/transform', json={
            'candidate_ids': [candidate],
            'field_mapping': {'series_id': 'device_id', 'timestamp': 'Time',
                              'target': 'produced_units', 'available_at': 'available_at',
                              'source_name': 'source_name'}}), 201)
        assert raw['counts']['output_rows'] == 115
        source_id = 'series:' + asset_id_for(iid)
        vid = raw['version_id']
        checked(client.post(f'/api/v1/projects/{pid}/assets', json={
            'asset_id': source_id.removeprefix('series:'), 'version_id': vid}), 201)
        root = f'/api/v1/projects/{pid}/data-foundation'
        asset = checked(client.get(root + f'/assets/{source_id}/versions/{vid}/inspect'), 200)
        assert asset['row_count'] == 115 and asset['source_sha256'] == raw['sha256']
        assert asset['legacy_series']['publication_missing_rows'] == 0
        assert client.get(root.replace('/'+pid+'/', '/'+other+'/') +
                          f'/assets/{source_id}/versions/{vid}/inspect').status_code == 404
        from timepilot.smart_import import CSV_COLUMNS
        sem = AssetSemantic(asset_id=source_id, version_id=vid,
            shapes=['panel'], grain='one historically reported device output per day',
            fields=[FieldRule(source_column=name, status='confirmed',
                physical_type='float' if name == 'target' else 'string',
                semantic_type=('label' if name == 'target' else 'identifier' if name in ('series_id','entity_id')
                               else 'time' if name in ('timestamp','available_at') else 'measurement'))
                for name in CSV_COLUMNS],
            entity_key='series_id', entity_namespace='synthetic_machine',
            event_time='timestamp', known_at='available_at', label_mature_at='available_at',
            time_zone='UTC', availability='known_time', confirmed=True,
            review_note='In this specific fixture the target publication time equals target maturity')
        reviewed = checked(client.post(root + '/semantics', json=sem.model_dump(mode='json')), 201)
        bundle = DatasetBundleInput(name='Real upload E2E snapshot', confirm=True,
            assets=[AssetBinding(alias='series',asset_id=source_id,version_id=vid,
                                  semantic_sha256=reviewed['semantic_sha256'])])
        frozen = checked(client.post(root + '/bundles', json=bundle.model_dump(mode='json')), 201)
        spec = TaskViewInput(bundle_id=frozen['bundle_id'],anchor_alias='series',
            anchor_id='series_id', decision_at='timestamp', target_column='target',
            training_cutoff=iso(130),
            features=[FeatureRule(name='last_7_day_average', source_alias='series',
                                  operation='history_mean',column='target',
                                  lookback_seconds=7*86400)],confirm=True)
        preview = checked(client.post(root + '/task-views/preview',json=spec.model_dump(mode='json')),200)
        assert preview['row_count'] == 115
        view = checked(client.post(root + '/task-views/materialize',json=spec.model_dump(mode='json')),201)
        assert view['source_snapshot_sha256'] == preview['source_snapshot_sha256']
        assert len(view['source_snapshot_sha256']) == 64
        view_root = root + '/task-views/' + view['view_id']
        assert checked(client.get(view_root + '/model-task/preview'), 200)['row_count'] == 115
        request = ViewModelRequest(name='Real API generated series',
            features=['last_7_day_average'], validation_kind='temporal_holdout',
            confirm_target=True,confirm_availability=True,confirm_split=True,
            queue_after_approval=True)
        queued = checked(client.post(view_root + '/model-task', json=request.model_dump(mode='json')), 201)
        assert queued['status'] == 'queued'
        assert app.state.model_task_runs.work_once() is True
        last = app.state.model_task_runs.get(pid, queued['run']['run_id'])
        assert last['effective_state']=='succeeded', last.get('error_message')
        evidence=checked(client.get(view_root + '/model-task/evaluation'), 200)
        assert evidence['status']=='verified'
        assert client.get(view_root.replace('/'+pid+'/', '/'+other+'/')).status_code == 404
        return {'status':'passed_real_http', 'project_id':pid,'source_rows':115,
                'source_sha256':raw['sha256'], 'view_id':view['view_id'],
                'model_run_id': queued['run']['run_id'],
                'primary_metric': last['result']['primary_metric'],
                'evaluation':evidence['status'],
                'tested': ['project creation', 'project-scoped file upload',
                           'SmartImport real signed transform', 'zero-copy legacy asset link',
                           'semantic confirmation', 'bundle freeze', 'TaskView materialization',
                           'queued actual worker training', 'signed evaluation',
                           'cross-project isolation']}


def run(source_dir: Path, workspace: Path) -> dict:
    started = time.monotonic()
    workspace.mkdir(parents=True, exist_ok=True)
    manifest = verify(source_dir)
    oracle = json.loads((source_dir / 'ORACLE.json').read_text(encoding='utf-8'))
    catalog = ScopedCatalog(workspace)
    service = DataFoundationService(catalog, SignedFiles(source_dir))

    quality = binding(service, 'quality_batches', alias='quality', shape='table',
                      grain='one inspected batch', numeric=('temperature_c', 'pressure_bar', 'defect'),
                      label=('defect',), primary=('batch_id',), entity='device_id',
                      namespace='equipment', availability='reviewed_static')
    static_bundle = service.create_bundle('factory', DatasetBundleInput(
        name='Synthetic quality cases', assets=[quality], confirm=True))
    static_spec = TaskViewInput(bundle_id=static_bundle['bundle_id'],
        anchor_alias='quality', anchor_id='batch_id', anchor_kind='row_independent',
        target_column='defect', availability_review=(
            'Synthetic temperature and pressure measurements were recorded before the final defect inspection.'),
        features=[FeatureRule(name='temperature', source_alias='quality',
                              operation='direct', column='temperature_c'),
                  FeatureRule(name='pressure', source_alias='quality',
                              operation='direct', column='pressure_bar')], confirm=True)
    static_result, static_preview, _ = run_case(
        service, catalog, static_spec, {'row_count': oracle['quality_rows']},
        task_kind='tabular_classification', validation='group_kfold',
        features=['temperature', 'pressure'], binary=True)
    assert len({r['entity_id'] for r in static_preview['sample_rows']}) <= oracle['quality_group_count']

    panel = binding(service, 'device_panel', alias='panel', shape='panel',
                    grain='one device daily target observation',
                    numeric=('temperature_c', 'produced_units'), label=('produced_units',),
                    primary=('record_id',), entity='device_id', namespace='equipment',
                    event='observed_at', known='known_at', maturity='label_mature_at')
    dim = binding(service, 'device_dimensions', alias='dimension', shape='entity',
                  grain='one device capacity effective period', numeric=('rated_capacity',),
                  primary=('version_id',), entity='device_id', namespace='equipment',
                  known='known_at', validity=('valid_from', 'valid_to'))
    ev = binding(service, 'maintenance_events', alias='events', shape='event',
                 grain='one maintenance report', primary=('event_id',),
                 entity='device_id', namespace='equipment', event='event_time', known='known_at')
    relations = [
        RelationRule(name='device_capacity', left_alias='panel', right_alias='dimension',
                     left_key='device_id', right_key='device_id', cardinality='many_to_one',
                     temporal_join='asof_valid'),
        RelationRule(name='device_repairs', left_alias='panel', right_alias='events',
                     left_key='device_id', right_key='device_id',
                     cardinality='one_to_many_event_count', temporal_join='lookback_event_count'),
    ]
    time_bundle = service.create_bundle('factory', DatasetBundleInput(
        name='Synthetic multi-source panel', assets=[panel, dim, ev],
        relations=relations, confirm=True))
    spec = TaskViewInput(bundle_id=time_bundle['bundle_id'], anchor_alias='panel',
        anchor_id='record_id', decision_at='observed_at', target_at='target_at',
        target_column='produced_units', training_cutoff=iso(90),
        features=[
            FeatureRule(name='temperature', source_alias='panel', operation='direct',
                        column='temperature_c'),
            FeatureRule(name='lag_y', source_alias='panel', operation='history_mean',
                        column='produced_units', lookback_seconds=7 * 86400),
            FeatureRule(name='capacity', source_alias='dimension', operation='dimension_lookup',
                        column='rated_capacity', relation='device_capacity'),
            FeatureRule(name='recent_repairs', source_alias='events', operation='event_count',
                        relation='device_repairs', lookback_seconds=15 * 86400,
                        event_type_column='kind', event_type_value='maintenance'),
        ], confirm=True)
    time_preview = service.preview_view('factory', spec)
    oracle_view = service.publish_view('factory', spec)
    full_rows = []
    for offset in range(0, time_preview['row_count'], 50):
        full_rows.extend(service.view_rows('factory', oracle_view['view_id'],
                                           limit=50, offset=offset)['items'])
    by_id = {int(x['source_row']): x for x in full_rows}
    # Independent formula oracle: panel rows ordered by day, then device.
    for day in range(4):
        expected = oracle['panel_first_device_expected'][f'R01_{day+1:03d}']
        item = by_id[4 * day + 1]
        assert float(item['target']) == expected['produced_units'], (day, item)
        actual = item['lag_y']
        target = expected['history_mean_7d']
        assert (actual in (None, '') if target is None else abs(float(actual) - target) < 1e-8), (day, actual, target)
    assert float(by_id[4 * 39 + 1]['capacity']) == oracle['dimension_capacity']['M01_day39']
    assert float(by_id[4 * 40 + 1]['capacity']) == oracle['dimension_capacity']['M01_day40']
    assert int(by_id[4 * 15 + 1]['recent_repairs']) == oracle['late_repair']['day_15_visible_count']
    assert int(by_id[4 * 21 + 1]['recent_repairs']) == oracle['late_repair']['day_21_visible_count']

    temporal_result, _, _ = run_case(
        service, catalog, spec, {'row_count': oracle['panel_rows']},
        task_kind='tabular_regression', validation='temporal_holdout',
        features=['temperature', 'capacity', 'recent_repairs', 'lag_y'])
    # No retrospective label is allowed to appear in a direct feature.
    unsafe = spec.model_copy(update={'features': [
        FeatureRule(name='future_y', source_alias='panel', operation='direct', column='produced_units')]})
    try:
        service.preview_view('factory', unsafe)
    except FoundationError:
        pass
    else:
        raise AssertionError('Direct contemporaneous label leak was not rejected')

    assert time_preview['issues'].get('immature_history_label_excluded', 0) > 0
    assert time_preview['issues'].get('future_event_excluded', 0) > 0
    # Negative files are truly exercised, not just mentioned in the manifest.
    # A target that becomes mature after the training cutoff must fail at
    # materialization even when its measurement and publication clocks are old.
    late = binding(service, 'negative_late_label', alias='late', shape='panel',
                   grain='one target awaiting final quality determination',
                   numeric=('temperature_c', 'produced_units'),
                   label=('produced_units',), primary=('record_id',),
                   entity='device_id', namespace='equipment', event='observed_at',
                   known='known_at', maturity='label_mature_at')
    late_bundle = service.create_bundle('factory', DatasetBundleInput(
        name='Reject immature training label', assets=[late], confirm=True))
    late_spec = TaskViewInput(bundle_id=late_bundle['bundle_id'],
        anchor_alias='late', anchor_id='record_id', decision_at='observed_at',
        target_column='produced_units', training_cutoff=iso(30),
        features=[FeatureRule(name='temperature', source_alias='late',
                              operation='direct', column='temperature_c')], confirm=True)
    try:
        service.preview_view('factory', late_spec)
    except FoundationError as error:
        assert 'Label not mature' in str(error)
    else:
        raise AssertionError('Label published too late was included in training')
    try:
        binding(service, 'negative_missing_publication', alias='missing', shape='panel',
                grain='one incomplete publication record', numeric=('produced_units',),
                label=('produced_units',),primary=('record_id',),entity='device_id',
                namespace='equipment', event='observed_at',known='known_at',
                maturity='label_mature_at')
    except FoundationError as error:
        assert 'known_at' in str(error) or 'timestamp' in str(error)
    else:
        raise AssertionError('Source with a missing known_at was confirmed')

    overlapping = binding(service, 'negative_overlapping_dimension',
        alias='overlap', shape='entity', grain='overlapping equipment versions',
        numeric=('rated_capacity',), primary=('version_id',),entity='device_id',
        namespace='equipment',known='known_at',validity=('valid_from','valid_to'))
    bad_bundle = DatasetBundleInput(name='Must refuse dimension overlap', confirm=True,
        assets=[panel,overlapping],relations=[
            RelationRule(name='unsafe_dimension',left_alias='panel',right_alias='overlap',
                         left_key='device_id',right_key='device_id',
                         cardinality='many_to_one',temporal_join='asof_valid')])
    quality = service.preview_relation_quality('factory', bad_bundle)
    assert quality['status']=='blocked' and quality['relations'][0]['blockers']
    try:
        service.create_bundle('factory',bad_bundle)
    except FoundationError as error:
        assert 'overlapping' in str(error)
    else:
        raise AssertionError('Overlapping effective dimensions were frozen')
    # Signed source tampering is stopped even when the project SQLite snapshot remains present.
    path = source_dir / 'device_panel.csv'
    old = path.read_bytes()
    try:
        path.write_bytes(old + b'corrupted\n')
        try:
            service.preview_view('factory', spec)
        except FoundationError:
            pass
        else:
            raise AssertionError('Tampered signed source was accepted')
    finally:
        path.write_bytes(old)
    verify(source_dir)
    real_api = run_real_project_api(source_dir, workspace)
    return {'status': 'passed_source_and_real_http',
            'scope': 'real DataFoundation API/SQLite/worker/model/evaluation; signed source adapter',
            'native_bi_full_app': 'not_executed_requires_duckdb_pyarrow_perspective',
            'dataset_schema': manifest['schema_version'],
            'dataset_files': {k: v['sha256'] for k,v in manifest['files'].items()},
            'quality': static_result, 'multi_source_panel': temporal_result,
            'real_project_api': real_api,
            'negative_checks': ['same-time Y direct feature blocked',
                                'historical Y maturity exclusion',
                                'immature training label blocked',
                                'late-published maintenance excluded',
                                'missing publication rejected',
                                'overlapping SCD interval rejected at freeze',
                                'SHA256 tamper blocked',
                                'cross-project TaskView read blocked'],
            'duration_seconds': round(time.monotonic() - started, 3),
            'created_utc': datetime.now(timezone.utc).isoformat()}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--fixtures', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='tp-industrial-') as temp:
        try:
            report = run(args.fixtures, Path(temp))
        except Exception as exc:
            report = {'status': 'failed', 'error': type(exc).__name__ + ': ' + str(exc),
                      'created_utc': datetime.now(timezone.utc).isoformat()}
            args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            raise
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'status': report['status'], 'quality_rows': report['quality']['sample_rows'],
                      'panel_rows': report['multi_source_panel']['sample_rows'],
                      'duration_seconds': report['duration_seconds']}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
