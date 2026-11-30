"""Version-pinned, PIT-compiled forecast jobs on reviewed source bundles.

One-shot schedules bind exact published inputs; they do not fetch future data.
Actuals are append-only monitoring evidence, never training or final holdout labels.
"""
from __future__ import annotations
import csv
import hashlib
import json
import logging
import math
import os
import shutil
import sqlite3
import tempfile
from contextlib import ExitStack, closing
from pathlib import Path
from pydantic import Field, model_validator
from .contracts import Strict, FoundationError, TaskViewInput, DatasetBundleInput, HISTORY_OPERATIONS, content_sha
from .service import hash_file, json_text, utcnow
from .temporal import parse_time
from .standardization_jobs import StandardizationJobs, MAX_ATTEMPTS
from . import partition_model_results as pm, partitioned_views as pv
from .raw_frozen import RawSourceReview, _contract_identity, _compatible, _matrix
from .partition_source_index import PartitionSourceIndex, PartitionRelationIndex
from .task_views import COMPILER_VERSION, compile_task_view
from .audit_index import audit_indices, MAX_AUDIT_ROWS
from .partition_training import PartitionTraining
from .entity_mappings import get as get_mapping
from timepilot.enterprise_security import SecurityError

LOG=logging.getLogger(__name__)
MAX_BYTES=1024**3
COLUMNS=('sample_id','source_row','business_key','entity_id','decision_at','target_at','feature_available_at','prediction')

class ForecastQueueFull(FoundationError):
    """Transient capacity constraint; the caller may retry the same pinned request."""


class ForecastRequest(Strict):
    model_job_id: str=Field(pattern=r'^[a-f0-9]{64}$')
    model_sha256: str=Field(pattern=r'^[a-f0-9]{64}$')
    bundle_id: str=Field(pattern=r'^[a-f0-9]{24}$')
    decision_from: str=Field(max_length=80)
    decision_before: str=Field(max_length=80)
    as_of: str=Field(max_length=80)
    run_at: str|None=Field(default=None,max_length=80)
    replacement_reviews: dict[str,str]=Field(default_factory=dict,max_length=12)
    partition_rows: int=Field(default=5000,ge=100,le=20000)
    confirm: bool=False

    @model_validator(mode='after')
    def check(self):
        a,b,c=(parse_time(v,None,name='forecast clock') for v in (self.decision_from,self.decision_before,self.as_of))
        if not a<b<=c:raise ValueError('Require decision_from < decision_before <= as_of')
        if self.run_at and parse_time(self.run_at,None,name='run_at')<c:raise ValueError('Schedule cannot precede as_of')
        if any(len(v.strip())<12 or len(v)>800 for v in self.replacement_reviews.values()):raise ValueError('Replacement notes must be 12–800 characters')
        return self

class ActualItem(Strict):
    sample_id: str=Field(pattern=r'^[a-f0-9]{32}$')
    actual: float
    available_at: str=Field(max_length=80)

class ActualBatch(Strict):
    manifest_sha256: str=Field(pattern=r'^[a-f0-9]{64}$')
    evaluation_as_of: str=Field(max_length=80)
    source_reference: str=Field(min_length=3,max_length=500)
    items: list[ActualItem]=Field(min_length=1,max_length=5000)
    confirm: bool=False


def _clock(v):return parse_time(v,None,name='forecast clock')


def _model(service,pid,jid,sha=None):
    folder,receipt=pm._load(service,pid,jid)
    raw=pm.download(service,pid,jid,'model');model=json.loads(raw)
    if sha is not None and receipt['model_sha256']!=sha:raise FoundationError('Frozen model digest mismatch')
    _,source=pv._manifest(service,pid,model['asset_id'])
    if source['identity']!=model['source_identity'] or source['manifest_sha256']!=model['feature_manifest_sha256'] or source['identity']['compiler']!=COMPILER_VERSION:
        raise FoundationError('Frozen recipe or compiler identity changed')
    spec=TaskViewInput.model_validate(source['identity']['request']['specification'])
    if spec.anchor_kind!='temporal' or not spec.anchor_id or spec.compile_backend!='python':raise FoundationError('Temporal Python recipe required')
    return model,receipt,spec,source


