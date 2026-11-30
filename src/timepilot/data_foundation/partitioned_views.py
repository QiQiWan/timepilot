"""Immutable partitioned feature exports, with full-source PIT and lifecycle.

Exports are not trainable TaskViews. Archive is reversible and never deletes
source or output files. Old row-local v1 exports remain readable.
"""
from __future__ import annotations
from collections import Counter
from contextlib import ExitStack
import csv
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Literal
from pydantic import Field
from .contracts import Strict, FoundationError, TaskViewInput, DIRECT_OPERATIONS, HISTORY_OPERATIONS, content_sha
from .service import hash_file, json_text, utcnow
from .task_views import compile_task_view, COMPILER_VERSION
from .audit_index import MAX_AUDIT_ROWS, audit_indices
from .partition_source_index import PartitionSourceIndex, PartitionRelationIndex
from .temporal import parse_time
from timepilot.project_migrations import catalog_startup_lock


class PartitionedViewInput(Strict):
    specification: TaskViewInput
    partition_rows: int = Field(default=5000, ge=100, le=20_000)


class PartitionLifecycleInput(Strict):
    action: Literal['archive','restore']
    expected_revision: int=Field(ge=0)
    confirm: bool=False


def _prepare(service,pid,q):
    spec=q.specification
    bundle=service.bundle(pid,spec.bundle_id)
    multi=len(bundle['assets'])!=1 or bool(bundle['relations'])
    if spec.compile_backend!='python' or (multi and spec.anchor_kind!='temporal'):
        raise FoundationError('Partition export requires Python compilation; multi-source export requires temporal anchors')
    if not spec.target_column:raise FoundationError('Partition export requires reviewed target column')
    assets={};sources={};refs={}
    for binding in bundle['assets']:
        sem,src,review=service.semantic(pid,binding['asset_id'],binding['version_id'],binding['semantic_sha256'])
        if review.get('audit',{}).get('inference_target') is not None:raise FoundationError('Inference-only source cannot enter a supervised feature export')
        count=src['manifest']['row_count'];sha=src['version']['data_sha256']
        if not 1<=count<=MAX_AUDIT_ROWS or review['row_count']!=count or hash_file(src['path'])!=sha:
            raise FoundationError('Partition source count or content mismatch')
        alias=binding['alias'];assets[alias]={'semantic':sem,'data_sha256':sha}
        sources[alias]=src;refs[alias]={'data_sha256':sha,'semantic_sha256':binding['semantic_sha256'],'rows':count}
    if spec.anchor_alias not in sources:raise FoundationError('Anchor alias differs from bundle')
    sem=assets[spec.anchor_alias]['semantic'];src=sources[spec.anchor_alias];count=refs[spec.anchor_alias]['rows'];sha=refs[spec.anchor_alias]['data_sha256']
    indexed=bool(spec.calendar_horizon or spec.forecast_horizon_seconds is not None or any(f.operation in HISTORY_OPERATIONS for f in spec.features))
    if indexed and (not sem.entity_key or not sem.event_time or not sem.known_at or not sem.time_zone):
        raise FoundationError('Full-source temporal index requires reviewed entity, event and publication clocks')
    identity={'format':'partitioned-task-view-v3' if multi else 'partitioned-task-view-v2' if indexed else 'partitioned-task-view-v1','compiler':COMPILER_VERSION,'project_id':pid,'request':q.model_dump(mode='json'),'source_sha256':sha,'semantic_sha256':refs[spec.anchor_alias]['semantic_sha256']}
    if multi:
        from .entity_mappings import get as get_mapping
        bundle['mapping_sets']={r['name']:get_mapping(service,pid,r['crosswalk_id']) for r in bundle['relations'] if r.get('crosswalk_id')}
        identity['sources']=refs;identity['bundle_sha256']=bundle['document_sha256']
    return spec,bundle,sem,src,count,identity,assets,sources,indexed


