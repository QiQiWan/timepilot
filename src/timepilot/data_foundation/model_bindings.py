"""CPU-first bindings between immutable Data Foundation TaskViews and Model Hub.

A binding pins a verified TaskView snapshot, an immutable model version and an
explicit field mapping. Inference is split into bounded chunks and submitted
through the existing Model Worker queue. Only numeric forecast outputs are
adapted into the existing Result Workbench in this first iteration.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import uuid
from pathlib import Path, PurePosixPath
from typing import Any

import jsonschema

from .contracts import FoundationError, content_sha
from .model_hub import ModelHub, MAX_INFERENCE_INPUT_BYTES
from .service import hash_file, json_text, utcnow
from timepilot.project_migrations import catalog_startup_lock
from .standardization_jobs import StandardizationJobs

MAX_BINDING_ROWS = 50_000
MAX_BINDING_CHUNKS = 500
MAX_BINDING_INFLIGHT_CHUNKS = 8
MAX_BINDING_STAGED_BYTES = 512 * 1024 * 1024
MAX_PREVIEW_ROWS = 20


def _schema_type(schema: dict) -> set[str]:
    value = schema.get('type')
    if isinstance(value, str):
        return {value}
    if isinstance(value, list):
        return {str(x) for x in value}
    return set()


def _parse_cell(raw: str | None, schema: dict, field: str):
    types = _schema_type(schema)
    if raw is None or raw == '':
        if 'null' in types:
            return None
        raise FoundationError(f'Required model feature {field!r} is empty in source data')
    if 'null' in types:
        types.remove('null')
    kind = next(iter(types), 'string')
    if kind == 'string':
        return raw
    if kind == 'number':
        try:
            value = float(raw)
        except (TypeError, ValueError) as exc:
            raise FoundationError(f'Model feature {field!r} must be numeric') from exc
        if not math.isfinite(value):
            raise FoundationError(f'Model feature {field!r} contains a non-finite number')
        return value
    if kind == 'integer':
        try:
            value = int(raw)
        except (TypeError, ValueError) as exc:
            raise FoundationError(f'Model feature {field!r} must be an integer') from exc
        if str(value) != str(raw).strip() and str(value) != str(raw).strip().removesuffix('.0'):
            raise FoundationError(f'Model feature {field!r} must be an exact integer')
        return value
    if kind == 'boolean':
        value = str(raw).strip().lower()
        if value in {'true', '1'}:
            return True
        if value in {'false', '0'}:
            return False
        raise FoundationError(f'Model feature {field!r} must be boolean')
    if kind in {'array', 'object'}:
        try:
            value = json.loads(raw)
        except ValueError as exc:
            raise FoundationError(f'Model feature {field!r} must contain JSON {kind}') from exc
        if kind == 'array' and not isinstance(value, list) or kind == 'object' and not isinstance(value, dict):
            raise FoundationError(f'Model feature {field!r} must contain JSON {kind}')
        try:
            jsonschema.validate(value, schema)
        except jsonschema.ValidationError as exc:
            raise FoundationError(f'Model feature {field!r} violates its item schema: {exc.message}') from exc
        return value
    raise FoundationError(f'Unsupported JSON Schema type {kind!r} for feature {field!r}')


def _number_or_none(value, field):
    if value in (None, ''):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise FoundationError(f'{field} must be numeric to enter forecast results') from exc
    if not math.isfinite(result):
        raise FoundationError(f'{field} must be finite')
    return result


class ModelDataBindings:
    """Project-scoped immutable source/model bindings and chunked inference."""

    def __init__(self, service, model_jobs=None):
        self.service = service
        self.catalog = service.catalog
        self.hub = ModelHub(service)
        self.jobs = model_jobs
        self.auth = StandardizationJobs(service)
        with self.catalog._lock, self.catalog._db() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS mh_data_bindings (
              binding_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, owner_id TEXT NOT NULL,
              model_id TEXT NOT NULL, version TEXT NOT NULL, source_kind TEXT NOT NULL,
              source_ref TEXT NOT NULL, source_sha256 TEXT NOT NULL,
              source_lineage_sha256 TEXT NOT NULL, source_contract_sha256 TEXT NOT NULL,
              source_contract_json TEXT NOT NULL, input_schema_sha256 TEXT NOT NULL,
              mapping_sha256 TEXT NOT NULL, mapping_json TEXT NOT NULL, status TEXT NOT NULL,
              created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
              UNIQUE(project_id, owner_id, model_id, version, source_kind, source_ref, mapping_sha256));
            CREATE INDEX IF NOT EXISTS idx_mh_bindings_owner
              ON mh_data_bindings(project_id, owner_id, created_at DESC);
            CREATE TABLE IF NOT EXISTS mh_binding_runs (
              binding_run_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, owner_id TEXT NOT NULL,
              binding_id TEXT NOT NULL, model_id TEXT NOT NULL, version TEXT NOT NULL,
              source_ref TEXT NOT NULL, source_sha256 TEXT NOT NULL,
              source_lineage_sha256 TEXT NOT NULL, source_contract_sha256 TEXT NOT NULL,
              mapping_sha256 TEXT NOT NULL, status TEXT NOT NULL, total_rows INTEGER NOT NULL, chunk_size INTEGER NOT NULL,
              chunk_count INTEGER NOT NULL, child_jobs_json TEXT NOT NULL,
              parameters_json TEXT NOT NULL, evidence_sha256 TEXT,
              created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS idx_mh_binding_runs_owner
              ON mh_binding_runs(project_id, owner_id, created_at DESC);
            ''')
            migrations = {
                'mh_data_bindings': {
                    'source_lineage_sha256': "TEXT NOT NULL DEFAULT ''",
                    'source_contract_sha256': "TEXT NOT NULL DEFAULT ''",
                    'source_contract_json': "TEXT NOT NULL DEFAULT '{}'",
                },
                'mh_binding_runs': {
                    'source_lineage_sha256': "TEXT NOT NULL DEFAULT ''",
                    'source_contract_sha256': "TEXT NOT NULL DEFAULT ''",
                },
            }
            for table, columns in migrations.items():
                present = {row[1] for row in db.execute(f'PRAGMA table_info({table})')}
                for column, declaration in columns.items():
                    if column not in present:
                        db.execute(f'ALTER TABLE {table} ADD COLUMN {column} {declaration}')
            db.executescript('''
            CREATE TABLE IF NOT EXISTS mh_binding_chunks (
              chunk_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, owner_id TEXT NOT NULL,
              binding_run_id TEXT NOT NULL, chunk_index INTEGER NOT NULL, row_offset INTEGER NOT NULL,
              row_count INTEGER NOT NULL, payload_relpath TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
              status TEXT NOT NULL DEFAULT 'pending', child_job_id TEXT, dispatch_attempts INTEGER NOT NULL DEFAULT 0,
              error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
              UNIQUE(binding_run_id, chunk_index));
            CREATE INDEX IF NOT EXISTS idx_mh_binding_chunks_pending
              ON mh_binding_chunks(project_id, binding_run_id, status, chunk_index);
            CREATE INDEX IF NOT EXISTS idx_mh_binding_chunks_job
              ON mh_binding_chunks(project_id, child_job_id);
            ''')
        self.staging_root = Path(self.catalog.home) / 'model_hub' / 'binding_runs'
        self.staging_root.mkdir(parents=True, exist_ok=True)
        self.dispatch_lock = Path(service.root) / 'model-binding-dispatch.lock'

    def _actor(self, pid: str, write: bool = True) -> str:
        return self.auth._actor(pid, write=write)

    @staticmethod
    def _source_contract(source: dict) -> dict:
        return {key: source.get(key) for key in (
            'bundle_id', 'compiler_version', 'lineage_sha256', 'encoding_contract',
            'history_contract', 'forecast_contract', 'standardization_sources',
            'mapping_sets', 'availability_review', 'anchor_kind', 'group_key_confirmed')}

    def _source(self, pid: str, view_id: str) -> dict:
        view = self.service.view(pid, view_id)
        if view.get('requires_recompile'):
            raise FoundationError('This TaskView was compiled by an obsolete or unsafe compiler; regenerate it before model inference')
        if view.get('anchor_kind') not in ('temporal', 'row_independent'):
            raise FoundationError('Unsupported TaskView anchor kind for model inference')
        if not view.get('data_sha256') or not view.get('lineage_sha256') or not view.get('bundle_id') or not isinstance(view.get('row_count'), int):
            raise FoundationError('TaskView has no verified data snapshot or DatasetBundle lineage')
        path = self.service.view_path(pid, view_id) / 'data.csv'
        if not path.is_file():
            raise FoundationError('TaskView data file is missing')
        actual_sha = hash_file(path)
        if actual_sha != view['data_sha256']:
            raise FoundationError('TaskView source or lineage has changed: data.csv SHA256 differs from its signed snapshot; rebuild the TaskView from the verified source')
        return {**view, 'path': path}

    def list_sources(self, pid: str) -> dict:
        self._actor(pid, write=False)
        with self.catalog._db() as db:
            rows = db.execute('SELECT view_id,created_at FROM df_task_views WHERE project_id=? ORDER BY created_at DESC LIMIT 200', (pid,)).fetchall()
        items = []
        for row in rows:
            try:
                view = self._source(pid, row['view_id'])
                items.append({k: view.get(k) for k in (
                    'view_id', 'row_count', 'columns', 'data_sha256', 'target_column',
                    'forecast_contract', 'anchor_kind', 'group_key_confirmed', 'compile_backend',
                    'bundle_id', 'compiler_version', 'lineage_sha256', 'standardization_sources',
                    'mapping_sets')}
                    | {'created_at': row['created_at'], 'state': 'available'})
            except (FoundationError, KeyError, OSError) as exc:
                items.append({'view_id': row['view_id'], 'created_at': row['created_at'],
                              'state': 'unavailable', 'reason': str(exc)[:500]})
        return {'items': items, 'total': len(items), 'source_kind': 'immutable_task_view'}

    def _model_contract(self, pid: str, model_id: str, version: str):
        info = self.hub.get_version(pid, model_id, version)
        package = self.hub.root / pid / model_id / version
        contract_path = package / info['manifest']['spec']['contracts']['input']
        schema = json.loads(contract_path.read_text(encoding='utf-8'))
        return info, schema

    @staticmethod
    def _validate_mapping(source: dict, input_schema: dict, mapping: dict) -> dict:
        allowed = {'feature_map', 'sample_id_column', 'entity_column', 'decision_time_column',
                   'target_time_column', 'actual_column', 'source_row_column', 'horizon', 'unit'}
        if set(mapping) - allowed:
            raise FoundationError('Unknown model data binding mapping fields: ' + ', '.join(sorted(set(mapping) - allowed)))
        feature_map = mapping.get('feature_map')
        if not isinstance(feature_map, dict):
            raise FoundationError('feature_map must be an object mapping model feature names to TaskView columns')
        features_schema = input_schema.get('properties', {}).get('features')
        if not isinstance(features_schema, dict) or features_schema.get('type') != 'object':
            raise FoundationError('Model input contract must expose an object property named features for TaskView binding')
        feature_properties = features_schema.get('properties', {})
        required_features = set(features_schema.get('required', []))
        if set(feature_map) - set(feature_properties):
            raise FoundationError('feature_map contains fields absent from the model input contract')
        missing = required_features - set(feature_map)
        if missing:
            raise FoundationError('Missing mappings for required model features: ' + ', '.join(sorted(missing)))
        if not feature_map:
            raise FoundationError('feature_map must contain at least one mapped feature')
        columns = set(source['columns'])
        for feature, column in feature_map.items():
            if not isinstance(column, str) or column not in columns:
                raise FoundationError(f'Source column for model feature {feature!r} does not exist')
            item_schema = feature_properties[feature].get('items')
            if not isinstance(item_schema, dict):
                raise FoundationError(f'Model feature {feature!r} must be a one-dimensional batch array')
        defaults = {
            'sample_id_column': 'sample_id' if 'sample_id' in columns else 'source_row',
            'entity_column': 'entity_id' if 'entity_id' in columns else None,
            'decision_time_column': 'decision_at' if 'decision_at' in columns else None,
            'target_time_column': 'target_at' if 'target_at' in columns else None,
            'actual_column': 'target' if 'target' in columns else None,
            'source_row_column': 'source_row' if 'source_row' in columns else None,
            'horizon': 1,
            'unit': None,
        }
        normalized = dict(defaults)
        normalized.update(mapping)
        for key in ('sample_id_column', 'entity_column', 'decision_time_column', 'target_time_column',
                    'actual_column', 'source_row_column'):
            column = normalized.get(key)
            if column is not None and column not in columns:
                raise FoundationError(f'{key} references a missing TaskView column')
        label_columns = {source.get('target_column'), normalized.get('actual_column')} - {None}
        leaked = sorted(set(feature_map.values()) & label_columns)
        if leaked:
            raise FoundationError('Target label columns cannot be mapped as model features: ' + ', '.join(leaked))
        if not isinstance(normalized['horizon'], int) or isinstance(normalized['horizon'], bool) or not 1 <= normalized['horizon'] <= 10000:
            raise FoundationError('horizon must be an integer between 1 and 10000')
        if normalized['unit'] is not None and (not isinstance(normalized['unit'], str) or len(normalized['unit']) > 80):
            raise FoundationError('unit must be a string of at most 80 characters')
        top_properties = input_schema.get('properties', {})
        supported = {'features', 'index', 'metadata', 'schema'}
        unknown_required = set(input_schema.get('required', [])) - supported
        if unknown_required:
            raise FoundationError('TaskView binding cannot synthesize required top-level model inputs: ' + ', '.join(sorted(unknown_required)))
        if 'index' in top_properties and top_properties['index'].get('type') not in ('array', None):
            raise FoundationError('Model input index must be an array')
        return normalized

    def suggest_mapping(self, pid: str, model_id: str, version: str, source_view_id: str) -> dict:
        self._actor(pid, write=False)
        source = self._source(pid, source_view_id)
        info, input_schema = self._model_contract(pid, model_id, version)
        features_schema = input_schema.get('properties', {}).get('features', {})
        feature_properties = features_schema.get('properties', {})
        columns = list(source['columns'])
        def normalize(value):
            return ''.join(ch.lower() for ch in str(value) if ch.isalnum())
        by_normalized = {}
        for column in columns:
            by_normalized.setdefault(normalize(column), []).append(column)
        label_columns = {source.get('target_column')}
        feature_map = {}
        ambiguous = {}
        unmatched = []
        for feature in feature_properties:
            candidates = by_normalized.get(normalize(feature), [])
            candidates = [x for x in candidates if x not in label_columns]
            if len(candidates) == 1:
                feature_map[feature] = candidates[0]
            elif len(candidates) > 1:
                ambiguous[feature] = candidates
            elif feature in features_schema.get('required', []):
                unmatched.append(feature)
        task = info['manifest'].get('spec', {}).get('task', {})
        horizons = task.get('horizons') or [1]
        horizon = horizons[0] if isinstance(horizons, list) and horizons else 1
        mapping = {
            'feature_map': feature_map,
            'sample_id_column': 'sample_id' if 'sample_id' in columns else ('source_row' if 'source_row' in columns else None),
            'entity_column': 'entity_id' if 'entity_id' in columns else None,
            'decision_time_column': 'decision_at' if 'decision_at' in columns else None,
            'target_time_column': 'target_at' if 'target_at' in columns else None,
            'actual_column': source.get('target_column') if source.get('target_column') in columns else None,
            'source_row_column': 'source_row' if 'source_row' in columns else None,
            'horizon': horizon,
            'unit': task.get('unit'),
        }
        return {'model_id': model_id, 'version': version, 'source_view_id': source_view_id,
                'mapping': mapping, 'matched_features': sorted(feature_map),
                'unmatched_required_features': sorted(unmatched), 'ambiguous_features': ambiguous,
                'model_features': list(feature_properties), 'source_columns': columns,
                'source_data_sha256': source['data_sha256'],
                'source_contract_sha256': content_sha(self._source_contract(source)),
                'matching_rule': 'exact normalized field name only; no semantic guess'}

    def create(self, pid: str, request: dict) -> dict:
        owner = self._actor(pid)
        if not isinstance(request, dict):
            raise FoundationError('Binding request must be an object')
        required = {'model_id', 'version', 'source_view_id', 'mapping'}
        if not required.issubset(request):
            raise FoundationError('Binding requires model_id, version, source_view_id and mapping')
        model_id, version, view_id = (str(request[k]) for k in ('model_id', 'version', 'source_view_id'))
        source = self._source(pid, view_id)
        info, input_schema = self._model_contract(pid, model_id, version)
        mapping = self._validate_mapping(source, input_schema, request['mapping'])
        mapping_sha = content_sha(mapping)
        schema_sha = content_sha(input_schema)
        source_contract = self._source_contract(source)
        source_contract_sha = content_sha(source_contract)
        now = utcnow()
        binding_id = uuid.uuid4().hex
        with self.catalog._lock, self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('''SELECT binding_id FROM mh_data_bindings WHERE project_id=? AND owner_id=?
                AND model_id=? AND version=? AND source_kind='task_view' AND source_ref=? AND mapping_sha256=?''',
                (pid, owner, model_id, version, view_id, mapping_sha)).fetchone()
            if old:
                binding_id = old['binding_id']
            else:
                db.execute('''INSERT INTO mh_data_bindings(binding_id,project_id,owner_id,model_id,version,
                    source_kind,source_ref,source_sha256,source_lineage_sha256,source_contract_sha256,source_contract_json,
                    input_schema_sha256,mapping_sha256,mapping_json,status,created_at,updated_at)
                    VALUES(?,?,?,?,?,'task_view',?,?,?,?,?,?,?,?,'active',?,?)''',
                    (binding_id, pid, owner, model_id, version, view_id, source['data_sha256'],
                     source['lineage_sha256'], source_contract_sha, json_text(source_contract), schema_sha,
                     mapping_sha, json_text(mapping), now, now))
        return self.get(pid, binding_id)

    @staticmethod
    def _public_binding(row: dict) -> dict:
        return {k: row[k] for k in ('binding_id', 'model_id', 'version', 'source_kind', 'source_ref',
                                    'source_sha256', 'source_lineage_sha256', 'source_contract_sha256',
                                    'input_schema_sha256', 'mapping_sha256', 'status', 'created_at', 'updated_at')}

    def list(self, pid: str, limit: int = 50) -> dict:
        owner = self._actor(pid, write=False)
        if not 1 <= limit <= 200:
            raise FoundationError('Invalid model binding limit')
        with self.catalog._db() as db:
            rows = db.execute('SELECT * FROM mh_data_bindings WHERE project_id=? AND owner_id=? ORDER BY created_at DESC LIMIT ?',
                              (pid, owner, limit)).fetchall()
        return {'items': [self._public_binding(dict(x)) for x in rows]}

    def get(self, pid: str, binding_id: str) -> dict:
        owner = self._actor(pid, write=False)
        with self.catalog._db() as db:
            row = db.execute('SELECT * FROM mh_data_bindings WHERE project_id=? AND binding_id=? AND owner_id=?',
                             (pid, binding_id, owner)).fetchone()
        if row is None:
            raise KeyError('Model data binding not found')
        result = self._public_binding(dict(row))
        result['mapping'] = json.loads(row['mapping_json'])
        source = self._source(pid, row['source_ref'])
        if source['data_sha256'] != row['source_sha256'] or source['lineage_sha256'] != row['source_lineage_sha256']:
            raise FoundationError('Bound TaskView source or lineage has changed; create a new binding to a new immutable version')
        source_contract = self._source_contract(source)
        if content_sha(source_contract) != row['source_contract_sha256'] or json.loads(row['source_contract_json']) != source_contract:
            raise FoundationError('Bound DatasetBundle/DataContract lineage has changed; create a new binding')
        info, input_schema = self._model_contract(pid, row['model_id'], row['version'])
        if content_sha(input_schema) != row['input_schema_sha256']:
            raise FoundationError('Model input contract changed; the binding is invalid')
        if content_sha(result['mapping']) != row['mapping_sha256']:
            raise FoundationError('Model data binding mapping checksum mismatch')
        result.update({'source_row_count': source['row_count'], 'source_columns': source['columns'],
                       'source_bundle_id': source['bundle_id'], 'source_compiler_version': source.get('compiler_version'),
                       'source_contract': source_contract,
                       'model_name': info['manifest']['metadata']['name'],
                       'model_input_schema_sha256': row['input_schema_sha256']})
        return result

    def _encode_rows(self, pid: str, binding: dict, source: dict, rows: list[dict], *,
                     offset: int, parameters: dict, input_schema: dict | None = None):
        mapping = binding['mapping']
        if input_schema is None:
            _info, input_schema = self._model_contract(pid, binding['model_id'], binding['version'])
        feature_properties = input_schema['properties']['features']['properties']
        if not rows or offset < 0 or offset >= source['row_count']:
            raise FoundationError('No source rows remain at the requested model batch offset')
        features = {}
        for feature, column in mapping['feature_map'].items():
            item_schema = feature_properties[feature]['items']
            features[feature] = [_parse_cell(row.get(column), item_schema, feature) for row in rows]
        input_properties = input_schema.get('properties', {})
        model_input = {'features': features}
        if 'index' in input_properties:
            column = mapping['sample_id_column']
            model_input['index'] = [str(row.get(column) or '') for row in rows]
        if 'schema' in input_properties:
            schema_doc = {'feature_map': mapping['feature_map'], 'source_kind': 'task_view'}
            schema_props = input_properties['schema'].get('properties', {})
            if input_properties['schema'].get('additionalProperties') is False:
                schema_doc = {k: v for k, v in schema_doc.items() if k in schema_props}
            model_input['schema'] = schema_doc
        metadata_rows = []
        for row in rows:
            source_row = row.get(mapping['source_row_column']) if mapping.get('source_row_column') else None
            try:
                source_row = int(source_row) if source_row not in (None, '') else None
            except ValueError as exc:
                raise FoundationError('source_row_column must contain integer row positions') from exc
            metadata_rows.append({
                'sample_id': str(row.get(mapping['sample_id_column']) or ''),
                'entity': row.get(mapping['entity_column']) if mapping.get('entity_column') else None,
                'decision_at': row.get(mapping['decision_time_column']) if mapping.get('decision_time_column') else None,
                'target_at': row.get(mapping['target_time_column']) if mapping.get('target_time_column') else None,
                'actual': _number_or_none(row.get(mapping['actual_column']) if mapping.get('actual_column') else None, 'actual'),
                'source_row': source_row,
                'horizon': mapping['horizon'],
                'unit': mapping.get('unit'),
            })
        if 'metadata' in input_properties:
            meta_schema = input_properties['metadata']
            meta_props = meta_schema.get('properties', {})
            meta = {
                'entity_ids': [x['entity'] for x in metadata_rows],
                'decision_times': [x['decision_at'] for x in metadata_rows],
                'target_times': [x['target_at'] for x in metadata_rows],
            }
            if meta_schema.get('additionalProperties') is False:
                meta = {k: v for k, v in meta.items() if k in meta_props}
            model_input['metadata'] = meta
        try:
            jsonschema.validate(model_input, input_schema)
        except jsonschema.ValidationError as exc:
            raise FoundationError(f'Generated ModelBatch input does not satisfy model contract: {exc.message}') from exc
        request = {'request_id': f'binding-{uuid.uuid4().hex}', 'input': model_input,
                   'parameters': parameters, 'device': 'cpu'}
        provenance = {
            'binding_id': binding['binding_id'], 'source_kind': 'task_view',
            'source_ref': binding['source_ref'], 'source_data_sha256': binding['source_sha256'],
            'source_lineage_sha256': binding['source_lineage_sha256'],
            'source_contract_sha256': binding['source_contract_sha256'],
            'source_bundle_id': binding['source_bundle_id'],
            'mapping_sha256': binding['mapping_sha256'], 'row_offset': offset,
            'row_count': len(rows), 'rows': metadata_rows,
        }
        return {'request': request, 'provenance': provenance}, metadata_rows

    def _row_batch(self, pid: str, binding: dict, *, offset: int, limit: int, parameters: dict):
        binding = self.get(pid, binding['binding_id'])
        source = self._source(pid, binding['source_ref'])
        rows = []
        with source['path'].open('r', newline='', encoding='utf-8-sig') as stream:
            reader = csv.DictReader(stream)
            if reader.fieldnames != source['columns']:
                raise FoundationError('TaskView CSV columns differ from its signed manifest')
            for index, row in enumerate(reader):
                if index < offset:
                    continue
                if len(rows) >= limit:
                    break
                rows.append(row)
        expected_rows = min(limit, source['row_count'] - offset)
        if len(rows) != expected_rows:
            raise FoundationError('TaskView CSV row count differs from its signed manifest or requested preview')
        _info, input_schema = self._model_contract(pid, binding['model_id'], binding['version'])
        return self._encode_rows(pid, binding, source, rows, offset=offset,
                                 parameters=parameters, input_schema=input_schema)

    def preview(self, pid: str, binding_id: str, *, offset: int = 0, limit: int = 10) -> dict:
        if not 0 <= offset <= MAX_BINDING_ROWS or not 1 <= limit <= MAX_PREVIEW_ROWS:
            raise FoundationError(f'Preview offset/limit must be within 0..{MAX_BINDING_ROWS} and 1..{MAX_PREVIEW_ROWS}')
        binding = self.get(pid, binding_id)
        built, metadata = self._row_batch(pid, binding, offset=offset, limit=limit, parameters={})
        return {'binding_id': binding_id, 'offset': offset, 'rows': len(metadata),
                'input': built['request']['input'], 'row_metadata': metadata,
                'source_sha256': binding['source_sha256'], 'mapping_sha256': binding['mapping_sha256'],
                'device': 'cpu'}

    def _run_staging_dir(self, pid: str, run_id: str) -> Path:
        project_key = hashlib.sha256(pid.encode('utf-8')).hexdigest()[:20]
        root = (self.staging_root / project_key / run_id).resolve()
        if self.staging_root.resolve() not in root.parents:
            raise FoundationError('Invalid model binding staging path')
        return root

    def _chunk_payload_path(self, relative: str) -> Path:
        relative_text = str(relative)
        rel = PurePosixPath(relative_text)
        if ('\\' in relative_text or ':' in relative_text or '\x00' in relative_text or
                rel.is_absolute() or not rel.parts or any(part in ('', '.', '..') for part in rel.parts)):
            raise FoundationError('Invalid staged model chunk path')
        path = (self.staging_root / Path(*rel.parts)).resolve()
        if self.staging_root.resolve() not in path.parents:
            raise FoundationError('Staged model chunk escapes the Model Hub directory')
        return path

    @staticmethod
    def _append_child_job(existing_json: str, job_id: str) -> str:
        values = json.loads(existing_json or '[]')
        if job_id not in values:
            values.append(job_id)
        return json_text(values)

    def _dispatch_pending_locked(self, pid: str, binding_run_id: str, owner: str) -> dict:
        if self.jobs is None:
            from .model_jobs import ModelInferenceJobs
            self.jobs = ModelInferenceJobs(self.service)
        with self.catalog._db() as db:
            run = db.execute('''SELECT * FROM mh_binding_runs WHERE project_id=? AND binding_run_id=? AND owner_id=?''',
                             (pid, binding_run_id, owner)).fetchone()
            if run is None:
                raise KeyError('Model binding run not found')
            failed_count = db.execute('''SELECT COUNT(*) FROM mh_binding_chunks c
                JOIN mh_prediction_jobs j ON j.project_id=c.project_id AND j.job_id=c.child_job_id
                WHERE c.project_id=? AND c.binding_run_id=? AND j.status='failed' ''',
                (pid, binding_run_id)).fetchone()[0]
            if failed_count:
                db.execute("UPDATE mh_binding_runs SET status='failed',updated_at=? WHERE binding_run_id=?",
                           (utcnow(), binding_run_id))
                return {'dispatched': 0, 'status': 'failed'}
            if run['status'] in ('failed', 'cancelled', 'partially_cancelled', 'succeeded'):
                return {'dispatched': 0, 'status': run['status']}
            chunks = db.execute('''SELECT * FROM mh_binding_chunks WHERE project_id=? AND binding_run_id=?
                AND owner_id=? AND status='pending' ORDER BY chunk_index LIMIT ?''',
                (pid, binding_run_id, owner, MAX_BINDING_INFLIGHT_CHUNKS)).fetchall()
            inflight = db.execute('''SELECT COUNT(*) FROM mh_binding_chunks c JOIN mh_prediction_jobs j
                ON j.project_id=c.project_id AND j.job_id=c.child_job_id
                WHERE c.project_id=? AND c.binding_run_id=? AND j.status IN ('queued','running')''',
                (pid, binding_run_id)).fetchone()[0]
            global_active = db.execute("SELECT COUNT(*) FROM mh_prediction_jobs WHERE project_id=? AND status IN ('queued','running')",
                                       (pid,)).fetchone()[0]
        slots = min(MAX_BINDING_INFLIGHT_CHUNKS - int(inflight), 50 - int(global_active))
        if slots <= 0:
            return {'dispatched': 0, 'status': 'capacity_wait'}
        dispatched = 0
        with self.auth._owner(pid, owner):
            for chunk in chunks[:slots]:
                try:
                    payload_path = self._chunk_payload_path(chunk['payload_relpath'])
                    if not payload_path.is_file() or hash_file(payload_path) != chunk['payload_sha256']:
                        raise FoundationError(f'Staged input chunk {chunk["chunk_index"]} is missing or has a SHA256 mismatch')
                    request = json.loads(payload_path.read_text(encoding='utf-8'))
                    child = self.jobs.submit(pid, run['model_id'], run['version'], request)
                    child_status = child.get('status', 'queued')
                    with self.catalog._lock, self.catalog._db() as db:
                        db.execute('BEGIN IMMEDIATE')
                        db.execute('''UPDATE mh_binding_chunks SET status=?,child_job_id=?,dispatch_attempts=dispatch_attempts+1,
                            error=NULL,updated_at=? WHERE chunk_id=? AND status='pending' ''',
                            (child_status, child['job_id'], utcnow(), chunk['chunk_id']))
                        current = db.execute('SELECT child_jobs_json FROM mh_binding_runs WHERE binding_run_id=?',
                                             (binding_run_id,)).fetchone()
                        if current:
                            child_json = self._append_child_job(current['child_jobs_json'], child['job_id'])
                            db.execute('UPDATE mh_binding_runs SET child_jobs_json=?,status=?,updated_at=? WHERE binding_run_id=?',
                                       (child_json, 'queued', utcnow(), binding_run_id))
                    dispatched += 1
                except FoundationError as exc:
                    if 'queue is full' in str(exc).lower():
                        # Capacity pressure is backpressure, not a failed model
                        # chunk. Leave it pending for the next Worker poll.
                        break
                    with self.catalog._db() as db:
                        db.execute("UPDATE mh_binding_chunks SET status='failed',error=?,dispatch_attempts=dispatch_attempts+1,updated_at=? WHERE chunk_id=? AND status='pending'",
                                   (str(exc)[:1600], utcnow(), chunk['chunk_id']))
                except Exception as exc:
                    with self.catalog._db() as db:
                        db.execute("UPDATE mh_binding_chunks SET status='failed',error=?,dispatch_attempts=dispatch_attempts+1,updated_at=? WHERE chunk_id=? AND status='pending'",
                                   (str(exc)[:1600], utcnow(), chunk['chunk_id']))
        return {'dispatched': dispatched, 'status': 'queued'}

    def dispatch_pending(self, pid: str, binding_run_id: str) -> dict:
        owner = self._actor(pid)
        try:
            with catalog_startup_lock(self.dispatch_lock, timeout_seconds=0):
                # Recover reservations left by a process that exited while dispatching.
                with self.catalog._db() as db:
                    db.execute("UPDATE mh_binding_chunks SET status='pending',updated_at=? WHERE project_id=? AND binding_run_id=? AND status='dispatching' AND child_job_id IS NULL",
                               (utcnow(), pid, binding_run_id))
                return self._dispatch_pending_locked(pid, binding_run_id, owner)
        except TimeoutError:
            return {'dispatched': 0, 'status': 'dispatcher_busy'}

    def dispatch_pending_runs(self) -> int:
        # Dispatch bounded chunks for active binding runs after worker restarts and completions.
        with self.catalog._db() as db:
            rows = db.execute('''SELECT DISTINCT project_id,binding_run_id,owner_id FROM mh_binding_runs
                WHERE status IN ('submitting','queued','running') ORDER BY created_at LIMIT 100''').fetchall()
        dispatched = 0
        for row in rows:
            try:
                with self.auth._owner(row['project_id'], row['owner_id']):
                    result = self.dispatch_pending(row['project_id'], row['binding_run_id'])
                dispatched += int(result.get('dispatched', 0))
            except Exception:
                continue
        return dispatched

    def submit(self, pid: str, binding_id: str, *, parameters: dict | None = None, max_rows: int | None = None) -> dict:
        owner = self._actor(pid)
        binding = self.get(pid, binding_id)
        if parameters is None:
            parameters = {}
        if not isinstance(parameters, dict):
            raise FoundationError('Model parameters must be an object')
        try:
            parameters_raw = json.dumps(parameters, ensure_ascii=False, allow_nan=False).encode('utf-8')
        except (TypeError, ValueError) as exc:
            raise FoundationError('Model parameters must contain finite JSON values') from exc
        if len(parameters_raw) > 256 * 1024:
            raise FoundationError('Model parameters exceed 256 KiB')
        source = self._source(pid, binding['source_ref'])
        if (source['data_sha256'] != binding['source_sha256'] or
                source['lineage_sha256'] != binding['source_lineage_sha256'] or
                content_sha(self._source_contract(source)) != binding['source_contract_sha256']):
            raise FoundationError('TaskView snapshot or DataContract lineage changed before inference submission')
        total_rows = source['row_count']
        if max_rows is not None:
            if isinstance(max_rows, bool) or not isinstance(max_rows, int) or not 1 <= max_rows <= MAX_BINDING_ROWS:
                raise FoundationError(f'max_rows must be between 1 and {MAX_BINDING_ROWS}')
            total_rows = min(total_rows, max_rows)
        if not 1 <= total_rows <= MAX_BINDING_ROWS:
            raise FoundationError(f'TaskView rows must be between 1 and {MAX_BINDING_ROWS} for a single binding run')
        info = self.hub.get_version(pid, binding['model_id'], binding['version'])
        manifest = info['manifest']
        if self.jobs is None:
            from .model_jobs import ModelInferenceJobs
            self.jobs = ModelInferenceJobs(self.service)
        chunk_size = int(manifest['spec'].get('inference', {}).get('max_batch_size', 256))
        chunk_count = (total_rows + chunk_size - 1) // chunk_size
        if chunk_count > MAX_BINDING_CHUNKS:
            raise FoundationError(f'This binding requires {chunk_count} chunks; limit is {MAX_BINDING_CHUNKS}. Increase model max_batch_size or reduce max_rows.')
        run_id = uuid.uuid4().hex
        now = utcnow()
        with self.catalog._lock, self.catalog._db() as db:
            db.execute('''INSERT INTO mh_binding_runs(binding_run_id,project_id,owner_id,binding_id,model_id,version,
                source_ref,source_sha256,source_lineage_sha256,source_contract_sha256,mapping_sha256,status,
                total_rows,chunk_size,chunk_count,child_jobs_json,parameters_json,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,'staging',?,?,?,?,?,?,?)''',
                (run_id, pid, owner, binding_id, binding['model_id'], binding['version'], binding['source_ref'],
                 binding['source_sha256'], binding['source_lineage_sha256'], binding['source_contract_sha256'],
                 binding['mapping_sha256'], total_rows, chunk_size, chunk_count, '[]', json_text(parameters), now, now))
        run_dir = self._run_staging_dir(pid, run_id)
        chunk_dir = run_dir / 'chunks'
        chunk_dir.mkdir(parents=True, exist_ok=False)
        staged = []
        staged_bytes = 0
        try:
            _info, input_schema = self._model_contract(pid, binding['model_id'], binding['version'])
            offset = 0
            chunk_index = 0
            with source['path'].open('r', newline='', encoding='utf-8-sig') as stream:
                reader = csv.DictReader(stream)
                if reader.fieldnames != source['columns']:
                    raise FoundationError('TaskView CSV columns differ from its signed manifest')
                while offset < total_rows:
                    limit = min(chunk_size, total_rows - offset)
                    rows = []
                    for _ in range(limit):
                        row = next(reader, None)
                        if row is None:
                            break
                        rows.append(row)
                    if len(rows) != limit:
                        raise FoundationError('TaskView CSV ended before the signed row count')
                    built, _ = self._encode_rows(pid, binding, source, rows, offset=offset,
                                                 parameters=parameters, input_schema=input_schema)
                    built['provenance'].update({'binding_run_id': run_id, 'chunk_index': chunk_index,
                                                'chunk_count': chunk_count})
                    request = {**built['request'], '_timepilot': built['provenance']}
                    raw = json.dumps(request, ensure_ascii=False, allow_nan=False,
                                     separators=(',', ':')).encode('utf-8')
                    if len(raw) > MAX_INFERENCE_INPUT_BYTES:
                        raise FoundationError(f'Chunk {chunk_index + 1} exceeds the 8 MiB inference request limit; reduce model max_batch_size')
                    staged_bytes += len(raw)
                    if staged_bytes > MAX_BINDING_STAGED_BYTES:
                        raise FoundationError('Staged model inputs exceed the 512 MiB per-run limit; reduce max_rows or simplify the input features')
                    filename = f'{chunk_index:06d}.json'
                    payload_path = chunk_dir / filename
                    temporary = payload_path.with_suffix('.json.tmp')
                    temporary.write_bytes(raw)
                    os.replace(temporary, payload_path)
                    relative = payload_path.relative_to(self.staging_root).as_posix()
                    staged.append((uuid.uuid4().hex, chunk_index, offset, limit, relative,
                                   hashlib.sha256(raw).hexdigest()))
                    offset += limit
                    chunk_index += 1
                if max_rows is None and next(reader, None) is not None:
                    raise FoundationError('TaskView CSV contains more rows than its signed manifest')
            if hash_file(source['path']) != binding['source_sha256']:
                raise FoundationError('TaskView data.csv changed while model input chunks were being staged')
            with self.catalog._lock, self.catalog._db() as db:
                db.execute('BEGIN IMMEDIATE')
                db.executemany('''INSERT INTO mh_binding_chunks(chunk_id,project_id,owner_id,binding_run_id,
                    chunk_index,row_offset,row_count,payload_relpath,payload_sha256,status,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?,'pending',?,?)''',
                    [(chunk_id, pid, owner, run_id, index, row_offset, row_count, rel, sha, now, now)
                     for chunk_id, index, row_offset, row_count, rel, sha in staged])
                db.execute("UPDATE mh_binding_runs SET status='queued',updated_at=? WHERE binding_run_id=?",
                           (utcnow(), run_id))
        except Exception:
            import shutil
            shutil.rmtree(run_dir, ignore_errors=True)
            with self.catalog._lock, self.catalog._db() as db:
                db.execute("UPDATE mh_binding_runs SET status='failed',updated_at=? WHERE binding_run_id=?",
                           (utcnow(), run_id))
            raise
        self.dispatch_pending(pid, run_id)
        return self.get_run(pid, run_id)

    def _sync_chunk_statuses(self, pid: str, binding_run_id: str, owner: str) -> list[dict]:
        with self.catalog._lock, self.catalog._db() as db:
            rows = db.execute('''SELECT c.*,j.status AS job_status,j.result_run_id,j.error AS job_error,
                j.attempts AS job_attempts FROM mh_binding_chunks c LEFT JOIN mh_prediction_jobs j
                ON j.project_id=c.project_id AND j.job_id=c.child_job_id
                WHERE c.project_id=? AND c.binding_run_id=? AND c.owner_id=? ORDER BY c.chunk_index''',
                (pid, binding_run_id, owner)).fetchall()
            for row in rows:
                if row['child_job_id'] and row['job_status'] in ('queued','running','succeeded','failed','cancelled'):
                    status = row['job_status']
                    error = row['job_error']
                    if status != row['status'] or error != row['error']:
                        db.execute('UPDATE mh_binding_chunks SET status=?,error=?,updated_at=? WHERE chunk_id=?',
                                   (status, error, utcnow(), row['chunk_id']))
            return [dict(x) for x in rows]

    def get_run(self, pid: str, binding_run_id: str) -> dict:
        owner = self._actor(pid, write=False)
        with self.catalog._db() as db:
            row = db.execute('SELECT * FROM mh_binding_runs WHERE project_id=? AND binding_run_id=? AND owner_id=?',
                             (pid, binding_run_id, owner)).fetchone()
        if row is None:
            raise KeyError('Model binding run not found')
        record = dict(row)
        chunks = self._sync_chunk_statuses(pid, binding_run_id, owner)
        statuses = [x['job_status'] if x.get('child_job_id') and x.get('job_status') else x['status'] for x in chunks]
        child_ids = json.loads(record['child_jobs_json'] or '[]')
        legacy_states = []
        if not chunks:
            # Backward compatibility for binding runs created before v0.42.46,
            # when child jobs were recorded but staged chunk rows did not exist.
            for job_id in child_ids:
                with self.catalog._db() as db:
                    child_state = db.execute('SELECT status FROM mh_prediction_jobs WHERE project_id=? AND owner_id=? AND job_id=?',
                                             (pid, owner, job_id)).fetchone()
                if child_state:
                    legacy_states.append(child_state['status'])
            if record['status'] in ('succeeded', 'failed', 'cancelled', 'partially_cancelled'):
                status = record['status']
            elif legacy_states and len(legacy_states) == record['chunk_count'] and all(x == 'succeeded' for x in legacy_states):
                status = 'succeeded'
            elif any(x == 'failed' for x in legacy_states):
                status = 'failed'
            elif legacy_states and all(x == 'cancelled' for x in legacy_states):
                status = 'cancelled'
            elif any(x in ('running', 'succeeded') for x in legacy_states):
                status = 'running'
            elif legacy_states:
                status = 'queued'
            elif record['status'] == 'staging':
                status = 'staging'
            else:
                status = 'failed'
        elif len(chunks) != record['chunk_count']:
            status = 'failed'
        elif all(x == 'succeeded' for x in statuses):
            status = 'succeeded'
        elif any(x == 'failed' for x in statuses):
            status = 'failed'
        elif statuses and all(x == 'cancelled' for x in statuses):
            status = 'cancelled'
        elif any(x == 'cancelled' for x in statuses):
            status = 'partially_cancelled'
        elif any(x in ('running','succeeded','queued','dispatching') for x in statuses):
            status = 'running' if any(x in ('running','succeeded') for x in statuses) else 'queued'
        else:
            status = 'queued'
        children = []
        for job_id in child_ids:
            with self.catalog._db() as db:
                child = db.execute('SELECT job_id,status,phase,result_run_id,error,attempts FROM mh_prediction_jobs WHERE project_id=? AND owner_id=? AND job_id=?',
                                   (pid, owner, job_id)).fetchone()
            if child:
                children.append(dict(child))
        evidence = None
        if status == 'succeeded':
            evidence = content_sha({'binding_run_id': binding_run_id, 'binding_id': record['binding_id'],
                'source_sha256': record['source_sha256'], 'source_lineage_sha256': record['source_lineage_sha256'],
                'source_contract_sha256': record['source_contract_sha256'],
                'mapping_sha256': record['mapping_sha256'],
                'child_runs': sorted(x['result_run_id'] for x in children if x['result_run_id'])})
        with self.catalog._lock, self.catalog._db() as db:
            db.execute('UPDATE mh_binding_runs SET status=?,evidence_sha256=?,updated_at=? WHERE binding_run_id=?',
                       (status, evidence, utcnow(), binding_run_id))
        count_statuses = statuses if chunks else legacy_states
        counts = {name: sum(x == name for x in count_statuses) for name in ('pending','dispatching','queued','running','succeeded','failed','cancelled')}
        return {'binding_run_id': binding_run_id, 'binding_id': record['binding_id'],
                'model_id': record['model_id'], 'version': record['version'],
                'source_ref': record['source_ref'], 'source_sha256': record['source_sha256'],
                'source_lineage_sha256': record['source_lineage_sha256'],
                'source_contract_sha256': record['source_contract_sha256'],
                'mapping_sha256': record['mapping_sha256'], 'status': status,
                'total_rows': record['total_rows'], 'chunk_size': record['chunk_size'],
                'chunk_count': record['chunk_count'], 'completed_chunks': counts['succeeded'],
                'failed_chunks': counts['failed'], 'pending_chunks': counts['pending'],
                'queued_chunks': counts['queued'], 'running_chunks': counts['running'],
                'cancelled_chunks': counts['cancelled'], 'jobs': children, 'evidence_sha256': evidence,
                'created_at': record['created_at'], 'updated_at': record['updated_at']}

    def cancel_run(self, pid: str, binding_run_id: str) -> dict:
        run = self.get_run(pid, binding_run_id)
        if run['status'] not in ('queued', 'running'):
            raise FoundationError(f'Binding run cannot be cancelled from status {run["status"]}')
        if self.jobs is None:
            from .model_jobs import ModelInferenceJobs
            self.jobs = ModelInferenceJobs(self.service)
        owner = self._actor(pid)
        with self.catalog._db() as db:
            chunks = db.execute('SELECT * FROM mh_binding_chunks WHERE project_id=? AND binding_run_id=? AND owner_id=?',
                                (pid, binding_run_id, owner)).fetchall()
        with self.auth._owner(pid, owner):
            for chunk in chunks:
                if chunk['status'] == 'pending':
                    with self.catalog._db() as db:
                        db.execute("UPDATE mh_binding_chunks SET status='cancelled',updated_at=? WHERE chunk_id=? AND status='pending'",
                                   (utcnow(), chunk['chunk_id']))
                elif chunk['child_job_id']:
                    try:
                        child = self.jobs.get(pid, chunk['child_job_id'])
                        if child['status'] == 'queued':
                            self.jobs.cancel(pid, chunk['child_job_id'])
                    except (KeyError, FoundationError):
                        pass
        return self.get_run(pid, binding_run_id)

    def retry_run(self, pid: str, binding_run_id: str) -> dict:
        run = self.get_run(pid, binding_run_id)
        if run['status'] not in ('failed', 'partially_cancelled', 'cancelled'):
            raise FoundationError(f'Binding run cannot be retried from status {run["status"]}')
        owner = self._actor(pid)
        with self.catalog._lock, self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE mh_binding_chunks SET status='pending',child_job_id=NULL,error=NULL,updated_at=? WHERE project_id=? AND binding_run_id=? AND owner_id=? AND status IN ('failed','cancelled') AND dispatch_attempts < 3",
                       (utcnow(), pid, binding_run_id, owner))
            db.execute("UPDATE mh_binding_runs SET status='queued',evidence_sha256=NULL,updated_at=? WHERE project_id=? AND binding_run_id=? AND owner_id=?",
                       (utcnow(), pid, binding_run_id, owner))
        self.dispatch_pending(pid, binding_run_id)
        return self.get_run(pid, binding_run_id)

    def list_runs(self, pid: str, limit: int = 50) -> dict:
        owner = self._actor(pid, write=False)
        if not 1 <= limit <= 200:
            raise FoundationError('Invalid binding run limit')
        with self.catalog._db() as db:
            rows = db.execute('SELECT binding_run_id FROM mh_binding_runs WHERE project_id=? AND owner_id=? ORDER BY created_at DESC LIMIT ?',
                              (pid, owner, limit)).fetchall()
        return {'items': [self.get_run(pid, x['binding_run_id']) for x in rows]}

    def result_bundle(self, pid: str, binding_run_id: str) -> dict:
        run = self.get_run(pid, binding_run_id)
        if run['status'] != 'succeeded':
            raise FoundationError('Only fully succeeded model binding runs can enter Result Workbench')
        binding = self.get(pid, run['binding_id'])
        source = self._source(pid, run['source_ref'])
        if source['data_sha256'] != run['source_sha256']:
            raise FoundationError('Bound source data changed after inference')
        rows = []
        lineages = {}
        chunk_ranges = []
        chunk_indexes = set()
        child_run_ids = [x['result_run_id'] for x in run['jobs'] if x.get('result_run_id')]
        child_by_run = {x['result_run_id']: x for x in run['jobs'] if x.get('result_run_id')}
        for child_run_id in child_run_ids:
            with self.catalog._db() as db:
                record = db.execute('SELECT * FROM mh_prediction_runs WHERE project_id=? AND owner_id=? AND run_id=? AND status=?',
                                    (pid, self._actor(pid, write=False), child_run_id, 'success')).fetchone()
            if record is None:
                raise FoundationError('A successful binding child has no successful prediction receipt')
            child_job = child_by_run.get(child_run_id)
            if child_job is None:
                raise FoundationError('Prediction receipt is not linked to a child inference job')
            with self.catalog._db() as db:
                job_record = db.execute('SELECT request_json FROM mh_prediction_jobs WHERE project_id=? AND owner_id=? AND job_id=?',
                                        (pid, self._actor(pid, write=False), child_job['job_id'])).fetchone()
            if job_record is None or job_record['request_json'] != record['request_json']:
                raise FoundationError('Prediction receipt request differs from its queued inference job')
            request = json.loads(record['request_json'])
            output = json.loads(record['output_json'])
            output_sha = hashlib.sha256(json.dumps(output, ensure_ascii=False, allow_nan=False,
                                                   sort_keys=True).encode('utf-8')).hexdigest()
            if output_sha != record['output_sha256']:
                raise FoundationError('Prediction output checksum mismatch')
            provenance = request.get('_timepilot')
            if not isinstance(provenance, dict):
                raise FoundationError('Prediction receipt has no Model Hub binding provenance')
            expected = {'binding_id': run['binding_id'], 'binding_run_id': binding_run_id,
                        'source_ref': run['source_ref'], 'source_data_sha256': run['source_sha256'],
                        'source_lineage_sha256': run['source_lineage_sha256'],
                        'source_contract_sha256': run['source_contract_sha256'],
                        'source_bundle_id': binding['source_bundle_id'],
                        'mapping_sha256': run['mapping_sha256']}
            if any(provenance.get(k) != v for k, v in expected.items()):
                raise FoundationError('Prediction receipt provenance does not match binding run')
            predictions = output.get('predictions')
            meta_rows = provenance.get('rows')
            row_offset = provenance.get('row_offset')
            row_count = provenance.get('row_count')
            chunk_index = provenance.get('chunk_index')
            if (not isinstance(row_offset, int) or not isinstance(row_count, int) or
                    not isinstance(chunk_index, int) or provenance.get('chunk_count') != run['chunk_count']):
                raise FoundationError('Prediction chunk provenance is incomplete')
            if row_count != len(meta_rows or []) or not isinstance(predictions, list) or len(predictions) != len(meta_rows):
                raise FoundationError('Numeric prediction count differs from bound source row count')
            if chunk_index in chunk_indexes or row_offset < 0 or row_offset + row_count > run['total_rows']:
                raise FoundationError('Duplicate or out-of-range prediction chunk provenance')
            chunk_indexes.add(chunk_index)
            chunk_ranges.append((row_offset, row_offset + row_count, chunk_index))
            for item, prediction in zip(meta_rows, predictions):
                if isinstance(prediction, bool) or not isinstance(prediction, (int, float)) or not math.isfinite(float(prediction)):
                    raise FoundationError('Model output contains a non-finite or non-numeric forecast')
                sample_id = str(item.get('sample_id') or '')
                if not sample_id:
                    raise FoundationError('Bound TaskView row has no sample identity')
                row = {
                    'scope': 'external_model_inference', 'prediction_kind': 'numeric_forecast',
                    'model': f"{run['model_id']}@{run['version']}", 'variant': None, 'fold': None,
                    'sample_id': sample_id, 'entity': item.get('entity'), 'decision_at': item.get('decision_at'),
                    'event_at': None, 'target_at': item.get('target_at'), 'horizon': item.get('horizon'),
                    'actual': item.get('actual'), 'prediction': float(prediction),
                    'source_row': item.get('source_row'), 'source_row_sha256': run['source_sha256'],
                    'unit': item.get('unit'),
                }
                if sample_id in lineages:
                    raise FoundationError('Duplicate sample identity across model inference chunks')
                rows.append(row)
                lineages[sample_id] = {'source_kind': 'task_view', 'view_id': run['source_ref'],
                    'source_data_sha256': run['source_sha256'],
                    'source_lineage_sha256': run['source_lineage_sha256'],
                    'source_contract_sha256': run['source_contract_sha256'],
                    'source_bundle_id': provenance.get('source_bundle_id'),
                    'source_compiler_version': binding['source_compiler_version'],
                    'binding_id': run['binding_id'], 'binding_run_id': binding_run_id,
                    'mapping_sha256': run['mapping_sha256'],
                    'model_id': run['model_id'], 'version': run['version'],
                    'run_id': child_run_id, 'source_row': item.get('source_row'),
                    'sample_id': sample_id, 'entity': item.get('entity'),
                    'decision_at': item.get('decision_at'), 'target_at': item.get('target_at'),
                    'actual': item.get('actual'), 'prediction': float(prediction)}
        if len(rows) != run['total_rows']:
            raise FoundationError('Aggregated prediction rows do not match binding run row count')
        cursor = 0
        for start, end, _chunk_index in sorted(chunk_ranges):
            if start != cursor or end <= start:
                raise FoundationError('Prediction chunks contain a gap or overlap in source row coverage')
            cursor = end
        if cursor != run['total_rows'] or len(chunk_indexes) != run['chunk_count']:
            raise FoundationError('Prediction chunks do not cover the complete bound TaskView')
        manifest = {'format': 'model-hub-binding-result-v1', 'binding_run_id': binding_run_id,
                    'binding_id': binding['binding_id'], 'model_id': run['model_id'], 'version': run['version'],
                    'source_ref': run['source_ref'], 'source_sha256': run['source_sha256'],
                    'source_bundle_id': binding['source_bundle_id'],
                    'source_compiler_version': binding['source_compiler_version'],
                    'source_lineage_sha256': run['source_lineage_sha256'],
                    'source_contract_sha256': run['source_contract_sha256'],
                    'mapping_sha256': run['mapping_sha256'], 'rows': len(rows),
                    'child_runs': sorted(child_run_ids)}
        evidence_sha = content_sha(manifest)
        if run.get('evidence_sha256') and run['evidence_sha256'] != content_sha({
            'binding_run_id': binding_run_id, 'binding_id': run['binding_id'],
            'source_sha256': run['source_sha256'], 'source_lineage_sha256': run['source_lineage_sha256'],
            'source_contract_sha256': run['source_contract_sha256'],
            'mapping_sha256': run['mapping_sha256'], 'child_runs': sorted(child_run_ids)}):
            raise FoundationError('Binding run evidence checksum mismatch')
        return {'manifest': manifest, 'evidence_sha256': evidence_sha, 'rows': rows, 'lineages': lineages}

    def lineage(self, pid: str, binding_run_id: str, sample_id: str) -> dict:
        bundle = self.result_bundle(pid, binding_run_id)
        item = bundle['lineages'].get(sample_id)
        if item is None:
            raise KeyError('Prediction sample not found in model binding run')
        self.service.view(pid, item['view_id'])
        return {'manifest': bundle['manifest'], 'evidence_sha256': bundle['evidence_sha256'], 'prediction_lineage': item}