def _sources(service,pid,bundle):
    assets={};sources={};refs={}
    for b in bundle['assets']:
        sem,src,review=service.semantic(pid,b['asset_id'],b['version_id'],b['semantic_sha256'])
        sha=src['version']['data_sha256'];n=src['manifest']['row_count']
        if not 1<=n<=MAX_AUDIT_ROWS or review['row_count']!=n or hash_file(src['path'])!=sha:raise FoundationError('Forecast source changed or exceeds row budget')
        alias=b['alias'];assets[alias]={'semantic':sem,'data_sha256':sha};sources[alias]=src
        refs[alias]={**b,'source_sha256':sha,'contract_identity':_contract_identity(sem),'inference_target':review.get('audit',{}).get('inference_target'),'rows':n}
    if sum(r['rows'] for r in refs.values())>4_000_000:raise FoundationError('Forecast total source row budget exceeded')
    return assets,sources,refs


def _root(service,pid):return Path(service.root)/hashlib.sha256(pid.encode()).hexdigest()[:24]/'partition_forecasts'


def _verify(folder,expected=None,full=False):
    try:
        d=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
        if d['format']!='pit-partition-forecast-v1' or content_sha({k:v for k,v in d.items() if k!='manifest_sha256'})!=d['manifest_sha256'] or (expected and expected!=d['manifest_sha256']):raise FoundationError('Forecast manifest checksum mismatch')
        if sum(p['rows'] for p in d['parts'])!=d['rows'] or not d['rows']:raise FoundationError('Forecast membership mismatch')
        if full:
            pm._checked(folder/'index.sqlite',d['index_sha256'])
            for p in d['parts']:
                pm._checked(folder/f"{p['partition']:05}.csv",p['sha256']);pm._checked(folder/f"{p['partition']:05}.json",p['lineage_sha256'])
        return d
    except (OSError,ValueError,KeyError,TypeError) as exc:
        if isinstance(exc,FoundationError):raise
        raise FoundationError('Invalid forecast asset') from exc


def _prepare(service,pid,q,progress=lambda *a:None):
    model,receipt,spec,source=_model(service,pid,q.model_job_id,q.model_sha256)
    pv._source_check(service,pid,source)
    old=service.bundle(pid,spec.bundle_id);new=service.bundle(pid,q.bundle_id)
    oldassets,olds,oldrefs=_sources(service,pid,old);assets,sources,refs=_sources(service,pid,new);anchor=spec.anchor_alias
    _compatible(old,new,oldrefs,refs,anchor,q.replacement_reviews)
    shifted=bool(spec.calendar_horizon or spec.forecast_horizon_seconds is not None)
    if any(r['inference_target'] is not None and (a!=anchor or r['inference_target']!=spec.target_column) for a,r in refs.items()):raise FoundationError('Inference-only review differs from frozen target or alias')
    # For a shifted forecast, the anchor may have a historical observed Y, but
    # its future target must be missing. Same-row Y requires inference review.
    if not shifted and refs[anchor]['inference_target']!=spec.target_column:raise FoundationError('Same-row forecast requires an inference-only anchor audit')
    start,end,asof=map(_clock,(q.decision_from,q.decision_before,q.as_of))
    # Conservative boundary: include even original source rows not emitted into
    # supervised view, and their known outcome clocks. No new version can replay
    # the old cohort by changing sample IDs or partition size.
    oldsem=oldassets[anchor]['semantic'];boundary=_clock(model['final_from'])
    for n,row in pv._rows(olds[anchor],oldrefs[anchor]['rows']):
        boundary=max(boundary,parse_time(row[spec.decision_at],oldsem.time_zone,name='original decision'))
        for col in {oldsem.label_mature_at,oldsem.event_time,oldsem.known_at,oldsem.consumer_received_at,oldsem.revision_known_at,spec.target_at}-{None}:
            if str(row.get(col) or '').strip():boundary=max(boundary,parse_time(row[col],oldsem.time_zone,name='original cohort clock'))
        if n%10000==0:progress('checking_original',n,oldrefs[anchor]['rows'])
    if start<=boundary:raise FoundationError('Forecast range overlaps original supervised cohort or maturity boundary')
    if hash_file(olds[anchor]['path'])!=oldrefs[anchor]['source_sha256']:raise FoundationError('Original source changed')
    return model,receipt,spec,source,new,assets,sources,refs,olds,oldrefs,anchor,shifted,start,end,asof,boundary