def _root(service,pid):
    return service.root/hashlib.sha256(pid.encode()).hexdigest()[:24]/'partitioned_views'


def _verify_id(value):
    if len(value)!=64 or any(c not in '0123456789abcdef' for c in value):raise FoundationError('Invalid partitioned view identifier')


def _write_json(path,doc):
    with path.open('w',encoding='utf-8') as f:
        f.write(json_text(doc)+'\n');f.flush();os.fsync(f.fileno())


def _rows(src,count):
    with src['path'].open(newline='',encoding='utf-8-sig') as file:
        reader=csv.DictReader(file)
        if reader.fieldnames!=src['columns']:raise FoundationError('Partition source header mismatch')
        n=0
        for n,row in enumerate(reader,1):
            if n>count or None in row or any(v is None for v in row.values()):raise FoundationError('Partition source row mismatch')
            yield n,row
        if n!=count:raise FoundationError('Partition source row count mismatch')


def checkpoint_root(service,pid,job_id):
    if len(job_id)!=32 or any(c not in '0123456789abcdef' for c in job_id):raise FoundationError('Invalid partition job identifier')
    return _root(service,pid)/('.checkpoint-'+job_id)


def _checkpoint_read(folder,aid,first,last):
    path=folder/f'{first:09}'
    if not path.exists():return None
    try:
        doc=json.loads((path/'receipt.json').read_text(encoding='utf-8'));sig=doc.pop('sha256')
        if sig!=content_sha(doc) or doc['asset_id']!=aid or doc['first']!=first or doc['last']!=last:raise ValueError('identity')
        if not 0<=doc['emitted']<=last-first+1 or (doc['emitted'] and not doc['columns']):raise ValueError('membership')
        if doc['emitted']:
            if hash_file(path/'data.csv')!=doc['data_sha256'] or hash_file(path/'lineage.json')!=doc['lineage_sha256']:raise ValueError('file hash')
        return path,doc
    except (OSError,ValueError,KeyError,TypeError) as exc:raise FoundationError('Partition checkpoint checksum or membership mismatch; retry from source') from exc


def _checkpoint_write(folder,aid,first,last,compiled,data=None,lineage=None):
    folder.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.writing-',dir=folder) as tmp:
        path=Path(tmp)/'chunk';path.mkdir()
        doc={'asset_id':aid,'first':first,'last':last,'emitted':compiled['row_count'],'columns':compiled['columns'],'issues':compiled['issues']}
        if data is not None:
            shutil.copyfile(data,path/'data.csv');shutil.copyfile(lineage,path/'lineage.json')
            for file in (path/'data.csv',path/'lineage.json'):
                with file.open('rb+') as stream:os.fsync(stream.fileno())
            doc.update(data_sha256=hash_file(path/'data.csv'),lineage_sha256=hash_file(path/'lineage.json'))
        _write_json(path/'receipt.json',{**doc,'sha256':content_sha(doc)})
        os.replace(path,folder/f'{first:09}')


