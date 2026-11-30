"""Project-scoped immutable semantic revisions, bundles, and task-view snapshots.

Additive SQLite tables only. Each read revalidates the original asset's
project membership and signed CSV bytes through DataPlatform._physical().
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import tempfile
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from .contracts import (AssetSemantic, DatasetBundleInput, TaskViewInput,
                        FoundationError, WorkflowDraftInput, content_sha)
from .inference import preview_csv
from .task_views import compile_task_view, read_verified_csv, COMPILER_VERSION
from .temporal import parse_time
from .audit_index import MAX_AUDIT_ROWS, audit_indices
from timepilot.project_migrations import catalog_startup_lock


def feature_profile(result):
    # All fields below are already compiled predictors, never the current Y.
    from timepilot.distribution_profile import profile_values
    reserved={'sample_id','source_row','entity_id','decision_at','target_at','target','label_mature_at','feature_available_at'}
    output=[]
    for col in result['columns']:
        if col in reserved:continue
        values=[row.get(col) for row in result['rows']]
        p=profile_values(values,role='measurement',physical_type='number',reviewed=True)
        output.append({'name':col,'rows':p['rows'],'missing':p['missing'],'numeric_count':p['numeric_count'],
                       'non_numeric':p['invalid_numeric_count'],'constant_numeric':p['shape']=='constant' and not p['invalid_numeric_count'],
                       'missing_rate':round(p['missing_rate'],6) if p['missing_rate'] is not None else None,
                       'distribution':p})
    return output


def utcnow():
    return datetime.now(timezone.utc).isoformat()


def json_text(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)


def hash_file(path: Path):
    h=hashlib.sha256()
    with path.open('rb') as src:
        for chunk in iter(lambda:src.read(1024*1024),b''):
            h.update(chunk)
    return h.hexdigest()


class DataFoundationService:
    def __init__(self,catalog,platform):
        self.catalog=catalog
        self.platform=platform
        self.root=Path(catalog.home)/'data_foundation'
        self.root.mkdir(parents=True,exist_ok=True)
        with self.catalog._lock, self.catalog._db() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS df_asset_semantics(
              project_id TEXT NOT NULL, asset_id TEXT NOT NULL, version_id TEXT NOT NULL,
              semantic_sha256 TEXT NOT NULL, source_sha256 TEXT NOT NULL,
              document TEXT NOT NULL, created_at TEXT NOT NULL,
              PRIMARY KEY(project_id,asset_id,version_id,semantic_sha256));
            CREATE INDEX IF NOT EXISTS idx_df_sem_project ON df_asset_semantics(project_id,asset_id);
            CREATE TABLE IF NOT EXISTS df_dataset_bundles(
              project_id TEXT NOT NULL, bundle_id TEXT NOT NULL, document_sha256 TEXT NOT NULL,
              document TEXT NOT NULL, created_at TEXT NOT NULL,
              PRIMARY KEY(project_id,bundle_id));
            CREATE TABLE IF NOT EXISTS df_workflow_drafts(
              project_id TEXT NOT NULL PRIMARY KEY, revision INTEGER NOT NULL,
              state_sha256 TEXT NOT NULL, document TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS df_task_views(
              project_id TEXT NOT NULL, view_id TEXT NOT NULL, bundle_id TEXT NOT NULL,
              spec_sha256 TEXT NOT NULL, source_snapshot_sha256 TEXT NOT NULL,
              data_sha256 TEXT NOT NULL, lineage_sha256 TEXT NOT NULL,
              document TEXT NOT NULL, created_at TEXT NOT NULL,
              PRIMARY KEY(project_id,view_id));
            ''')

        from .standardization import initialize
        initialize(self)
        from .entity_mappings import initialize as initialize_mappings
        initialize_mappings(self)
        from .quality_review import initialize as initialize_quality_reviews
        initialize_quality_reviews(self)

    def _source(self,pid,aid,version):
        self.catalog.get(pid)
        if aid.startswith('series:'):
            # A compatibility reference to the ORIGINAL immutable smart-import
            # version. No re-upload, copy, global lookup or implicit approval.
            legacy_id=aid.removeprefix('series:')
            link=self.catalog.require_asset(pid,legacy_id)
            if link['version_id'] != version:
                raise FoundationError('Legacy series version is not pinned in this project')
            asset=self.catalog.assets.asset(legacy_id)
            import_id=asset['import_id']
            version_meta=self.catalog.imports.version(import_id,version)
            path=self.catalog.imports.version_file(import_id,version)
            with path.open(newline='',encoding='utf-8-sig') as stream:
                columns=next(csv.reader(stream),[])
            from timepilot.smart_import import CSV_COLUMNS
            if columns != list(CSV_COLUMNS):
                raise FoundationError('Legacy series CSV schema differs from canonical signed columns')
            digest=version_meta['sha256']
            row_count=version_meta['counts']['output_rows']
            ver={'version_id':version,'data_sha256':digest}
            meta={'data_sha256':digest,'columns':[{'name':name} for name in columns],
                  'row_count':row_count,'source_file':asset['name'],
                  'legacy_source':{'asset_id':legacy_id,'import_id':import_id,
                                   'recipe_sha256':version_meta.get('recipe_sha256'),
                                   'warnings':version_meta.get('warnings',[])}}
        else:
            _,ver,meta,path=self.platform._physical(pid,aid,version)
        if ver['version_id']!=version or not path.is_file():
            raise FoundationError('Source version not found or not pinned')
        if meta['data_sha256']!=ver['data_sha256']:
            raise FoundationError('Source asset directory and physical version disagree')
        return {'version':ver,'manifest':meta,'path':path,
                'columns':[f['name'] for f in meta['columns']]}


    def _verify_draft_refs(self, pid: str, state: WorkflowDraftInput) -> list[dict]:
        assets=[]
        for row in state.reviewed:
            binding=row.binding
            semantic,_,_=self.semantic(pid,binding.asset_id,binding.version_id,binding.semantic_sha256)
            assets.append({'binding':binding.model_dump(mode='json'),
                           'label':row.label or binding.asset_id,
                           'semantic':semantic.model_dump(mode='json')})
        if state.bundle_id:
            bundle=self.bundle(pid,state.bundle_id)
            bound={(x['alias'],x['asset_id'],x['version_id'],x['semantic_sha256'])
                   for x in bundle['assets']}
            if bound!={(x['binding']['alias'],x['binding']['asset_id'],x['binding']['version_id'],x['binding']['semantic_sha256']) for x in assets}:
                raise FoundationError('Saved draft bundle bindings differ from reviewed asset references')
        if state.view_id:
            snapshot=self.view(pid,state.view_id)
            if snapshot['bundle_id']!=state.bundle_id:
                raise FoundationError('Draft TaskView does not belong to its saved bundle')
        return assets

    def get_workflow_draft(self,pid):
        self.catalog.get(pid)
        with self.catalog._db() as db:
            saved=db.execute('SELECT revision,state_sha256,document FROM df_workflow_drafts WHERE project_id=?',
                             (pid,)).fetchone()
        if not saved:
            return {'status':'empty','revision':0,'reviewed':[],'relations':[],
                    'bundle_id':None,'view_id':None,'task':None,'stage':1,'model':None}
        document=json.loads(saved['document'])
        if content_sha(document)!=saved['state_sha256']:
            raise FoundationError('Workflow draft signature mismatch; restoration rejected')
        state=WorkflowDraftInput.model_validate(document)
        restored=self._verify_draft_refs(pid,state)
        # Older signed drafts can contain a confirmation flag. Read the choices,
        # but never revive a human approval after navigation/reload.
        task=state.task.model_dump(mode='json') if state.task else None
        if task is not None:
            task['confirmed']=False
        return {'status':'restored','revision':saved['revision'],'reviewed':restored,
                'relations':[r.model_dump(mode='json') for r in state.relations],
                'bundle_id':state.bundle_id,'view_id':state.view_id,
                'task':task,
                'stage':state.stage,
                'model':state.model.model_dump(mode='json') if state.model else None}

    def save_workflow_draft(self,pid,state:WorkflowDraftInput):
        self.catalog.writable(pid)
        self._verify_draft_refs(pid,state)
        document=state.model_dump(mode='json',exclude={'expected_revision'})
        # Compatible with old draft payloads, but only unapproved choices persist.
        if document.get('task') is not None:
            document['task']['confirmed']=False
        signature=content_sha(document)
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            current=db.execute('SELECT revision FROM df_workflow_drafts WHERE project_id=?',
                               (pid,)).fetchone()
            revision=current['revision'] if current else 0
            if (state.expected_revision is None and revision>0) or (
                    state.expected_revision is not None and state.expected_revision!=revision):
                raise FoundationError('Workflow draft changed in another session; refresh before overwriting')
            db.execute("""INSERT INTO df_workflow_drafts
                (project_id,revision,state_sha256,document,updated_at) VALUES(?,?,?,?,?)
                ON CONFLICT(project_id) DO UPDATE SET revision=excluded.revision,
                state_sha256=excluded.state_sha256,document=excluded.document,
                updated_at=excluded.updated_at""",
                (pid,revision+1,signature,json_text(document),utcnow()))
        return {'status':'saved','revision':revision+1,'state_sha256':signature}

    def delete_workflow_draft(self,pid):
        self.catalog.writable(pid)
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('DELETE FROM df_workflow_drafts WHERE project_id=?',(pid,))
        return {'status':'cleared'}

    def inspect(self,pid,aid,version):
        source=self._source(pid,aid,version)
        from .standardization import output_run, get_run
        standardized=None
        run_id=output_run(self,pid,aid,version)
        if run_id:
            standardized=get_run(self,pid,run_id)
            if standardized['status']!='published':
                raise FoundationError('Standardization not yet published; retry its signed plan')
            sem,_,_=self.semantic(pid,aid,version,standardized['semantic_sha256'])
            standardized={'run_id':run_id,'semantic_sha256':standardized['semantic_sha256'],
                          'semantic':sem.model_dump(mode='json'),'quality':standardized['quality'],
                          'scope':standardized.get('scope','standard'),'inference_target':standardized.get('inference_target'),
                          'no_label_rows':standardized.get('no_label_rows',0)}
        preview=preview_csv(source['path'])
        fields=[{'source_column':f['name'],'physical_type':f['physical_type']}
                for f in preview['fields']]
        legacy=source['manifest'].get('legacy_source')
        if legacy:
            # A truthful preflight on the complete signed legacy version.
            # Missing publication records cannot be silently assumed known.
            missing=0
            scanned=0
            with source['path'].open(newline='',encoding='utf-8-sig') as stream:
                for scanned,record in enumerate(csv.DictReader(stream),1):
                    if scanned>300000:
                        raise FoundationError('Legacy publication preflight exceeds audited 300k row limit')
                    if not str(record.get('available_at') or '').strip():
                        missing+=1
            if scanned != source['manifest']['row_count']:
                raise FoundationError('Legacy source row count changed during preflight')
            if hash_file(source['path']) != source['version']['data_sha256']:
                raise FoundationError('Legacy source changed during publication preflight')
            legacy={**legacy,'publication_missing_rows':missing,
                    'publication_review_required':bool(missing),
                    'model_view_row_limit_exceeded':scanned>20000,
                    'source_kind':'forecast_series','read_only':True}
        return {'asset_id':aid,'version_id':version,'source_sha256':source['version']['data_sha256'],
                'row_count':source['manifest']['row_count'], 'suggestions':preview,
                'legacy_series':legacy,'standardized':standardized,
                'semantic_draft':{'asset_id':aid,'version_id':version,
                                  'shapes':[p['shape'] for p in preview['shapes']['proposals']],
                                  'fields':fields,'availability':'unknown','confirmed':False},
                'next_step':'请确认实体键、时间可用性、字段语义及必要关系后冻结标准版本'}

    def register_semantic(self,pid,sem:AssetSemantic,*,standardization_run_id=None,inference_target=None):
        self.catalog.writable(pid)
        if not sem.confirmed:raise FoundationError('Semantic revision must be reviewed and confirmed')
        source=self._source(pid,sem.asset_id,sem.version_id)
        from .standardization import output_run, verify_binding
        bound=output_run(self,pid,sem.asset_id,sem.version_id)
        if standardization_run_id:
            receipt=verify_binding(self,pid,sem,standardization_run_id)
            if receipt['plan'].get('inference_target')!=inference_target:
                raise FoundationError('Inference-only target differs from signed standardization receipt')
        elif sem.enterprise_contract_sha256 or bound:
            raise FoundationError('Use the signed standardization publication flow; arbitrary contract hashes or changes to a standard asset are not accepted')
        if set(x.source_column for x in sem.fields)!=set(source['columns']):
            raise FoundationError('Confirmed semantic fields must cover exactly the signed source columns')
        if [f.source_column for f in sem.fields]!=source['columns']:
            raise FoundationError('Semantic field order must match the immutable source schema')
        inference_clocks=set();missing_targets=0
        if inference_target is not None:
            from .temporal import inference_outcome_clocks
            inference_clocks=inference_outcome_clocks(sem,inference_target)
        if source['manifest']['row_count'] > MAX_AUDIT_ROWS:
            raise FoundationError('Confirmed key/time scan exceeds 1,000,000 rows; no partial audit')
        clocks={c for c in (sem.event_time,sem.known_at,sem.valid_from,sem.label_mature_at,
            sem.consumer_received_at,sem.revision_known_at,sem.issued_at) if c}
        clocks.update(f.available_at_column for f in sem.fields if f.available_at_column)
        scanned=0
        with audit_indices(source['manifest']['row_count'], directory=self.root) as index, source['path'].open(newline='',encoding='utf-8-sig') as stream:
            seen=index('primary')
            reader=csv.DictReader(stream)
            if reader.fieldnames!=source['columns']:
                raise FoundationError('Physical columns differ from asset manifest')
            for scanned,record in enumerate(reader,1):
                if scanned>MAX_AUDIT_ROWS or scanned>source['manifest']['row_count']:
                    raise FoundationError('Confirmed key/time scan exceeds signed row count or 1,000,000-row limit')
                if None in record or any(v is None for v in record.values()):
                    raise FoundationError(f'Invalid CSV column count at row {scanned}')
                no_target=inference_target is not None and not str(record.get(inference_target) or '').strip()
                if no_target:missing_targets+=1
                for field in sem.fields:
                    val=record.get(field.source_column)
                    empty=val is None or not str(val).strip()
                    optional_outcome=no_target and field.source_column in ({inference_target}|inference_clocks)
                    if empty and not field.nullable and not optional_outcome:
                        raise FoundationError(f'Non-null field {field.source_column} empty at row {scanned}')
                    if empty:continue
                    if field.physical_type in ('number','float','integer','decimal'):
                        try: number=Decimal(str(val).replace(',',''))
                        except InvalidOperation as exc:
                            raise FoundationError(f'Non-numeric {field.source_column} at row {scanned}') from exc
                        if not number.is_finite() or (field.physical_type=='integer' and number!=int(number)):
                            raise FoundationError(f'Invalid numeric {field.source_column} at row {scanned}')
                    if field.physical_type=='boolean' and str(val).strip().lower() not in ('true','false','1','0'):
                        raise FoundationError(f'Invalid boolean {field.source_column} at row {scanned}')
                if sem.primary_key:
                    key=tuple(record.get(k) for k in sem.primary_key)
                    if any(v is None or not str(v).strip() for v in key):
                        raise FoundationError(f'Empty primary key at row {scanned}')
                    if not seen.add_if_new(key):
                        raise FoundationError(f'Duplicate primary key at row {scanned}')
                if sem.entity_key and not str(record.get(sem.entity_key) or '').strip():
                    raise FoundationError(f'Null entity key at row {scanned}')
                if 'edge' in sem.shapes and any(not str(record.get(k) or '').strip()
                    for k in (sem.edge_source,sem.edge_target,sem.edge_relation)):
                    raise FoundationError(f'Invalid graph endpoint or relation at row {scanned}')
                if 'hierarchy' in sem.shapes and any(not str(record.get(k) or '').strip()
                    for k in (sem.hierarchy_parent,sem.hierarchy_child)):
                    raise FoundationError(f'Invalid hierarchy endpoint at row {scanned}')
                for field in clocks:
                    if no_target and field in inference_clocks and not str(record.get(field) or '').strip():continue
                    parse_time(record.get(field),sem.time_zone,name=field)
                if sem.valid_from:
                    from .temporal import parse_validity_interval
                    start,end=parse_validity_interval(record,sem)
                    if end<=start:
                        raise FoundationError(f'Invalid effective interval at row {scanned}')
        if hash_file(source['path'])!=source['version']['data_sha256']:
            raise FoundationError('Source changed while semantic audit was running')
        if scanned!=source['manifest']['row_count']:
            raise FoundationError('Source row count changed during semantic validation')
        document={'semantic':sem.model_dump(mode='json'),
                  'source_sha256':source['version']['data_sha256'],
                  'columns_sha256':content_sha(source['columns']),
                  'row_count':scanned,'audit':{'scope':'all_rows',
                                               'unique_primary_key_checked':bool(sem.primary_key),
                                               'timestamp_columns_checked':bool(sem.event_time or sem.known_at)}}
        if inference_target is not None:
            if not missing_targets:raise FoundationError('Inference-only source requires at least one missing target')
            document['audit'].update(inference_target=inference_target,no_label_rows=missing_targets,optional_outcome_clocks=sorted(inference_clocks))
        if standardization_run_id:
            document['standardization_run_id']=standardization_run_id
        digest=content_sha(document)
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('''INSERT OR IGNORE INTO df_asset_semantics
               (project_id,asset_id,version_id,semantic_sha256,source_sha256,document,created_at)
               VALUES(?,?,?,?,?,?,?)''',(pid,sem.asset_id,sem.version_id,digest,
                  source['version']['data_sha256'],json_text(document),utcnow()))
        return {'asset_id':sem.asset_id,'version_id':sem.version_id,
                'semantic_sha256':digest,'source_sha256':document['source_sha256'],
                'checked_rows':scanned,'scope':'all_rows','status':'confirmed'}

    def semantic(self,pid,aid,version,digest):
        self.catalog.get(pid)
        with self.catalog._db() as db:
            row=db.execute('''SELECT document FROM df_asset_semantics WHERE project_id=?
                 AND asset_id=? AND version_id=? AND semantic_sha256=?''',
                 (pid,aid,version,digest)).fetchone()
        if not row:raise KeyError('Project-scoped semantic revision not found')
        doc=json.loads(row['document'])
        if content_sha(doc)!=digest:raise FoundationError('Semantic revision signature mismatch')
        source=self._source(pid,aid,version)
        if source['version']['data_sha256']!=doc['source_sha256']:
            raise FoundationError('Source version is stale or tampered')
        sem=AssetSemantic.model_validate(doc['semantic'])
        if doc.get('standardization_run_id'):
            from .standardization import verify_binding
            receipt=verify_binding(self,pid,sem,doc['standardization_run_id'])
            if receipt['plan'].get('inference_target')!=doc.get('audit',{}).get('inference_target'):
                raise FoundationError('Semantic inference scope differs from standardization receipt')
        return sem, source, doc

    def create_bundle(self,pid,spec:DatasetBundleInput):
        self.catalog.writable(pid)
        if not spec.confirm:raise FoundationError('Publishing bundle requires explicit confirmation')
        refs={}
        for b in spec.assets:
            sem,source,_=self.semantic(pid,b.asset_id,b.version_id,b.semantic_sha256)
            refs[b.alias]={'source_sha256':source['version']['data_sha256'],
                           'semantic_sha256':b.semantic_sha256}
        for r in spec.relations:
            left=next(a for a in spec.assets if a.alias==r.left_alias)
            right=next(a for a in spec.assets if a.alias==r.right_alias)
            lsem,_,_=self.semantic(pid,left.asset_id,left.version_id,left.semantic_sha256)
            rsem,_,_=self.semantic(pid,right.asset_id,right.version_id,right.semantic_sha256)
            if r.left_key not in [f.source_column for f in lsem.fields] or r.right_key not in [f.source_column for f in rsem.fields]:
                raise FoundationError('Relationship keys must exist in both reviewed source schemas')
            from .entity_mappings import relation_mapping
            relation_mapping(self,pid,r,lsem,rsem)
            if r.temporal_join=='current' and rsem.availability!='reviewed_static':
                raise FoundationError('Current join requires confirmed static dimension')
            if r.temporal_join=='asof_valid' and (not rsem.valid_from or not rsem.valid_to):
                raise FoundationError('Temporal join requires source effective interval')
            if r.temporal_join=='lookback_event_count' and (not rsem.event_time or not rsem.known_at):
                raise FoundationError('Event joins require event time and publication time')
            if r.temporal_join=='graph_snapshot':
                if ('edge' not in rsem.shapes or not rsem.edge_source or not rsem.edge_target
                        or not rsem.known_at or r.right_key not in (rsem.edge_source,rsem.edge_target)
                        or r.left_key!=lsem.entity_key):
                    raise FoundationError('Graph snapshot requires reviewed edge endpoints, publication and anchor entity key')
            if r.temporal_join=='asof_external':
                if ('external' not in rsem.shapes or not rsem.known_at or not rsem.event_time
                        or not rsem.entity_key or r.right_key!=rsem.entity_key):
                    raise FoundationError('External relation requires reviewed scoped entity and valid/published times')
        # Enforce quality checks at the authoritative write boundary.  A client
        # may bypass the UI preview; it cannot freeze a structurally invalid
        # static or SCD relation with a direct API call.
        quality = self.preview_relation_quality(pid, spec)
        if quality['status'] == 'blocked':
            details = '; '.join(f"{r['relation']}: {', '.join(r['blockers'])}"
                                for r in quality['relations'] if r['blockers'])
            raise FoundationError('Dataset relation quality blocked: ' + details)
        spec_doc=spec.model_dump(mode='json')
        for relation in spec_doc['relations']:
            if relation.get('crosswalk_id') is None:relation.pop('crosswalk_id',None)
        doc={'spec':spec_doc, 'source_bindings':refs}
        sha=content_sha(doc)
        bid=sha[:24]
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('''INSERT OR IGNORE INTO df_dataset_bundles
                (project_id,bundle_id,document_sha256,document,created_at) VALUES(?,?,?,?,?)''',
                (pid,bid,sha,json_text(doc),utcnow()))
        return {'bundle_id':bid,'document_sha256':sha,'assets':len(refs),
                'relations':len(spec.relations),'status':'frozen'}

    def bundle(self,pid,bundle_id):
        self.catalog.get(pid)
        with self.catalog._db() as db:
            row=db.execute('SELECT document,document_sha256 FROM df_dataset_bundles WHERE project_id=? AND bundle_id=?',
                           (pid,bundle_id)).fetchone()
        if not row:raise KeyError('Frozen bundle not found in project')
        doc=json.loads(row['document'])
        if content_sha(doc)!=row['document_sha256'] or row['document_sha256'][:24]!=bundle_id:
            raise FoundationError('Dataset bundle manifest signature mismatch')
        spec=DatasetBundleInput.model_validate(doc['spec'])
        for ref in spec.assets:
            sem,source,_=self.semantic(pid,ref.asset_id,ref.version_id,ref.semantic_sha256)
            if source['version']['data_sha256']!=doc['source_bindings'][ref.alias]['source_sha256']:
                raise FoundationError('Dataset bundle source has changed')
        from .entity_mappings import get as get_mapping
        for relation in spec.relations:
            if relation.crosswalk_id:get_mapping(self,pid,relation.crosswalk_id,include_entries=False)
        return {'bundle_id':bundle_id, 'name':spec.name,'assets':[a.model_dump() for a in spec.assets],
                'relations':[r.model_dump(exclude_none=True) for r in spec.relations],
                'document_sha256':row['document_sha256'],'status':'frozen'}

    def _prepare(self,pid,spec:TaskViewInput):
        bundle=self.bundle(pid,spec.bundle_id)
        assets={};records={}
        for binding in bundle['assets']:
            sem,src,review=self.semantic(pid,binding['asset_id'],binding['version_id'],binding['semantic_sha256'])
            if review.get('audit',{}).get('inference_target') is not None:raise FoundationError('Inference-only semantic review cannot be used for a training TaskView')
            assets[binding['alias']]={'semantic':sem,'data_sha256':src['version']['data_sha256']}
            records[binding['alias']]=read_verified_csv(
                src['path'], expected_columns=src['columns'],
                max_rows=(spec.max_rows if binding['alias'] == spec.anchor_alias else 300_000))
        for ref in bundle['assets']:
            alias=ref['alias']
            src=self._source(pid,ref['asset_id'],ref['version_id'])
            if src['version']['data_sha256']!=assets[alias]['data_sha256']:
                raise FoundationError('Source bytes changed during multi-asset read')
        from .entity_mappings import get as get_mapping
        bundle['mapping_sets']={r['name']:get_mapping(self,pid,r['crosswalk_id']) for r in bundle['relations'] if r.get('crosswalk_id')}
        join_matches=None
        if spec.compile_backend=='duckdb':
            from .duckdb_pit import select_join_rows
            join_matches=select_join_rows(specification=spec,bundle=bundle,assets=assets,rows=records)
        result=compile_task_view(specification=spec,bundle=bundle,assets=assets,rows=records,
                                 join_matches=join_matches)
        return bundle, result

    def preview_view(self,pid,spec:TaskViewInput):
        bundle,result=self._prepare(pid,spec)
        return {'bundle_id':spec.bundle_id,'source_snapshot_sha256':result['source_snapshot_sha256'],
                'row_count':result['row_count'],'columns':result['columns'],
                'compile_backend':spec.compile_backend,
                'sample_rows':result['rows'][:5],'issues':result['issues'],
                'advanced_contract':result['advanced_contract'],
                'forecast_contract':result.get('forecast_contract'),
                'feature_profile':feature_profile(result),
                'field_visibility_contract':result.get('field_visibility_contract',{}),
                'state':'preview_only','requires_confirmation':True,
                'note':'The view is not a trained model and has not been published'}

    def publish_view(self,pid,spec:TaskViewInput):
        self.catalog.writable(pid)
        if not spec.confirm:raise FoundationError('Materializing task view needs human confirmation')
        bundle,result=self._prepare(pid,spec)
        return self._publish_prepared_view(pid,spec,result)

    def _publish_prepared_view(self,pid,spec,result):
        """Internal canonical publication; input comes from a verified compiler or partition asset."""
        self.catalog.writable(pid)
        if not spec.confirm or not 1<=result['row_count']<=spec.max_rows:
            raise FoundationError('Prepared TaskView requires confirmation and bounded row count')
        identity={'compiler_version':COMPILER_VERSION,
                  'bundle_id':spec.bundle_id,'spec':spec.model_dump(mode='json'),
                  'source_snapshot_sha256':result['source_snapshot_sha256']}
        view_id=content_sha(identity)[:24]
        # Derive filesystem path only from cryptographic hex IDs, never a request path.
        work=self.root/hashlib.sha256(pid.encode()).hexdigest()[:24]/view_id
        csvpath=work/'data.csv'; linepath=work/'lineage.json'; manifest=work/'manifest.json'
        lock=self.root/'.locks'/(hashlib.sha256((pid+view_id).encode()).hexdigest()+'.lock')
        with catalog_startup_lock(lock,timeout_seconds=90):
            work.mkdir(parents=True,exist_ok=True)
            if not manifest.is_file():
                def atomic_write(path:Path,data:bytes):
                    fd,temp=tempfile.mkstemp(prefix='.staging-',dir=work)
                    try:
                        with os.fdopen(fd,'wb') as file:
                            file.write(data);file.flush();os.fsync(file.fileno())
                        os.replace(temp,path)
                    finally:
                        if os.path.exists(temp):os.unlink(temp)
                # Produce complete checked bytes before publishing the signed manifest.
                import io
                buf=io.StringIO(newline='')
                writer=csv.DictWriter(buf,fieldnames=result['columns'])
                writer.writeheader();writer.writerows(result['rows'])
                csvbytes=buf.getvalue().encode('utf-8')
                links=(json_text(result['lineage'])+'\n').encode('utf-8')
                doc={'view_id':view_id,'identity':identity,'row_count':result['row_count'],
                     'columns':result['columns'],'issues':result['issues'],
                     'encoding_contract':result['encoding_contract'],
                     'history_contract':result['history_contract'],
                     'advanced_contract':result['advanced_contract'],
                     'forecast_contract':result.get('forecast_contract'),
                     'feature_profile':feature_profile(result),
                     'field_visibility_contract':result.get('field_visibility_contract',{}),
                     'group_key_confirmed':result.get('group_key_confirmed',False),
                     'anchor_kind':spec.anchor_kind,
                     'availability_review':spec.availability_review if spec.anchor_kind=='row_independent' else None,
                     'source_snapshot_sha256':result['source_snapshot_sha256'],
                     'data_sha256':hashlib.sha256(csvbytes).hexdigest(),
                     'lineage_sha256':hashlib.sha256(links).hexdigest()}
                atomic_write(csvpath,csvbytes)
                atomic_write(linepath,links)
                atomic_write(manifest,(json_text(doc)+'\n').encode('utf-8'))
            document=json.loads(manifest.read_text(encoding='utf-8'))
            if document['identity']!=identity or document['view_id']!=view_id:
                raise FoundationError('Existing task view identity mismatch')
            if hash_file(csvpath)!=document['data_sha256'] or hash_file(linepath)!=document['lineage_sha256']:
                raise FoundationError('Task-view files have been tampered with')
            if document['row_count']!=result['row_count'] or document['source_snapshot_sha256']!=result['source_snapshot_sha256']:
                raise FoundationError('Task-view manifest/source revision mismatch')
            with self.catalog._lock,self.catalog._db() as db:
                db.execute('''INSERT OR IGNORE INTO df_task_views(
                    project_id,view_id,bundle_id,spec_sha256,source_snapshot_sha256,
                    data_sha256,lineage_sha256,document,created_at)
                    VALUES(?,?,?,?,?,?,?,?,?)''',
                    (pid,view_id,spec.bundle_id,content_sha(spec),result['source_snapshot_sha256'],
                     document['data_sha256'],document['lineage_sha256'],json_text(document),utcnow()))
        return {'view_id':view_id,'bundle_id':spec.bundle_id,'row_count':result['row_count'],
                'source_snapshot_sha256':document['source_snapshot_sha256'],
                'data_sha256':document['data_sha256'],'lineage_sha256':document['lineage_sha256'],
                'issues':result['issues'],'forecast_contract':document.get('forecast_contract'),'compile_backend':spec.compile_backend,'state':'materialized',
                'note':'Frozen CSV/lineage available for controlled downstream adapters; not yet registered as a ModelTask input'}

    def view_path(self,pid,view_id):
        # Callers must first use view() to authorize and verify. This helper
        # only derives a path from a validated 24-byte hex identifier.
        if len(view_id)!=24 or any(x not in '0123456789abcdef' for x in view_id):
            raise FoundationError('Invalid frozen TaskView identifier')
        return self.root/hashlib.sha256(pid.encode()).hexdigest()[:24]/view_id

    def view_model_source(self,pid,asset_id,version='base'):
        if version!='base' or not asset_id.startswith('dfv_'):
            raise KeyError('Not a frozen Data Foundation model source')
        view_id=asset_id[4:]
        item=self.view(pid,view_id)  # re-verifies the bundle, file and lineage signatures
        if item.get('requires_recompile'):
            raise FoundationError('Historical target or entity evidence was compiled by an older version; regenerate the TaskView before training')
        path=self.view_path(pid,view_id)/'data.csv'
        return {'project_id':pid,'asset_id':asset_id,'version_id':'base',
                'generic_version_id':'data_foundation:'+view_id,
                'original_data_sha256':item['data_sha256'],
                'native_sha256':item['data_sha256'],
                'source_columns':item['columns'],'row_count':item['row_count'],
                'path':path,'confirmed_roles':{},'name':'Standardized TaskView '+view_id,
                'source_kind':'data_foundation_task_view','task_view_id':view_id,
                'forecast_contract':item.get('forecast_contract'),
                'group_key_confirmed':item.get('group_key_confirmed',False)}

    def suggest_relations(self,pid,request):
        """Non-authoritative key and temporal-join proposals; no data are joined."""
        from .contracts import RelationProposalInput
        from .contracts import content_sha
        req=RelationProposalInput.model_validate(request)
        refs={};aliases={a.alias for a in req.assets}
        if len(aliases)!=len(req.assets) or req.anchor_alias not in aliases:
            raise FoundationError('Anchor must belong to unique proposed aliases')
        for a in req.assets:
            sem,src,_=self.semantic(pid,a.asset_id,a.version_id,a.semantic_sha256)
            refs[a.alias]=sem
        base=refs[req.anchor_alias]
        if not base.entity_key or not base.entity_namespace:
            return {'candidates':[],'reason':'Anchor needs a reviewed entity key and namespace'}
        proposals=[]
        for alias,other in refs.items():
            if alias==req.anchor_alias:
                continue
            if other.entity_namespace!=base.entity_namespace:
                continue
            if 'edge' in other.shapes and other.edge_source and other.edge_target and other.known_at:
                for suffix,endpoint in (('out',other.edge_source),('in',other.edge_target)):
                    proposals.append({'name':('rel_'+alias+'_'+suffix)[:40],
                        'left_alias':req.anchor_alias,'right_alias':alias,
                        'left_key':base.entity_key,'right_key':endpoint,
                        'cardinality':'one_to_many_graph','temporal_join':'graph_snapshot',
                        'confidence':'review_required','requires_confirmation':True,
                        'evidence':['same reviewed entity namespace','directional edge endpoint and known_at'],
                        'risk':'Edge validity, publication and direction must be reviewed'})
                continue
            if not other.entity_key:
                continue
            if 'event' in other.shapes and other.event_time and other.known_at:
                policy=('one_to_many_event_count','lookback_event_count')
            elif 'external' in other.shapes and other.event_time and other.known_at:
                policy=('one_to_many_external','asof_external')
            elif other.valid_from and other.valid_to:
                policy=('many_to_one','asof_valid')
            elif other.availability=='reviewed_static':
                policy=('many_to_one','current')
            else:
                continue
            proposals.append({'name':('rel_'+alias)[:40],
                'left_alias':req.anchor_alias,'right_alias':alias,
                'left_key':base.entity_key,'right_key':other.entity_key,
                'cardinality':policy[0],'temporal_join':policy[1],
                'confidence':'review_required','requires_confirmation':True,
                'evidence':['same reviewed entity namespace',
                            'source entity key and available temporal contract'],
                'risk':'Uniqueness, data quality and actual business relationship still need human approval'})
        return {'candidates':proposals[:12],
                'source_semantic_sha256':content_sha([a.model_dump(mode='json') for a in req.assets]),
                'requires_confirmation':True}

    def preview_relation_quality(self,pid,spec:DatasetBundleInput):
        from .relation_audit import audit
        return audit(self,pid,spec)

    def view(self,pid,view_id,*,sample_id=None):
        self.catalog.get(pid)
        with self.catalog._db() as db:
            row=db.execute('SELECT document FROM df_task_views WHERE project_id=? AND view_id=?',
                           (pid,view_id)).fetchone()
        if row is None:raise KeyError('Task view not found')
        document=json.loads(row['document'])
        spec=TaskViewInput.model_validate(document['identity']['spec'])
        verified_bundle=self.bundle(pid,spec.bundle_id)
        work=self.root/hashlib.sha256(pid.encode()).hexdigest()[:24]/view_id
        disk=json.loads((work/'manifest.json').read_text(encoding='utf-8'))
        if disk!=document or hash_file(work/'data.csv')!=document['data_sha256'] or hash_file(work/'lineage.json')!=document['lineage_sha256']:
            raise FoundationError('Task view signature mismatch')
        from .contracts import HISTORY_VALUE_OPERATIONS
        compiler=document['identity'].get('compiler_version')
        requires_recompile=(compiler not in ('tp-task-compiler-1.5', 'tp-task-compiler-1.6', 'tp-task-compiler-1.7', 'tp-task-compiler-1.8', 'tp-task-compiler-1.9', COMPILER_VERSION) and bool(spec.target_column) and any(
            f.source_alias==spec.anchor_alias and f.column==spec.target_column and f.operation in HISTORY_VALUE_OPERATIONS
            for f in spec.features))
        if compiler not in ('tp-task-compiler-1.5', 'tp-task-compiler-1.6', 'tp-task-compiler-1.7', 'tp-task-compiler-1.8', 'tp-task-compiler-1.9', COMPILER_VERSION) and spec.anchor_kind=='temporal':
            binding=next(b for b in verified_bundle['assets'] if b['alias']==spec.anchor_alias)
            anchor_sem,_,_=self.semantic(pid,binding['asset_id'],binding['version_id'],binding['semantic_sha256'])
            if anchor_sem.entity_key and anchor_sem.entity_key!=spec.anchor_id:
                requires_recompile=True
        # Earlier compilers did not reserve all technical fields. Do not allow
        # an old signed sample containing a clock/key as X to enter training.
        if compiler != COMPILER_VERSION:
            from .temporal import evidence_columns
            semantics={}
            for binding in verified_bundle['assets']:
                sem,_,_=self.semantic(pid,binding['asset_id'],binding['version_id'],binding['semantic_sha256'])
                semantics[binding['alias']]=sem
            if any(f.column in evidence_columns(semantics[f.source_alias]) for f in spec.features):
                requires_recompile=True
            if spec.target_column in evidence_columns(semantics[spec.anchor_alias]):
                requires_recompile=True
        result={'view_id':view_id,'bundle_id':spec.bundle_id,'row_count':document['row_count'],
                'compiler_version':compiler,'requires_recompile':requires_recompile,
                'columns':document['columns'],'data_sha256':document['data_sha256'],
                'target_column':spec.target_column,
                'compile_backend':spec.compile_backend,
                'lineage_sha256':document['lineage_sha256'],'issues':document['issues'],
                'encoding_contract':document.get('encoding_contract',{}),
                'history_contract':document.get('history_contract',{}),
                'forecast_contract':document.get('forecast_contract'),
                'feature_profile':document.get('feature_profile',[]),
                'advanced_contract':document.get('advanced_contract',{}),
                'field_visibility_contract':document.get('field_visibility_contract',{}),
                'anchor_kind':document.get('anchor_kind','temporal'),
                'group_key_confirmed':document.get('group_key_confirmed',False),
                'availability_review':document.get('availability_review')}
        from .standardization import output_run,get_run
        standard_sources={}
        for binding in verified_bundle['assets']:
            run=output_run(self,pid,binding['asset_id'],binding['version_id'])
            if run:
                receipt=get_run(self,pid,run)
                standard_sources[binding['alias']]={k:receipt[k] for k in ('run_id','contract_sha256','source_asset_id','source_version_id','source_sha256','output_sha256','field_mapping')}
        if standard_sources:result['standardization_sources']=standard_sources
        mapped={r['name']:r['crosswalk_id'] for r in verified_bundle['relations'] if r.get('crosswalk_id')}
        if mapped:result['mapping_sets']=mapped
        # Link is optional for pre-v0.42.22 views. The canonical copied view
        # has its own immutable data/lineage hashes and is independently usable.
        with self.catalog._db() as db:
            exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='df_partition_model_links'").fetchone()
            origins=db.execute('SELECT receipt,receipt_sha256 FROM df_partition_model_links WHERE project_id=? AND view_id=? ORDER BY partitioned_view_id',(pid,view_id)).fetchall() if exists else []
        if origins:
            result['partition_origins']=[]
            for origin in origins:
                receipt=json.loads(origin['receipt'])
                if content_sha(receipt)!=origin['receipt_sha256'] or receipt['view_id']!=view_id or receipt['data_sha256']!=result['data_sha256'] or receipt['lineage_sha256']!=result['lineage_sha256']:
                    raise FoundationError('Partition model origin checksum mismatch')
                result['partition_origins'].append(receipt)
        if sample_id:
            if len(sample_id)!=32 or any(c not in '0123456789abcdef' for c in sample_id):
                raise FoundationError('Invalid sample_id')
            links=json.loads((work/'lineage.json').read_text(encoding='utf-8'))
            found=next((link for link in links if link['sample_id']==sample_id),None)
            if found is None:raise KeyError('Sample not in task view')
            result['sample_lineage']=found
        return result

    def view_rows(self,pid,view_id,*,limit=50,offset=0):
        if not (1<=limit<=500) or not (0<=offset<=20000):
            raise FoundationError('Task-view pagination limit 1..500 and offset 0..20000')
        verified=self.view(pid,view_id)
        work=self.root/hashlib.sha256(pid.encode()).hexdigest()[:24]/view_id
        data=[]
        with (work/'data.csv').open(newline='',encoding='utf-8') as src:
            for idx,item in enumerate(csv.DictReader(src)):
                if idx>=offset and len(data)<limit:
                    data.append(item)
                if idx>=offset+limit:break
        return {'view_id':view_id,'data_sha256':verified['data_sha256'],
                'total':verified['row_count'],'offset':offset,'limit':limit,'items':data}

    def view_csv_bytes(self,pid,view_id):
        verified=self.view(pid,view_id)
        work=self.root/hashlib.sha256(pid.encode()).hexdigest()[:24]/view_id
        contents=(work/'data.csv').read_bytes()
        if hashlib.sha256(contents).hexdigest()!=verified['data_sha256']:
            raise FoundationError('Task-view content changed during download')
        return contents