def _compile(service,pid,jid,q,progress):
    # A committed asset is an immutable receipt. Recover the terminal task
    # without re-reading sources that might have been archived after publication.
    # New jobs still run all source/semantic/time checks below.
    dest=_root(service,pid)/jid
    if dest.exists():
        d=_verify(dest,full=True);identity=d['identity']
        if (identity['project_id']!=pid or identity['job_id']!=jid or
            identity['request']!=q.model_dump(mode='json') or identity['model_sha256']!=q.model_sha256 or
            d.get('production_eligible') is not False or _clock(d['published_at'])<_clock(q.as_of)):
            raise FoundationError('Published forecast identity mismatch')
        return d
    model,receipt,spec,source,new,assets,sources,refs,olds,oldrefs,anchor,shifted,start,end,asof,boundary=_prepare(service,pid,q,progress)
    if asof>_clock(utcnow()):raise FoundationError('Cannot execute before as_of')
    spec=spec.model_copy(update={'bundle_id':q.bundle_id,'max_rows':q.partition_rows})
    new['mapping_sets']={r['name']:get_mapping(service,pid,r['crosswalk_id']) for r in new['relations'] if r.get('crosswalk_id')}
    sem=assets[anchor]['semantic'];src=sources[anchor];count=refs[anchor]['rows'];root=_root(service,pid);root.mkdir(parents=True,exist_ok=True);dest=root/jid
    identity={'project_id':pid,'job_id':jid,'request':q.model_dump(mode='json'),'model_sha256':receipt['model_sha256'],'feature_manifest_sha256':source['manifest_sha256'],'source_refs':refs,'original_refs':oldrefs,'bundle_sha256':new['document_sha256'],'compiler':COMPILER_VERSION,'original_boundary':boundary.isoformat()}
    if dest.exists():
        d=_verify(dest,full=True)
        if d['identity']!=identity:raise FoundationError('Published forecast identity mismatch')
        return d
    from .forecast_monitoring import Profile, training_reference, compare
    reference,training_membership=training_reference(service,pid,model,progress)
    current=Profile(model['features'],model['train_mean_x'],model['train_scale_x'],44001)
    indexed=shifted or any(f.operation in HISTORY_OPERATIONS for f in spec.features)
    with tempfile.TemporaryDirectory(prefix='.staging-'+jid+'-',dir=root) as tmp, ExitStack() as stack:
        work=Path(tmp);stage=work/'asset';stage.mkdir();history=relations=None
        compile_task_view(specification=spec,bundle=new,assets=assets,rows={},schema_only=True)
        if indexed:
            history=PartitionSourceIndex(work/'observations.sqlite',sem,shifted);stack.callback(history.close)
            for n,row in pv._rows(src,count):
                history.add(n,row)
                if n%10000==0:progress('indexing_history',n,count)
            history.finish()
        if new['relations']:
            relations=PartitionRelationIndex(work/'relations.sqlite');stack.callback(relations.close)
            total_right=sum(r['rows'] for a,r in refs.items() if a!=anchor);done=0
            for alias,right in sources.items():
                if alias==anchor:continue
                rels=[r for r in new['relations'] if r['right_alias']==alias]
                for n,row in pv._rows(right,refs[alias]['rows']):
                    relations.add(rels,n,row);done+=1
                    if done%10000==0:progress('indexing_relations',done,total_right)
            relations.finish()
        db=sqlite3.connect(stage/'index.sqlite');stack.callback(db.close)
        db.execute('CREATE TABLE predictions(sample_id TEXT PRIMARY KEY,source_row INTEGER,business_key TEXT,entity_id TEXT,decision_at TEXT,target_at TEXT,feature_available_at TEXT,prediction REAL,partition INTEGER) WITHOUT ROWID')
        parts=[];chunk=[];emitted=0;byte_count=0;issues={}
        def flush():
            nonlocal emitted,byte_count
            if not chunk:return
            positions=frozenset(n for n,_ in chunk)
            compiled=compile_task_view(specification=spec,bundle=new,assets=assets,rows={anchor:chunk},inference_rows=positions,source_index=history,relation_index=relations)
            if compiled['row_count']!=len(chunk) or {'target','label_mature_at'}&set(compiled['columns']) or {r['source_row'] for r in compiled['rows']}!=positions:raise FoundationError('Inference member or label contract mismatch')
            rows=compiled['rows'];links=compiled['lineage'];matrix=_matrix(rows,model['features']);current.add(matrix);z=pm.predict(model,matrix);number=len(parts)+1;keys={n:r[spec.anchor_id] for n,r in chunk};items=[]
            if len(rows)!=len(links) or len(rows)!=len(z):raise FoundationError('Prediction/lineage row mismatch')
            for r,l,p in zip(rows,links,z):
                if r['sample_id']!=l['sample_id'] or _clock(r['feature_available_at'])>_clock(r['decision_at']):raise FoundationError('Prediction lineage/clock mismatch')
                if not math.isfinite(float(p)) or abs(float(p))>1e100:raise FoundationError('Forecast numerical output outside supported finite range')
                items.append((r['sample_id'],r['source_row'],keys[r['source_row']],r['entity_id'],r['decision_at'],r.get('target_at',''),r['feature_available_at'],float(p)))
            file=stage/f'{number:05}.csv';lineage=stage/f'{number:05}.json'
            with file.open('w',encoding='utf-8',newline='') as f:
                w=csv.writer(f);w.writerow(COLUMNS);w.writerows(items);f.flush();os.fsync(f.fileno())
            pm._write(lineage,links)
            try:db.executemany('INSERT INTO predictions VALUES(?,?,?,?,?,?,?,?,?)',[(*r,number) for r in items]);db.commit()
            except sqlite3.IntegrityError as exc:raise FoundationError('Duplicate forecast sample') from exc
            byte_count+=file.stat().st_size+lineage.stat().st_size
            if byte_count+ (stage/'index.sqlite').stat().st_size>MAX_BYTES:raise FoundationError('Forecast asset exceeds 1 GiB storage budget')
            parts.append({'partition':number,'rows':len(items),'sha256':hash_file(file),'lineage_sha256':hash_file(lineage)})
            for k,v in compiled['issues'].items():issues[k]=issues.get(k,0)+v
            emitted+=len(items);chunk.clear()
        with audit_indices(count,directory=work) as indices:
            seen=indices('forecast-anchor')
            for n,row in pv._rows(src,count):
                decision=parse_time(row[spec.decision_at],sem.time_zone,name='forecast decision')
                if start<=decision<end:
                    key=row[spec.anchor_id]
                    if not key.strip() or not seen.add_if_new((key,decision.isoformat())):raise FoundationError('Duplicate or blank business forecast anchor')
                    chunk.append((n,row))
                    if len(chunk)>=q.partition_rows:flush();progress('predicting',n,count)
                if n%10000==0:progress('predicting',n,count)
            flush()
        db.execute('CREATE UNIQUE INDEX forecast_source_row ON predictions(source_row)');db.commit();db.close()
        if byte_count+(stage/'index.sqlite').stat().st_size>MAX_BYTES:raise FoundationError('Forecast asset exceeds 1 GiB storage budget')
        if not emitted:raise FoundationError('No source members in requested forecast window')
        for aliases,inputs in ((refs,sources),(oldrefs,olds)):
            for a,ref in aliases.items():
                if hash_file(inputs[a]['path'])!=ref['source_sha256']:raise FoundationError('Source changed during forecast')
        _model(service,pid,q.model_job_id,q.model_sha256)
        d={'format':'pit-partition-forecast-v1','published_at':utcnow(),'identity':identity,'rows':emitted,'source_rows':count,'columns':list(COLUMNS),'parts':parts,'index_sha256':hash_file(stage/'index.sqlite'),'issues':issues,'production_eligible':False,'scope':'reviewed PIT forecast; retrospective replay if decision precedes execution; not independent evaluation'}
        d['feature_drift']={**compare(reference,current),'train_membership_sha256':training_membership,'reference_source':'frozen_profile' if 'drift_reference_sha256' in receipt else 'legacy_training_scan','reference_sha256':receipt.get('drift_reference_sha256')}
        d['manifest_sha256']=content_sha(d);pm._write(stage/'manifest.json',d)
        _verify(stage,d['manifest_sha256'],True);progress('publishing',count,count);os.replace(stage,dest);return d