def create(service,pid,q,*,progress=None,job_id=None):
    def report(phase,done=0,total=0):
        if progress:progress(phase,done,total)
    report('verifying')
    service.catalog.writable(pid)
    if not q.specification.confirm:raise FoundationError('Confirm partitioned feature export')
    spec,bundle,sem,src,count,identity,assets,sources,indexed=_prepare(service,pid,q)
    aid=content_sha(identity);root=_root(service,pid);root.mkdir(parents=True,exist_ok=True)
    dest=root/aid
    checkpoint=checkpoint_root(service,pid,job_id) if job_id else None
    with catalog_startup_lock(root/(aid+'.lock'),timeout_seconds=90):
        if dest.exists():
            if _state(dest,aid)['status']=='archived':raise FoundationError('Partitioned feature export is archived; restore it first')
            report('publishing',count,count)
            return get(service,pid,aid)
        with tempfile.TemporaryDirectory(prefix='.staging-'+(job_id+'-' if job_id else ''),dir=root) as staging, ExitStack() as stack:
            work=Path(staging)/'asset';work.mkdir()
            parts=[];columns=None;total=0;chunk=[];issues=Counter();skipped=0
            multi=identity['format']=='partitioned-task-view-v3'
            relation_index=None
            if multi:
                compile_task_view(specification=spec,bundle=bundle,assets=assets,rows={},schema_only=True)
                relation_index=PartitionRelationIndex(Path(staging)/'relations.sqlite3');stack.callback(relation_index.close)
                total_right=sum(sources[a]['manifest']['row_count'] for a in sources if a!=spec.anchor_alias);done=0
                report('indexing_relations',0,total_right)
                for alias,right in sources.items():
                    if alias==spec.anchor_alias:continue
                    relations=[r for r in bundle['relations'] if r['right_alias']==alias]
                    for n,row in _rows(right,right['manifest']['row_count']):
                        relation_index.add(relations,n,row);done+=1
                        if done%1000==0:report('indexing_relations',done,total_right)
                relation_index.finish();report('indexing_relations',done,total_right)
            shifted=bool(spec.calendar_horizon or spec.forecast_horizon_seconds is not None)
            source_index=None
            if indexed:
                # Index the complete source before processing *any* anchor, even
                # if the CSV is unsorted or interleaves entities and revisions.
                compile_task_view(specification=spec,bundle=bundle,assets=assets,rows={},schema_only=True)
                source_index=PartitionSourceIndex(Path(staging)/'observations.sqlite3',sem,shifted)
                stack.callback(source_index.close)
                report('indexing_history',0,count)
                for n,row in _rows(src,count):
                    source_index.add(n,row)
                    if n%1000==0:report('indexing_history',n,count)
                source_index.finish()
                if hash_file(src['path'])!=identity['source_sha256']:raise FoundationError('Partition source changed during indexing')
            def flush():
                nonlocal total,columns,skipped
                if not chunk:return
                first,last=chunk[0][0],chunk[-1][0]
                saved=_checkpoint_read(checkpoint,aid,first,last) if checkpoint else None
                if saved:
                    saved_path,doc=saved
                    compiled={'row_count':doc['emitted'],'columns':doc['columns'],'issues':doc['issues']}
                else:
                    compiled=compile_task_view(specification=spec.model_copy(update={'max_rows':q.partition_rows}),bundle=bundle,assets=assets,rows={spec.anchor_alias:chunk},source_index=source_index,relation_index=relation_index)
                emitted=compiled['row_count'];dropped=len(chunk)-emitted
                if dropped<0 or (dropped and (not shifted or sum(v for k,v in compiled['issues'].items() if k.startswith('forecast_target_'))!=dropped)):
                    raise FoundationError('Partition compiler did not account for source rows')
                issues.update(compiled['issues']);skipped+=dropped
                if 'row_independent_no_temporal_audit' in issues:issues['row_independent_no_temporal_audit']=1
                if not emitted:
                    if checkpoint and not saved:_checkpoint_write(checkpoint,aid,first,last,compiled)
                    chunk.clear();report('resuming' if saved else 'compiling',total+skipped,count);return
                if columns is None:columns=compiled['columns']
                if compiled['columns']!=columns:raise FoundationError('Partition schema mismatch')
                number=len(parts)+1;data=work/f'{number:05}.csv';lineage=work/f'{number:05}.json'
                if saved:
                    shutil.copyfile(saved_path/'data.csv',data);shutil.copyfile(saved_path/'lineage.json',lineage)
                    if hash_file(data)!=doc['data_sha256'] or hash_file(lineage)!=doc['lineage_sha256']:raise FoundationError('Partition checkpoint changed during copy')
                    for file in (data,lineage):
                        with file.open('rb+') as stream:os.fsync(stream.fileno())
                else:
                    with data.open('w',newline='',encoding='utf-8') as f:
                        w=csv.DictWriter(f,fieldnames=columns);w.writeheader();w.writerows(compiled['rows'])
                        f.flush();os.fsync(f.fileno())
                    _write_json(lineage,compiled['lineage'])
                    if checkpoint:_checkpoint_write(checkpoint,aid,first,last,compiled,data,lineage)
                parts.append({'partition':number,'first_source_row':first,'last_source_row':last,'row_count':emitted,'data_sha256':hash_file(data),'lineage_sha256':hash_file(lineage),'issues':compiled['issues']})
                total+=emitted;chunk.clear();report('resuming' if saved else 'compiling',total+skipped,count)
            report('compiling',0,count)
            with audit_indices(count,directory=Path(staging)) as index:
                seen=index('anchor')
                for n,row in _rows(src,count):
                    key=row.get(spec.anchor_id) if spec.anchor_id else str(n)
                    if not key or not key.strip():raise FoundationError('Missing partition anchor ID')
                    clock=parse_time(row[spec.decision_at],sem.time_zone,name='decision').isoformat() if spec.anchor_kind=='temporal' else ''
                    if not seen.add_if_new((key,clock)):raise FoundationError('Duplicate anchor across partitions')
                    chunk.append((n,row))
                    if len(chunk)==q.partition_rows:flush()
                flush()
            if total+skipped!=count or hash_file(src['path'])!=identity['source_sha256']:raise FoundationError('Partition source changed during compilation')
            for alias,source in sources.items():
                if hash_file(source['path'])!=assets[alias]['data_sha256']:raise FoundationError('Partition source changed during compilation')
            if not total:raise FoundationError('No mature exact-time forecast targets within the reviewed source and cutoff')
            manifest={'partitioned_view_id':aid,'identity':identity,'rows':total,'source_rows':count,'excluded_source_rows':skipped,'issues':dict(issues),'columns':columns,'partitions':parts,'scope':'full_source_pit_feature_export_not_training_taskview' if indexed or multi else 'row_local_feature_export_not_training_taskview','created_at':utcnow()}
            manifest['manifest_sha256']=content_sha(manifest)
            _write_json(work/'manifest.json',manifest)
            report('publishing',count,count)
            os.replace(work,dest)
    return get(service,pid,aid)


