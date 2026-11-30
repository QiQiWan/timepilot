"""Durable single-host sequence jobs and one-shot rolling final evaluation.

The final block is an internal experimental holdout, not a blind source vault.
Ordinary legacy endpoints and raw asset access retain their existing semantics.
"""
from __future__ import annotations
import json
from datetime import timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4
from pydantic import Field, model_validator
from .contracts import Strict, FoundationError, content_sha
from .service import json_text, utcnow
from .temporal import parse_time
from .sequence_forecast import SequenceRequest, run, _advance
from .sequence_planning import SequenceComparisonRequest, plan, compare
from .sequence_execution import SequenceExecution, SequenceStopped
from .model_assets import ModelAssets, _source, _verified
from timepilot.project_migrations import catalog_startup_lock

ENGINE='sequence-jobs-v1'
MAX_ATTEMPTS=3
ACTIVE=('queued','running','final_queued','final_running','cancel_requested')

class SequenceFinalBlock(Strict):
    origins:list[str]=Field(min_length=1,max_length=3)
    evaluation_as_of:str=Field(min_length=10,max_length=80)
    confirm_rolling_refit:bool=False

class SequenceJobRequest(Strict):
    kind:Literal['forecast','comparison','study']
    forecast:SequenceRequest|None=None
    comparison:SequenceComparisonRequest|None=None
    final:SequenceFinalBlock|None=None
    wall_seconds:int=Field(default=120,ge=10,le=180)

    @model_validator(mode='after')
    def check(self):
        if self.kind=='forecast':
            if self.forecast is None or self.comparison or self.final:raise ValueError('Forecast request only')
        elif self.forecast or self.comparison is None or (self.final is not None)!=(self.kind=='study'):
            raise ValueError('Comparison required; final block only for study')
        if self.final and not self.final.confirm_rolling_refit:raise ValueError('Explicit rolling final refit confirmation required')
        return self

class SequenceJobSubmission(Strict):
    request:SequenceJobRequest
    expected_preview_sha256:str=Field(pattern=r'^[a-f0-9]{64}$')
    confirm:bool=False

class SequenceFinalConfirmation(Strict):
    expected_development_sha256:str=Field(pattern=r'^[a-f0-9]{64}$')
    confirm:bool=False


def _request(q):return q.forecast if q.forecast else q.comparison.plan.template


def _final_members(sem,q,block):
    # Pure calendar arithmetic: do not inspect final label existence or value.
    origins=[parse_time(v,sem.time_zone,name='final origin') for v in block.origins]
    dev=[parse_time(v,sem.time_zone,name='development origin') for v in q.origins]
    cutoff=parse_time(q.evaluation_as_of,sem.time_zone,name='development cutoff')
    final_cutoff=parse_time(block.evaluation_as_of,sem.time_zone,name='final cutoff')
    if origins!=sorted(set(origins)) or min(origins)<=max(max(dev),cutoff):
        raise FoundationError('Final origins must be unique, increasing and strictly after development evaluation cutoff')
    grid=[parse_time(q.history_start_at,sem.time_zone,name='history start')]
    while grid[-1]<origins[-1]:
        if len(grid)>=600:raise FoundationError('Final origin grid exceeds bound')
        grid.append(_advance(grid[-1],sem,q))
    if any(v not in grid for v in dev+origins):raise FoundationError('Final/development origin off reviewed grid')
    for _ in range(max(q.horizons)):grid.append(_advance(grid[-1],sem,q))
    if cutoff<grid[grid.index(dev[-1])+max(q.horizons)] or final_cutoff<grid[grid.index(origins[-1])+max(q.horizons)]:
        raise FoundationError('Evaluation cutoff precedes target')
    members=[]
    for origin in origins:
        for entity in q.entities or ['']:
            for h in sorted(q.horizons):
                members.append({'entity':entity,'origin_at':origin.isoformat(),'decision_at':(origin+timedelta(seconds=q.decision_delay_seconds)).isoformat(),'horizon':h,'target_at':grid[grid.index(origin)+h].isoformat()})
    return members