class PartitionForecasts(StandardizationJobs):
    def __init__(self,service):
        self.service=service;self.catalog=service.catalog;self.lock=Path(service.root)/'forecast-worker.lock'
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS df_partition_forecasts(job_id TEXT PRIMARY KEY,project_id TEXT NOT NULL,owner_id TEXT NOT NULL,request TEXT NOT NULL,request_sha256 TEXT NOT NULL,run_at TEXT NOT NULL,status TEXT NOT NULL,phase TEXT NOT NULL,attempts INTEGER NOT NULL DEFAULT 0,done INTEGER NOT NULL DEFAULT 0,total INTEGER NOT NULL DEFAULT 0,result TEXT,result_sha256 TEXT,error TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS df_forecast_actuals(job_id TEXT NOT NULL,sample_id TEXT NOT NULL,actual REAL NOT NULL,available_at TEXT NOT NULL,evaluation_as_of TEXT NOT NULL,source_reference TEXT NOT NULL,actor TEXT NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(job_id,sample_id))''')
            from .actual_revisions import initialize
            initialize(db)

    def _row(self,pid,jid,actor):
        with self.catalog._db() as db:r=db.execute('SELECT * FROM df_partition_forecasts WHERE project_id=? AND job_id=? AND owner_id=?',(pid,jid,actor)).fetchone()
        if r is None:raise KeyError('Forecast job not found')
        return dict(r)

    def _public(self,r):
        out={k:r[k] for k in ('job_id','status','phase','run_at','attempts','done','total','error','created_at','updated_at')};out['request']=self._document(r,'request')
        if r['result'] is not None:out['result']=self._document(r,'result')
        return out

    def get(self,pid,jid):return self._public(self._row(pid,jid,self._actor(pid,write=False)))

    def list(self,pid):
        actor=self._actor(pid,write=False)
        with self.catalog._db() as db:rows=db.execute('SELECT * FROM df_partition_forecasts WHERE project_id=? AND owner_id=? ORDER BY created_at DESC LIMIT 100',(pid,actor)).fetchall()
        return {'items':[self._public(dict(r)) for r in rows]}

    def version(self,pid,jid):
        self._actor(pid,write=False);m,d,s,_=_model(self.service,pid,jid)
        return {'model_job_id':jid,'model_sha256':d['model_sha256'],'feature_manifest_sha256':m['feature_manifest_sha256'],'bundle_id':s.bundle_id,'anchor_alias':s.anchor_alias,'target_column':s.target_column,'has_target_clock':bool(s.target_at or s.forecast_horizon_seconds is not None or s.calendar_horizon is not None),'features':m['features'],'production_eligible':False}

    def versions(self,pid):
        actor=self._actor(pid,write=False);PartitionTraining(self.service)
        with self.catalog._db() as db:rows=db.execute("SELECT job_id FROM df_partition_training WHERE project_id=? AND owner_id=? AND status='completed' ORDER BY created_at DESC LIMIT 100",(pid,actor)).fetchall()
        items=[]
        for r in rows:
            try:items.append(self.version(pid,r['job_id']))
            except KeyError:continue # legacy completed job, no frozen asset
        return {'items':items}

    def review_source(self,pid,jid,q:RawSourceReview):
        self._actor(pid)
        if not q.confirm or len(q.review_note.strip())<12:raise FoundationError('Confirm compatible anchor review')
        _,_,spec,_=_model(self.service,pid,jid);old=self.service.bundle(pid,spec.bundle_id);binding=next(b for b in old['assets'] if b['alias']==spec.anchor_alias)
        sem,_,_=self.service.semantic(pid,binding['asset_id'],binding['version_id'],binding['semantic_sha256'])
        if (q.asset_id,q.version_id)==(binding['asset_id'],binding['version_id']):raise FoundationError('Select new source version')
        incoming=sem.model_copy(update={'asset_id':q.asset_id,'version_id':q.version_id,'review_note':q.review_note})
        from .standardization import output_run,get_run
        standard=output_run(self.service,pid,q.asset_id,q.version_id)
        if standard:
            d=get_run(self.service,pid,standard)
            if d['status']!='published' or d.get('inference_target')!=spec.target_column:raise FoundationError('Select compatible published inference standardization')
            actual,_,_=self.service.semantic(pid,q.asset_id,q.version_id,d['semantic_sha256'])
            if _contract_identity(actual)!=_contract_identity(sem):raise FoundationError('Frozen semantic contract changed')
            sig=d['semantic_sha256']
        else:sig=self.service.register_semantic(pid,incoming,inference_target=spec.target_column)['semantic_sha256']
        bindings=[{**b,'asset_id':q.asset_id,'version_id':q.version_id,'semantic_sha256':sig} if b['alias']==spec.anchor_alias else b for b in old['assets']]
        bundle=self.service.create_bundle(pid,DatasetBundleInput.model_validate({'name':'Partition forecast '+q.version_id[:60],'assets':bindings,'relations':old['relations'],'confirm':True}))
        return {'bundle_id':bundle['bundle_id'],'semantic_sha256':sig,'replacement_reviews':{spec.anchor_alias:q.review_note} if q.asset_id!=binding['asset_id'] else {},'scope':'inference_only'}

    def preflight(self,pid,q):
        self._actor(pid,write=False)
        model,receipt,spec,source,new,assets,sources,refs,olds,oldrefs,anchor,shifted,start,end,asof,boundary=_prepare(self.service,pid,q)
        sem=assets[anchor]['semantic'];selected=0;observed=0
        for _,row in pv._rows(sources[anchor],refs[anchor]['rows']):
            decision=parse_time(row[spec.decision_at],sem.time_zone,name='forecast decision')
            if start<=decision<end:
                selected+=1
                if not shifted and str(row.get(spec.target_column) or '').strip():observed+=1
        if not selected or observed:raise FoundationError('No eligible no-label forecast window or observed target present')
        if hash_file(sources[anchor]['path'])!=refs[anchor]['source_sha256']:raise FoundationError('Forecast source changed during preview')
        return {'model_job_id':q.model_job_id,'model_sha256':receipt['model_sha256'],'bundle_id':q.bundle_id,'selected_rows':selected,'source_rows':refs[anchor]['rows'],'original_boundary':boundary.isoformat(),'has_target_clock':bool(spec.target_at or shifted),'shifted_target_requires_worker_check':shifted,'tools':['verify_model','verify_source_contracts','scan_original_boundary','check_forecast_membership'],'writes_performed':0,'notice':'Read-only preflight; worker revalidates all inputs and compiles PIT features. No predictions or training.'}

    def submit(self,pid,q):
        actor=self._actor(pid)
        if not q.confirm:raise FoundationError('Confirm pinned forecast request')
        _model(self.service,pid,q.model_job_id,q.model_sha256);self.service.bundle(pid,q.bundle_id)
        if not q.run_at and _clock(q.as_of)>_clock(utcnow()):raise FoundationError('Future as_of requires explicit schedule')
        doc=q.model_dump(mode='json');digest=content_sha(doc);jid=content_sha({'project':pid,'owner':actor,'request':digest});now=utcnow();due=_clock(q.run_at or now).isoformat()
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE');old=db.execute('SELECT * FROM df_partition_forecasts WHERE job_id=?',(jid,)).fetchone()
            if old:return self._public(dict(old))
            if db.execute("SELECT count(*) FROM df_partition_forecasts WHERE project_id=? AND status IN ('queued','running')",(pid,)).fetchone()[0]>=20:raise ForecastQueueFull('Forecast queue full')
            db.execute("INSERT INTO df_partition_forecasts(job_id,project_id,owner_id,request,request_sha256,run_at,status,phase,created_at,updated_at) VALUES(?,?,?,?,?,?,'queued','queued',?,?)",(jid,pid,actor,json_text(doc),digest,due,now,now))
        return self.get(pid,jid)

    def retry(self,pid,jid):
        actor=self._actor(pid);self._row(pid,jid,actor)
        with self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute("SELECT count(*) FROM df_partition_forecasts WHERE project_id=? AND status IN ('queued','running')",(pid,)).fetchone()[0]>=20:raise ForecastQueueFull('Forecast queue full')
            r=db.execute("UPDATE df_partition_forecasts SET status='queued',phase='queued',error=NULL,updated_at=? WHERE job_id=? AND status='failed' AND attempts<?",(utcnow(),jid,MAX_ATTEMPTS))
            if r.rowcount!=1:raise FoundationError('Only failed jobs below attempt limit may retry')
        return self.get(pid,jid)

    def cancel(self,pid,jid):
        actor=self._actor(pid);self._row(pid,jid,actor)
        with self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE');r=db.execute("UPDATE df_partition_forecasts SET status='cancelled',phase='cancelled',updated_at=? WHERE job_id=? AND status='queued'",(utcnow(),jid))
            if r.rowcount!=1:raise FoundationError('Only queued forecasts can be cancelled')
        return self.get(pid,jid)

    def _work_locked(self):
        with self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE');r=db.execute("SELECT * FROM df_partition_forecasts WHERE status='running' OR (status='queued' AND run_at<=?) ORDER BY CASE status WHEN 'running' THEN 0 ELSE 1 END,run_at LIMIT 1",(utcnow(),)).fetchone()
            if not r:return False
            r=dict(r);jid=r['job_id'];pid=r['project_id'];db.execute("UPDATE df_partition_forecasts SET status='running',phase='verifying',attempts=attempts+1,done=0,total=0,updated_at=? WHERE job_id=?",(utcnow(),jid))
        def progress(phase,done,total):
            with self.catalog._db() as db:db.execute('UPDATE df_partition_forecasts SET phase=?,done=?,total=?,updated_at=? WHERE job_id=?',(phase,done,total,utcnow(),jid))
        try:
            for p in _root(self.service,pid).glob('.staging-'+jid+'-*'):
                if p.is_dir() and not p.is_symlink():shutil.rmtree(p)
            if r['attempts']>=MAX_ATTEMPTS and not (_root(self.service,pid)/jid).exists():raise FoundationError('Interrupted forecast attempt limit reached')
            with self._owner(pid,r['owner_id']):
                self.catalog.writable(pid)
                request=self._document(r,'request')
                if content_sha({'project':pid,'owner':r['owner_id'],'request':r['request_sha256']})!=jid:
                    raise FoundationError('Forecast job identity mismatch')
                d=_compile(self.service,pid,jid,ForecastRequest.model_validate(request),progress)
            result={'manifest_sha256':d['manifest_sha256'],'rows':d['rows'],'partition_count':len(d['parts'])}
            with self.catalog._db() as db:db.execute("UPDATE df_partition_forecasts SET status='succeeded',phase='complete',result=?,result_sha256=?,error=NULL,updated_at=? WHERE job_id=?",(json_text(result),content_sha(result),utcnow(),jid))
        except Exception as exc:
            LOG.exception('Forecast failed %s',jid)
            error=str(exc)[:1200] if isinstance(exc,(FoundationError,SecurityError,ValueError)) else 'Forecast execution failed; inspect system logs'
            with self.catalog._db() as db:db.execute("UPDATE df_partition_forecasts SET status='failed',phase='failed',error=?,updated_at=? WHERE job_id=?",(error,utcnow(),jid))
        return True

    def _asset(self,pid,jid,full=False):
        r=self._row(pid,jid,self._actor(pid,write=False))
        if r['status']!='succeeded':raise FoundationError('Forecast not published')
        folder=_root(self.service,pid)/jid;d=_verify(folder,self._document(r,'result')['manifest_sha256'],full)
        if d['identity']['project_id']!=pid or d['identity']['job_id']!=jid or content_sha(d['identity']['request'])!=r['request_sha256']:raise FoundationError('Forecast receipt mismatch')
        return folder,d

    def manifest(self,pid,jid):return self._asset(pid,jid,True)[1]

    def download(self,pid,jid,number,kind):
        folder,d=self._asset(pid,jid)
        if not 1<=number<=len(d['parts']) or kind not in ('data','lineage'):raise KeyError('Unknown forecast partition')
        part=d['parts'][number-1];path=folder/(f'{number:05}'+('.csv' if kind=='data' else '.json'))
        try:raw=path.read_bytes()
        except OSError as exc:raise FoundationError('Forecast partition missing') from exc
        if hashlib.sha256(raw).hexdigest()!=part['sha256' if kind=='data' else 'lineage_sha256']:raise FoundationError('Forecast partition checksum mismatch')
        return raw

    def _index(self,folder,d):
        path=folder/'index.sqlite';pm._checked(path,d['index_sha256']);db=sqlite3.connect(path.resolve().as_uri()+'?mode=ro&immutable=1',uri=True);db.row_factory=sqlite3.Row;return db

    def query(self,pid,jid,offset=0,limit=50):
        if not 0<=offset<=1_000_000 or not 1<=limit<=200:raise FoundationError('Invalid forecast pagination')
        folder,d=self._asset(pid,jid)
        with closing(self._index(folder,d)) as db,self.catalog._db() as cat:
            cat.execute('BEGIN')  # consistent actual snapshot for page and monitoring
            rows=[dict(r) for r in db.execute('SELECT * FROM predictions ORDER BY source_row LIMIT ? OFFSET ?',(limit,offset))]
            for r in rows:
                a=cat.execute('SELECT actual,available_at,source_reference,evaluation_as_of,actor,created_at FROM df_forecast_actuals WHERE job_id=? AND sample_id=?',(jid,r['sample_id'])).fetchone();r['actual']=a['actual'] if a else None;r['residual']=r['prediction']-a['actual'] if a else None;r['actual_available_at']=a['available_at'] if a else None;r['actual_evidence']=dict(a) if a else None
            # Accumulate all monitoring evidence without loading all predictions.
            count=0;ae=se=den=bias=0.
            for a in cat.execute('SELECT sample_id,actual FROM df_forecast_actuals WHERE job_id=?',(jid,)):
                p=db.execute('SELECT prediction FROM predictions WHERE sample_id=?',(a['sample_id'],)).fetchone()
                if p is None:raise FoundationError('Actual refers to missing prediction')
                e=p['prediction']-a['actual'];count+=1;ae+=abs(e);se+=e*e;den+=abs(a['actual']);bias+=e
        wape=ae/den if den else None
        if wape is not None and not math.isfinite(wape):wape=None
        return {'manifest_sha256':d['manifest_sha256'],'rows':d['rows'],'offset':offset,'limit':limit,'items':rows,'monitoring':{'matched':count,'pending':d['rows']-count,'mae':ae/count if count else None,'rmse':math.sqrt(se/count) if count else None,'wape':wape,'wape_status':'available' if wape is not None else 'undefined_zero_or_nonfinite_ratio','bias':bias/count if count else None,'scope':'user supplied actuals; monitoring only'}}

    def backfill(self,pid,jid,q):
        actor=self._actor(pid)
        if not q.confirm:raise FoundationError('Confirm actual value evidence')
        folder,d=self._asset(pid,jid)
        if q.manifest_sha256!=d['manifest_sha256']:raise FoundationError('Forecast version changed')
        cutoff=_clock(q.evaluation_as_of)
        if cutoff>_clock(utcnow()):raise FoundationError('Actual evaluation cutoff in future')
        if len({a.sample_id for a in q.items})!=len(q.items):raise FoundationError('Duplicate actual batch member')
        with closing(self._index(folder,d)) as db,self.catalog._db() as cat:
            cat.execute('BEGIN IMMEDIATE');inserted=0
            for a in q.items:
                p=db.execute('SELECT target_at FROM predictions WHERE sample_id=?',(a.sample_id,)).fetchone()
                if p is None or not p['target_at']:raise FoundationError('Actual requires existing sample and explicit target time')
                available=_clock(a.available_at)
                if not _clock(p['target_at'])<=available<=cutoff or not math.isfinite(a.actual) or abs(a.actual)>1e100:raise FoundationError('Invalid actual value or maturity clock')
                old=cat.execute('SELECT actual,available_at,source_reference FROM df_forecast_actuals WHERE job_id=? AND sample_id=?',(jid,a.sample_id)).fetchone();record=(a.actual,available.isoformat(),q.source_reference)
                if old:
                    if tuple(old)!=record:raise FoundationError('Actual is immutable; conflicting revision rejected')
                    continue
                cat.execute('INSERT INTO df_forecast_actuals VALUES(?,?,?,?,?,?,?,?)',(jid,a.sample_id,a.actual,available.isoformat(),cutoff.isoformat(),q.source_reference,actor,utcnow()));inserted+=1
        return {'inserted':inserted,'manifest_sha256':d['manifest_sha256'],'monitoring':self.query(pid,jid,0,1)['monitoring']}