def _manifest(service,pid,aid):
    service.catalog.get(pid);_verify_id(aid);work=_root(service,pid)/aid
    path=work/'manifest.json'
    if not path.is_file():raise KeyError('Partitioned feature export not found')
    try:
        d=json.loads(path.read_text(encoding='utf-8'))
        if d.get('manifest_sha256')!=content_sha({k:v for k,v in d.items() if k!='manifest_sha256'}) or content_sha(d['identity'])!=aid or d['partitioned_view_id']!=aid or d['identity']['project_id']!=pid:
            raise FoundationError('Partitioned feature manifest checksum mismatch')
        if d['identity']['format'] not in ('partitioned-task-view-v1','partitioned-task-view-v2','partitioned-task-view-v3'):
            raise FoundationError('Unknown partition format')
        source_count=d.get('source_rows',d['rows']);last=0
        if d['rows']<=0 or d['rows']+d.get('excluded_source_rows',0)!=source_count or sum(p['row_count'] for p in d['partitions'])!=d['rows']:
            raise FoundationError('Partition source or membership mismatch')
        for i,p in enumerate(d['partitions'],1):
            if p['partition']!=i or not last<p['first_source_row']<=p['last_source_row']<=source_count or not 0<p['row_count']<=p['last_source_row']-p['first_source_row']+1:
                raise FoundationError('Partition membership mismatch')
            last=p['last_source_row']
    except (OSError,ValueError,TypeError,KeyError) as exc:raise FoundationError('Partition manifest unreadable or invalid') from exc
    return work,d