class SequenceJobs:
    def __init__(self,service):
        self.service=service;self.catalog=service.catalog;self.registry=ModelAssets(service);self.auth=self.registry.auth
        self.lock=Path(service.root)/'sequence-worker.lock'
        with self.catalog._lock,self.catalog._db() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS df_sequence_jobs(
            job_id TEXT PRIMARY KEY,project_id TEXT NOT NULL,owner_id TEXT NOT NULL,asset_id TEXT NOT NULL,version_id TEXT NOT NULL,
            kind TEXT NOT NULL,status TEXT NOT NULL,phase TEXT NOT NULL,request TEXT NOT NULL,request_sha256 TEXT NOT NULL,
            preview TEXT NOT NULL,preview_sha256 TEXT NOT NULL,study_key TEXT,attempts INTEGER NOT NULL DEFAULT 0,
            epoch INTEGER NOT NULL DEFAULT 0,numeric_children_done INTEGER NOT NULL DEFAULT 0,development_id TEXT,final_id TEXT,selection TEXT,selection_sha256 TEXT,
            cost TEXT,error TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
            CREATE UNIQUE INDEX IF NOT EXISTS idx_sequence_study ON df_sequence_jobs(project_id,study_key) WHERE study_key IS NOT NULL;
            CREATE INDEX IF NOT EXISTS idx_sequence_queue ON df_sequence_jobs(status,created_at);''')

    def preview(self,pid,aid,vid,req):
        self.auth._actor(pid)
        req=SequenceJobRequest.model_validate(req.model_dump(mode='json'));q=_request(req)
        sem,source=_source(self.service,pid,aid,vid,q.semantic_sha256)
        future=None
        if q.future:_,future=_source(self.service,pid,q.future.asset_id,q.future.version_id,q.future.semantic_sha256)
        final=[]
        if req.final:final=_final_members(sem,q,req.final)
        if req.forecast:
            pf=run(self.service,pid,aid,vid,q,preflight=True)
            detail={'prediction_count':pf['prediction_count'],'training_windows':pf['training_windows'],'prediction_members':pf['prediction_members']}
        else:
            p=plan(self.service,pid,aid,vid,req.comparison.plan)
            if p['plan_sha256']!=req.comparison.expected_plan_sha256:raise FoundationError('Plan changed; preview and confirm again')
            detail={'plan_sha256':p['plan_sha256'],'candidates':p['candidates']}
        # Same bytes and target across aliases/semantic revisions, regardless of
        # feature order or chosen entity subset. Different source bytes require a new external review.
        study_key=content_sha({'source_sha256':source['source_sha256'],'target':q.target}) if req.final else None
        out={'engine':ENGINE,'request':req.model_dump(mode='json'),'source':source,'future':future,'detail':detail,
             'final_members':final,'final_members_sha256':content_sha(final),'study_key':study_key,
             'scope':'internal_rolling_refit_holdout' if req.final else 'development_or_inference',
             'notice':'Final members calendar-only; no final target values checked. Raw assets and legacy endpoints are not blind. Final rolling refit may use earlier final labels only once mature.'}
        out['preview_sha256']=content_sha(out);return out

    def _row(self,pid,jid,owner):
        with self.catalog._db() as db:r=db.execute('SELECT * FROM df_sequence_jobs WHERE project_id=? AND job_id=? AND owner_id=?',(pid,jid,owner)).fetchone()
        if not r:raise KeyError('Sequence job not found')
        return dict(r)

    @staticmethod
    def _doc(row,key):
        doc=json.loads(row[key]);expected=row[key+'_sha256']
        actual=content_sha({k:v for k,v in doc.items() if k!='preview_sha256'}) if key=='preview' else content_sha(doc)
        if actual!=expected or key=='preview' and doc.get('preview_sha256')!=expected:raise FoundationError('Sequence job receipt mismatch')
        return doc

    def _public(self,row):
        p=self._doc(row,'preview');self._doc(row,'request')
        out={k:row[k] for k in ('job_id','asset_id','version_id','kind','status','phase','attempts','numeric_children_done','development_id','final_id','error','created_at','updated_at','preview_sha256')}
        out['final_members_sha256']=p['final_members_sha256'];out['final_count']=len(p['final_members']);out['selection']=self._doc(row,'selection') if row['selection'] else None
        out['cost']=json.loads(row['cost']) if row['cost'] else None
        return out

    def get(self,pid,jid):return self._public(self._row(pid,jid,self.auth._actor(pid,write=False)))

    def list(self,pid,aid,vid):
        actor=self.auth._actor(pid,write=False)
        with self.catalog._db() as db:rows=db.execute('SELECT * FROM df_sequence_jobs WHERE project_id=? AND owner_id=? AND asset_id=? AND version_id=? ORDER BY rowid DESC LIMIT 30',(pid,actor,aid,vid)).fetchall()
        return {'items':[self._public(dict(r)) for r in rows]}

    def submit(self,pid,aid,vid,submission):
        actor=self.auth._actor(pid)
        if not submission.confirm:raise FoundationError('Explicit job confirmation required')
        preview=self.preview(pid,aid,vid,submission.request)
        if preview['preview_sha256']!=submission.expected_preview_sha256:raise FoundationError('Job preview changed')
        req=preview['request'];digest=content_sha(req);jid=uuid4().hex;now=utcnow()
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            old=db.execute('SELECT * FROM df_sequence_jobs WHERE project_id=? AND owner_id=? AND preview_sha256=? ORDER BY rowid DESC LIMIT 1',(pid,actor,preview['preview_sha256'])).fetchone()
            if old:return self._public(dict(old))
            if preview['study_key'] and db.execute('SELECT 1 FROM df_sequence_jobs WHERE project_id=? AND study_key=?',(pid,preview['study_key'])).fetchone():raise FoundationError('Final holdout already reserved for these source bytes and target; use original study')
            count=db.execute("SELECT COUNT(*) FROM df_sequence_jobs WHERE project_id=? AND status IN ('queued','running','final_queued','final_running','cancel_requested')",(pid,)).fetchone()[0]
            if count>=20:raise FoundationError('Sequence queue full')
            if db.execute('SELECT COUNT(*) FROM df_sequence_jobs WHERE project_id=?',(pid,)).fetchone()[0]>=500:raise FoundationError('Sequence job history limit reached')
            db.execute('''INSERT INTO df_sequence_jobs(job_id,project_id,owner_id,asset_id,version_id,kind,status,phase,request,request_sha256,preview,preview_sha256,study_key,created_at,updated_at)
            VALUES(?,?,?,?,?,?,'queued','development',?,?,?,?,?,?,?)''',(jid,pid,actor,aid,vid,req['kind'],json_text(req),digest,json_text(preview),preview['preview_sha256'],preview['study_key'],now,now))
        return self.get(pid,jid)

    def cancel(self,pid,jid):
        actor=self.auth._actor(pid);self._row(pid,jid,actor)
        with self.catalog._lock,self.catalog._db() as db:
            cur=db.execute("UPDATE df_sequence_jobs SET status=CASE WHEN status IN ('queued','final_queued','development_ready') THEN 'cancelled' ELSE 'cancel_requested' END,updated_at=? WHERE project_id=? AND job_id=? AND owner_id=? AND status IN ('queued','running','development_ready','final_queued','final_running')",(utcnow(),pid,jid,actor))
            if cur.rowcount!=1:raise FoundationError('Job cannot be cancelled in current state')
        return self.get(pid,jid)

    def retry(self,pid,jid):
        actor=self.auth._actor(pid);self._row(pid,jid,actor)
        with self.catalog._lock,self.catalog._db() as db:
            cur=db.execute("UPDATE df_sequence_jobs SET status='queued',error=NULL,updated_at=? WHERE project_id=? AND job_id=? AND owner_id=? AND phase='development' AND status IN ('failed','cancelled') AND development_id IS NULL AND attempts<?",(utcnow(),pid,jid,actor,MAX_ATTEMPTS))
            if cur.rowcount!=1:raise FoundationError('Only uncommitted development attempts may be retried; final is sealed')
        return self.get(pid,jid)

    def confirm_final(self,pid,jid,confirmation):
        actor=self.auth._actor(pid);r=self._row(pid,jid,actor)
        if not confirmation.confirm or r['status']!='development_ready' or r['development_id']!=confirmation.expected_development_sha256:raise FoundationError('Completed development and matching explicit final confirmation required')
        self._selection(pid,r)
        with self.catalog._lock,self.catalog._db() as db:
            cur=db.execute("UPDATE df_sequence_jobs SET status='final_queued',phase='final',updated_at=? WHERE job_id=? AND status='development_ready' AND development_id=?",(utcnow(),jid,r['development_id']))
            if cur.rowcount!=1:raise FoundationError('Final block already consumed or cancelled')
        return self.get(pid,jid)

    def _selection(self,pid,row):
        saved=self.registry.result(pid,row['development_id'])['document']
        selection=self._doc(row,'selection');preview=self._doc(row,'preview')
        if saved['plan']['plan_sha256']!=preview['detail']['plan_sha256'] or not saved['complete'] or not saved['development_ranking']:
            raise FoundationError('Development comparison incomplete or mismatched')
        winner=saved['development_ranking'][0]['id']
        candidate=next(c for c in preview['detail']['candidates'] if c['id']==winner)
        if selection!={'variant':winner,'request':candidate['request'],'development_id':row['development_id'],'final_members_sha256':preview['final_members_sha256']}:
            raise FoundationError('Frozen final selection mismatch')
        return selection

    def work_once(self):
        try:
            with catalog_startup_lock(self.lock,timeout_seconds=0):return self._work_locked()
        except TimeoutError:return False

    def _work_locked(self):
        # File lock spans claim, execution and atomic commit. Running rows left
        # by a dead worker are sealed for final, explicitly retryable for dev.
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE df_sequence_jobs SET status=CASE WHEN status='cancel_requested' THEN 'cancelled' ELSE 'failed' END,error='Interrupted worker attempt; final never replayed',updated_at=? WHERE status IN ('running','final_running','cancel_requested')",(utcnow(),))
            row=db.execute("SELECT * FROM df_sequence_jobs WHERE status IN ('queued','final_queued') ORDER BY rowid LIMIT 1").fetchone()
            if row is None:return False
            r=dict(row);final=r['phase']=='final';status='final_running' if final else 'running';epoch=r['epoch']+1
            db.execute('UPDATE df_sequence_jobs SET status=?,epoch=?,numeric_children_done=0,attempts=attempts+?,updated_at=? WHERE job_id=?',(status,epoch,0 if final else 1,utcnow(),r['job_id']))
        pid=r['project_id'];jid=r['job_id'];owner=r['owner_id']
        def check():
            with self.auth._owner(pid,owner):self.auth._actor(pid)
            current=self._row(pid,jid,owner)
            if current['epoch']!=epoch or current['status']!=status:raise SequenceStopped('Job cancelled or claim lost')
        execution=None
        try:
            with self.auth._owner(pid,owner):
                req=SequenceJobRequest.model_validate(self._doc(r,'request'));preview=self._doc(r,'preview')
                if preview['engine']!=ENGINE or preview['request']!=req.model_dump(mode='json') or (preview['source']['asset_id'],preview['source']['version_id'])!=(r['asset_id'],r['version_id']):
                    raise FoundationError('Job preview/request identity mismatch; review with current engine')
                def progress(done):
                    with self.catalog._lock,self.catalog._db() as db:
                        db.execute('UPDATE df_sequence_jobs SET numeric_children_done=?,updated_at=? WHERE job_id=? AND epoch=? AND status=?',(done,utcnow(),jid,epoch,status))
                execution=SequenceExecution(check,req.wall_seconds,progress);execution.check(True)
                # Avoid recomputing preview against any final evaluation labels.
                self.registry._check_source(pid,preview['source'])
                if preview['future']:self.registry._check_source(pid,preview['future'])
                if final:
                    selection=self._selection(pid,r);q=SequenceRequest.model_validate({**selection['request'],'origins':req.final.origins,'evaluation_as_of':req.final.evaluation_as_of})
                    doc=run(self.service,pid,r['asset_id'],r['version_id'],q,execution=execution)
                    fields=('entity','origin_at','decision_at','horizon','target_at')
                    members=[{k:a[k] for k in fields} for a in doc['forecasts']]
                    if content_sha(sorted(members,key=json_text))!=content_sha(sorted(preview['final_members'],key=json_text)):raise FoundationError('Final evaluation members changed')
                    doc.pop('result_sha256');doc.update(evaluation_scope='final_rolling_refit',sequence_job_id=jid,development_id=r['development_id'],selection_sha256=r['selection_sha256'],notice='Internal final rolling refit of frozen configuration; later origins may use previously matured labels. Not frozen weights or a blind external test.')
                    doc['result_sha256']=content_sha(doc);kind='sequence';terminal='completed'
                elif req.forecast:
                    doc=run(self.service,pid,r['asset_id'],r['version_id'],req.forecast,execution=execution);kind='sequence';terminal='completed';selection=None
                else:
                    doc=compare(self.service,pid,r['asset_id'],r['version_id'],req.comparison,execution=execution);kind='comparison';terminal='completed';selection=None
                    if req.final and not (doc['complete'] and doc['development_ranking']):terminal='failed'
                    if req.final and doc['complete'] and doc['development_ranking']:
                        winner=doc['development_ranking'][0]['id'];c=next(x for x in preview['detail']['candidates'] if x['id']==winner)
                        selection={'variant':winner,'request':c['request'],'development_id':doc['comparison_sha256'],'final_members_sha256':preview['final_members_sha256']};terminal='development_ready'
                identity=self.registry.validate_result(pid,kind,doc);execution.check(True)
                # Same database transaction: no cancelled/stale claim can publish.
                with self.catalog._lock,self.catalog._db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    cur=db.execute('SELECT status,epoch FROM df_sequence_jobs WHERE job_id=?',(jid,)).fetchone()
                    if cur['status']!=status or cur['epoch']!=epoch:raise SequenceStopped('Claim changed before result commit')
                    self.registry._insert(db,pid,'df_model_results','result_id',identity,doc,kind)
                    cost_doc={'numeric_children':execution.costs,'budget_seconds':req.wall_seconds}
                    if final:cost_doc['development']=json.loads(r['cost']) if r['cost'] else None
                    cost=json_text(cost_doc)
                    if final:db.execute('UPDATE df_sequence_jobs SET status=?,final_id=?,cost=?,updated_at=? WHERE job_id=?',(terminal,identity,cost,utcnow(),jid))
                    else:db.execute('UPDATE df_sequence_jobs SET status=?,development_id=?,selection=?,selection_sha256=?,cost=?,error=?,updated_at=? WHERE job_id=?',(terminal,identity,json_text(selection) if selection else None,content_sha(selection) if selection else None,cost,'Incomplete candidate comparison; final holdout sealed' if terminal=='failed' else None,utcnow(),jid))
        except Exception as exc:
            with self.catalog._lock,self.catalog._db() as db:
                db.execute("UPDATE df_sequence_jobs SET status=CASE WHEN status='cancel_requested' THEN 'cancelled' ELSE 'failed' END,error=?,updated_at=? WHERE job_id=? AND epoch=? AND status IN ('running','final_running','cancel_requested')",(f'{type(exc).__name__}: {str(exc)[:400]}',utcnow(),jid,epoch))
        return True