def _state(work,aid):
    path=work/'lifecycle.json'
    if not path.exists():return {'partitioned_view_id':aid,'status':'active','revision':0,'updated_at':None}
    try:
        d=json.loads(path.read_text(encoding='utf-8'));digest=d.pop('state_sha256')
        if (content_sha(d)!=digest or d['partitioned_view_id']!=aid or d['status'] not in ('active','archived') or type(d['revision']) is not int or d['revision']<1):raise ValueError('invalid lifecycle')
        history=d.get('history')
        if history is not None:
            if not history or history[-1]['revision']!=d['revision'] or history[-1]['status']!=d['status'] or history[-1]['updated_at']!=d['updated_at']:
                raise ValueError('invalid lifecycle history')
            for previous,current in zip(history,history[1:]):
                if current['revision']!=previous['revision']+1 or current['status']==previous['status']:
                    raise ValueError('invalid lifecycle history chain')
        return d
    except (OSError,ValueError,KeyError,TypeError) as exc:raise FoundationError('Partition lifecycle checksum mismatch') from exc


def _source_check(service,pid,d):
    _,_,_,_,count,identity,*_=_prepare(service,pid,PartitionedViewInput.model_validate(d['identity']['request']))
    if identity!=d['identity'] or count!=d.get('source_rows',d['rows']):raise FoundationError('Partition source or membership mismatch')


def _part_check(work,p):
    i=p['partition']
    try:
        if hash_file(work/f'{i:05}.csv')!=p['data_sha256'] or hash_file(work/f'{i:05}.json')!=p['lineage_sha256']:
            raise FoundationError('Partition data or lineage checksum mismatch')
    except OSError as exc:raise FoundationError('Partition data or lineage file missing') from exc


def get(service,pid,aid):
    work,d=_manifest(service,pid,aid);_source_check(service,pid,d)
    for p in d['partitions']:_part_check(work,p)
    return d


def part(service,pid,aid,number,kind):
    work,d=_manifest(service,pid,aid)
    if kind not in ('data','lineage') or not 1<=number<=len(d['partitions']):raise KeyError('Unknown partition')
    # Preserve current source validation and verify only the requested pair.
    # Full integrity audit is available via GET on the asset itself.
    _source_check(service,pid,d);p=d['partitions'][number-1];_part_check(work,p)
    file=work/(f'{number:05}.'+('csv' if kind=='data' else 'json'))
    raw=file.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=p['data_sha256' if kind=='data' else 'lineage_sha256']:raise FoundationError('Partition changed during read')
    return raw


def list_assets(service,pid,offset=0,limit=50,status='all'):
    service.catalog.get(pid)
    if not 0<=offset<=1_000_000 or not 1<=limit<=100 or status not in ('all','active','archived'):raise FoundationError('Invalid partition catalog query')
    root=_root(service,pid);items=[];errors=[]
    for folder in sorted(root.iterdir() if root.exists() else [],key=lambda p:p.name):
        if not folder.is_dir() or len(folder.name)!=64 or any(c not in '0123456789abcdef' for c in folder.name):continue
        try:
            work,d=_manifest(service,pid,folder.name);state=_state(work,folder.name)
            if status!='all' and state['status']!=status:continue
            items.append({**{k:v for k,v in state.items() if k!='history'},'rows':d['rows'],'source_rows':d.get('source_rows',d['rows']),'excluded_source_rows':d.get('excluded_source_rows',0),'partition_count':len(d['partitions']),'created_at':d['created_at'],'scope':d['scope'],'manifest_sha256':d['manifest_sha256'],'verification':'manifest_only'})
        except (FoundationError,KeyError) as exc:errors.append({'partitioned_view_id':folder.name,'error':str(exc)})
    items.sort(key=lambda x:(x['created_at'],x['partitioned_view_id']),reverse=True)
    return {'items':items[offset:offset+limit],'total':len(items),'offset':offset,'limit':limit,'errors':errors[:100],'error_count':len(errors),'verification':'manifest_only; full source and data checks require asset GET'}


def lifecycle(service,pid,aid,q):
    service.catalog.writable(pid);_verify_id(aid)
    if not q.confirm:raise FoundationError('Confirm partition lifecycle change')
    work,d=_manifest(service,pid,aid)
    with catalog_startup_lock(work.parent/(aid+'.lock'),timeout_seconds=90):
        old=_state(work,aid)
        if old['revision']!=q.expected_revision:raise FoundationError('Partition lifecycle revision changed; refresh catalog')
        status='archived' if q.action=='archive' else 'active'
        if old['status']==status:return old
        if q.action=='restore':get(service,pid,aid)
        from timepilot.enterprise_security import CURRENT_PRINCIPAL
        actor=CURRENT_PRINCIPAL.get()
        event={'status':status,'revision':old['revision']+1,'updated_at':utcnow(),'action':q.action,'actor':actor.user_id if actor else 'local'}
        history=old.get('history') or [{'status':old['status'],'revision':old['revision'],'updated_at':old['updated_at'],'action':'legacy_baseline' if old['revision'] else 'created'}]
        state={'partitioned_view_id':aid,'status':status,'revision':event['revision'],'updated_at':event['updated_at'],'history':history+[event]}
        with tempfile.TemporaryDirectory(prefix='.state-',dir=work) as tmp:
            path=Path(tmp)/'lifecycle.json';_write_json(path,{**state,'state_sha256':content_sha(state)});os.replace(path,work/'lifecycle.json')
        return state


def lifecycle_history(service,pid,aid):
    work,d=_manifest(service,pid,aid)
    state=_state(work,aid)
    return {'partitioned_view_id':aid,'revision':state['revision'],'status':state['status'],'history':state.get('history') or [{'status':state['status'],'revision':state['revision'],'updated_at':state['updated_at'],'action':'legacy_baseline' if state['revision'] else 'created'}]}


class PartitionModelInput(Strict):
    confirm: bool=False
    manifest_sha256: str=Field(pattern=r'^[a-f0-9]{64}$')


def model_view(service,pid,aid,q):
    """Promote all rows of an active, verified partition asset to a canonical
    bounded TaskView. Reuse feature values and original source lineage, never
    re-run feature calculations or sample/truncate a large asset.
    """
    import io
    service.catalog.writable(pid)
    if not q.confirm:raise FoundationError('Confirm partition to model input')
    work,d=_manifest(service,pid,aid)
    if not 80<=d['rows']<=20_000:raise FoundationError('Current model input requires all 80–20000 output rows; no automatic sampling or truncation')
    with catalog_startup_lock(work.parent/(aid+'.lock'),timeout_seconds=90):
        work,d=_manifest(service,pid,aid)
        if _state(work,aid)['status']!='active':raise FoundationError('Restore archived partition asset before model input')
        if d['manifest_sha256']!=q.manifest_sha256:raise FoundationError('Partition manifest changed; inspect asset again')
        req=PartitionedViewInput.model_validate(d['identity']['request'])
        spec,bundle,sem,src,count,identity,assets,sources,indexed=_prepare(service,pid,req)
        if identity!=d['identity']:raise FoundationError('Partition source or membership mismatch')
        # Legacy manifests can reconstruct contracts from reviewed schema only.
        # Empty inputs never execute row-level feature calculations. For exact
        # horizons the index sentinel permits an empty metadata-only result.
        shifted=bool(spec.calendar_horizon or spec.forecast_horizon_seconds is not None)
        result=compile_task_view(specification=spec,bundle=bundle,assets=assets,rows={alias:[] for alias in assets},source_index=object() if shifted else None)
        rows=[];lineage=[];ids=set();last=0;size=0
        for part_doc in d['partitions']:
            number=part_doc['partition'];data=work/f'{number:05}.csv';links=work/f'{number:05}.json'
            size+=data.stat().st_size+links.stat().st_size
            if size>128*1024*1024:raise FoundationError('Bounded model handoff exceeds 128 MiB data and lineage budget')
            raw=data.read_bytes();raw_links=links.read_bytes()
            if hashlib.sha256(raw).hexdigest()!=part_doc['data_sha256'] or hashlib.sha256(raw_links).hexdigest()!=part_doc['lineage_sha256']:
                raise FoundationError('Partition data or lineage checksum mismatch')
            reader=csv.DictReader(io.StringIO(raw.decode('utf-8'),newline=''))
            if reader.fieldnames!=d['columns']:raise FoundationError('Partition model input columns mismatch')
            batch=list(reader);evidence=json.loads(raw_links)
            if len(batch)!=part_doc['row_count'] or len(evidence)!=len(batch):raise FoundationError('Partition model input membership mismatch')
            for row,link in zip(batch,evidence):
                key=row['sample_id'];pos=int(row['source_row'])
                if (None in row or any(v is None for v in row.values()) or not key or key in ids or key!=link['sample_id'] or
                        not last<pos<=part_doc['last_source_row'] or pos<part_doc['first_source_row']):
                    raise FoundationError('Partition model sample identity or lineage mismatch')
                last=pos;ids.add(key)
            rows.extend(batch);lineage.extend(evidence)
        if len(rows)!=d['rows']:raise FoundationError('Partition model input total mismatch')
        if result.get('forecast_contract'):
            result['forecast_contract']['eligible_rows']=len(rows)
            result['forecast_contract']['target_exclusions']={k:v for k,v in d.get('issues',{}).items() if k.startswith('forecast_target_')}
        result.update(rows=rows,lineage=lineage,columns=d['columns'],row_count=len(rows),issues=d.get('issues',result['issues']))
        for alias,source in sources.items():
            if hash_file(source['path'])!=assets[alias]['data_sha256']:raise FoundationError('Partition source changed during model handoff')
        # Canonical identity avoids duplicating the experiment or reopening an
        # existing final holdout merely by changing partition sizes.
        if len(rows)>spec.max_rows:spec=spec.model_copy(update={'max_rows':20_000})
        response=service._publish_prepared_view(pid,spec,result)
        # Ensure an existing canonical view really has identical bytes and lineage.
        buf=io.StringIO(newline='');writer=csv.DictWriter(buf,fieldnames=d['columns']);writer.writeheader();writer.writerows(rows)
        if (response['data_sha256']!=hashlib.sha256(buf.getvalue().encode('utf-8')).hexdigest() or
                response['lineage_sha256']!=hashlib.sha256((json_text(lineage)+'\n').encode('utf-8')).hexdigest()):
            raise FoundationError('Canonical view differs from verified partition data')
        receipt={'partitioned_view_id':aid,'partition_manifest_sha256':d['manifest_sha256'],'view_id':response['view_id'],'data_sha256':response['data_sha256'],'lineage_sha256':response['lineage_sha256'],'rows':len(rows),'scope':'all_partition_output_rows_no_feature_recompile'}
        with service.catalog._lock,service.catalog._db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS df_partition_model_links(project_id TEXT NOT NULL, partitioned_view_id TEXT NOT NULL, view_id TEXT NOT NULL, receipt TEXT NOT NULL, receipt_sha256 TEXT NOT NULL, PRIMARY KEY(project_id,partitioned_view_id))''')
            db.execute('INSERT OR IGNORE INTO df_partition_model_links VALUES(?,?,?,?,?)',(pid,aid,response['view_id'],json_text(receipt),content_sha(receipt)))
            saved=db.execute('SELECT receipt,receipt_sha256 FROM df_partition_model_links WHERE project_id=? AND partitioned_view_id=?',(pid,aid)).fetchone()
            if json.loads(saved['receipt'])!=receipt or saved['receipt_sha256']!=content_sha(receipt):raise FoundationError('Partition model link checksum mismatch')
        return {**response,'partition_origin':receipt}
