"""Single-host periodic forecast dispatcher over immutable reviewed bundles.
No credential or future data is fetched. Registration time is server assigned.
A slot binds one request before queue submission, including on process replay.
"""
from __future__ import annotations
import logging
from datetime import timedelta
from pathlib import Path
from pydantic import Field, model_validator
from .contracts import Strict, FoundationError, content_sha
from .service import utcnow, json_text
from .partition_forecasts import PartitionForecasts, ForecastRequest, ForecastQueueFull, _clock, _model, _sources
from .raw_frozen import _compatible
from .source_capture import CaptureEvidence, bind_capture_evidence
from .standardization_jobs import StandardizationJobs
from timepilot.enterprise_security import SecurityError

LOG=logging.getLogger(__name__)

class CycleRequest(Strict):
    name: str=Field(min_length=1,max_length=100)
    model_job_id: str=Field(pattern=r'^[a-f0-9]{64}$')
    model_sha256: str=Field(pattern=r'^[a-f0-9]{64}$')
    first_run_at: str=Field(max_length=80)
    interval_seconds: int=Field(ge=60,le=366*86400)
    data_lag_seconds: int=Field(default=0,ge=0,le=10*366*86400)
    partition_rows: int=Field(default=5000,ge=100,le=20000)
    min_rows_per_slot: int=Field(default=1,ge=1,le=1_000_000)
    confirm: bool=False
    @model_validator(mode='after')
    def valid_clock(self):
        first=_clock(self.first_run_at)
        try:first+timedelta(seconds=self.interval_seconds);first-timedelta(seconds=self.interval_seconds+self.data_lag_seconds)
        except OverflowError:raise ValueError('Cycle time exceeds supported calendar') from None
        if not self.name.strip():raise ValueError('Name must not be blank')
        return self

class CycleBundle(Strict):
    bundle_id: str=Field(pattern=r'^[a-f0-9]{24}$')
    replacement_reviews: dict[str,str]=Field(default_factory=dict,max_length=12)
    capture_receipts: dict[str,CaptureEvidence]=Field(default_factory=dict,max_length=12)
    confirm: bool=False
    @model_validator(mode='after')
    def notes(self):
        if any(not 12<=len(v.strip())<=800 for v in self.replacement_reviews.values()):raise ValueError('Replacement notes must be 12–800 characters')
        return self

class CycleState(Strict):
    paused: bool
    expected_revision: int=Field(ge=1)
    confirm: bool=False

class ForecastCycles(StandardizationJobs):
    def __init__(self,service):
        self.service=service;self.catalog=service.catalog;self.lock=Path(service.root)/'forecast-cycle-worker.lock';self.queue=PartitionForecasts(service)
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS df_forecast_cycles(cycle_id TEXT PRIMARY KEY,project_id TEXT NOT NULL,owner_id TEXT NOT NULL,request TEXT NOT NULL,request_sha256 TEXT NOT NULL,next_run_at TEXT NOT NULL,paused INTEGER NOT NULL DEFAULT 0,revision INTEGER NOT NULL DEFAULT 1,created_at TEXT NOT NULL,updated_at TEXT NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS df_cycle_bundles(cycle_id TEXT NOT NULL,content_key TEXT NOT NULL,document TEXT NOT NULL,document_sha256 TEXT NOT NULL,registered_at TEXT NOT NULL,PRIMARY KEY(cycle_id,content_key))''')
            db.execute('''CREATE TABLE IF NOT EXISTS df_cycle_slots(cycle_id TEXT NOT NULL,due_at TEXT NOT NULL,status TEXT NOT NULL,request TEXT,request_sha256 TEXT,job_id TEXT,error TEXT,updated_at TEXT NOT NULL,PRIMARY KEY(cycle_id,due_at))''')
            db.execute('CREATE INDEX IF NOT EXISTS idx_cycle_due ON df_forecast_cycles(paused,next_run_at)')

    def _row(self,pid,cid,actor):
        with self.catalog._db() as db:r=db.execute('SELECT * FROM df_forecast_cycles WHERE project_id=? AND owner_id=? AND cycle_id=?',(pid,actor,cid)).fetchone()
        if r is None:raise KeyError('Forecast cycle not found')
        return dict(r)

    def _public(self,r):
        return {**{k:r[k] for k in ('cycle_id','next_run_at','revision','created_at','updated_at')},'paused':bool(r['paused']),'request':self._document(r,'request')}

    def list(self,pid):
        actor=self._actor(pid,write=False)
        with self.catalog._db() as db:rows=db.execute('SELECT * FROM df_forecast_cycles WHERE project_id=? AND owner_id=? ORDER BY created_at DESC LIMIT 100',(pid,actor)).fetchall()
        return {'items':[self._public(dict(r)) for r in rows]}

    def create(self,pid,q):
        actor=self._actor(pid)
        if not q.confirm:raise FoundationError('Confirm periodic prediction configuration')
        self.queue.version(pid,q.model_job_id);_model(self.service,pid,q.model_job_id,q.model_sha256)
        doc=q.model_dump(mode='json');doc['first_run_at']=_clock(q.first_run_at).isoformat();digest=content_sha(doc);cid=content_sha({'project':pid,'owner':actor,'request':digest});now=utcnow()
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE');old=db.execute('SELECT * FROM df_forecast_cycles WHERE cycle_id=?',(cid,)).fetchone()
            if old:return self._public(dict(old))
            if _clock(doc['first_run_at'])<_clock(now):raise FoundationError('First periodic execution must not be in the past')
            if db.execute('SELECT count(*) FROM df_forecast_cycles WHERE project_id=? AND owner_id=?',(pid,actor)).fetchone()[0]>=100:raise FoundationError('Cycle limit reached')
            db.execute('INSERT INTO df_forecast_cycles(cycle_id,project_id,owner_id,request,request_sha256,next_run_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',(cid,pid,actor,json_text(doc),digest,doc['first_run_at'],now,now))
        return self.get(pid,cid)

    def get(self,pid,cid):
        r=self._row(pid,cid,self._actor(pid,write=False));return self._public(r)

    def change(self,pid,cid,q):
        actor=self._actor(pid);self._row(pid,cid,actor)
        if not q.confirm:raise FoundationError('Confirm cycle state change')
        with self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE');r=db.execute('UPDATE df_forecast_cycles SET paused=?,revision=revision+1,updated_at=? WHERE cycle_id=? AND revision=?',(int(q.paused),utcnow(),cid,q.expected_revision))
            if r.rowcount!=1:raise FoundationError('Cycle revision conflict')
        return self.get(pid,cid)

    def register(self,pid,cid,q):
        actor=self._actor(pid);cycle=self._row(pid,cid,actor);cfg=CycleRequest.model_validate(self._document(cycle,'request'))
        if not q.confirm:raise FoundationError('Confirm reviewed input version registration')
        _,_,spec,_=_model(self.service,pid,cfg.model_job_id,cfg.model_sha256)
        old=self.service.bundle(pid,spec.bundle_id);new=self.service.bundle(pid,q.bundle_id)
        _,_,a=_sources(self.service,pid,old);_,_,b=_sources(self.service,pid,new)
        _compatible(old,new,a,b,spec.anchor_alias,q.replacement_reviews)
        shifted=bool(spec.calendar_horizon or spec.forecast_horizon_seconds is not None)
        if any(v['inference_target'] is not None and (k!=spec.anchor_alias or v['inference_target']!=spec.target_column) for k,v in b.items()) or (not shifted and b[spec.anchor_alias]['inference_target']!=spec.target_column):raise FoundationError('Bundle must satisfy frozen inference review scope')
        # Exclude the arbitrary bundle display name: identical source bytes and
        # contract bindings cannot refresh eligibility by creating another name.
        captured=bind_capture_evidence(q.capture_receipts,b,service=self.service,pid=pid)
        key=content_sha({'sources':{k:{'sha':v['source_sha256'],'contract':v['contract_identity'],'scope':v['inference_target']} for k,v in b.items()},'relations':new['relations']})
        with self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE');prior=db.execute('SELECT * FROM df_cycle_bundles WHERE cycle_id=? AND content_key=?',(cid,key)).fetchone()
            if prior:
                previous=self._document(dict(prior),'document')
                if captured and previous.get('capture_evidence')!=captured:raise FoundationError('Input version already registered with different capture evidence; registration cannot be rewritten')
                return previous
            if db.execute('SELECT count(*) FROM df_cycle_bundles WHERE cycle_id=?',(cid,)).fetchone()[0]>=1000:raise FoundationError('Registered input version limit reached')
            now=utcnow();doc={'bundle_id':q.bundle_id,'bundle_sha256':new['document_sha256'],'replacement_reviews':q.replacement_reviews,'registered_at':now,'content_key':key,'sources':{k:{'asset_id':v['asset_id'],'version_id':v['version_id'],'sha256':v['source_sha256'],'rows':v['rows']} for k,v in b.items()}}
            if captured:doc['capture_evidence']=captured
            digest=content_sha(doc)
            db.execute('INSERT INTO df_cycle_bundles VALUES(?,?,?,?,?)',(cid,key,json_text(doc),digest,now))
        return doc

    def history(self,pid,cid):
        self._row(pid,cid,self._actor(pid,write=False))
        with self.catalog._db() as db:
            versions=db.execute('SELECT * FROM df_cycle_bundles WHERE cycle_id=? ORDER BY registered_at DESC,content_key DESC LIMIT 100',(cid,)).fetchall()
            slots=db.execute('SELECT s.*,f.status AS forecast_status FROM df_cycle_slots s LEFT JOIN df_partition_forecasts f ON f.job_id=s.job_id WHERE s.cycle_id=? ORDER BY s.due_at DESC LIMIT 100',(cid,)).fetchall()
        items=[]
        for r in slots:
            r=dict(r);items.append({**{k:r[k] for k in ('due_at','status','job_id','error','updated_at','forecast_status')},'request':self._document(r,'request') if r['request'] else None})
        return {'versions':[self._document(dict(r),'document') for r in versions],'slots':items,'limit':100}

    def status(self,pid):
        actor=self._actor(pid,write=False);now=_clock(utcnow())
        with self.catalog._db() as db:
            db.execute('BEGIN')
            cycles=db.execute('SELECT * FROM df_forecast_cycles WHERE project_id=? AND owner_id=?',(pid,actor)).fetchall()
            jobs={r[0]:r[1] for r in db.execute('SELECT status,count(*) FROM df_partition_forecasts WHERE project_id=? AND owner_id=? GROUP BY status',(pid,actor))}
            slots={r[0]:r[1] for r in db.execute('SELECT s.status,count(*) FROM df_cycle_slots s JOIN df_forecast_cycles c ON c.cycle_id=s.cycle_id WHERE c.project_id=? AND c.owner_id=? GROUP BY s.status',(pid,actor))}
            items=[]
            for row in cycles:
                cfg=CycleRequest.model_validate(self._document(dict(row),'request'));next_at=_clock(row['next_run_at'])
                due=max(0,int((now-next_at).total_seconds()//cfg.interval_seconds)+1) if now>=next_at else 0
                bound=db.execute('SELECT status,error FROM df_cycle_slots WHERE cycle_id=? AND due_at=?',(row['cycle_id'],row['next_run_at'])).fetchone()
                items.append({'cycle_id':row['cycle_id'],'name':cfg.name,'paused':bool(row['paused']),'next_run_at':row['next_run_at'],'due_slots':due,'bound_status':bound['status'] if bound else None,'waiting_for_capacity':bool(bound and bound['status']=='dispatching' and bound['error']=='Waiting for forecast queue capacity')})
        return {'as_of':now.isoformat(),'cycles':items,'forecast_jobs':jobs,'cycle_slots':slots,'active_due_slots':sum(r['due_slots'] for r in items if not r['paused']),'scope':'current owner, project and single-host persisted queues; no live process or resource claim'}

    def _work_locked(self):
        now=utcnow()
        with self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            # Recover an already bound slot first, even if paused meanwhile:
            # pause affects future claims, not a previously committed request.
            row=db.execute("SELECT c.* FROM df_forecast_cycles c JOIN df_cycle_slots s ON s.cycle_id=c.cycle_id AND s.due_at=c.next_run_at WHERE s.status='dispatching' AND (coalesce(s.error,'')!='Waiting for forecast queue capacity' OR (SELECT count(*) FROM df_partition_forecasts f WHERE f.project_id=c.project_id AND f.status IN ('queued','running'))<20) ORDER BY c.next_run_at,c.cycle_id LIMIT 1").fetchone()
            if row is None:row=db.execute("SELECT c.* FROM df_forecast_cycles c WHERE paused=0 AND next_run_at<=? AND NOT EXISTS (SELECT 1 FROM df_cycle_slots s WHERE s.cycle_id=c.cycle_id AND s.due_at=c.next_run_at AND s.status='dispatching') ORDER BY next_run_at,cycle_id LIMIT 1",(now,)).fetchone()
            if row is None:return False
            row=dict(row);cid=row['cycle_id'];due=row['next_run_at'];pid=row['project_id'];cfg=CycleRequest.model_validate(self._document(row,'request'));after=(_clock(due)+timedelta(seconds=cfg.interval_seconds)).isoformat()
            slot=db.execute('SELECT * FROM df_cycle_slots WHERE cycle_id=? AND due_at=?',(cid,due)).fetchone()
            if slot is None:
                inp=db.execute('SELECT * FROM df_cycle_bundles WHERE cycle_id=? AND registered_at<=? ORDER BY registered_at DESC,content_key DESC LIMIT 1',(cid,due)).fetchone()
                if inp is None:
                    db.execute("INSERT INTO df_cycle_slots(cycle_id,due_at,status,error,updated_at) VALUES(?,?,'blocked',?,?)",(cid,due,'No reviewed input registered by scheduled cutoff',now));db.execute('UPDATE df_forecast_cycles SET next_run_at=?,updated_at=? WHERE cycle_id=?',(after,now,cid));return True
                source=self._document(dict(inp),'document')
                if source['registered_at']!=inp['registered_at'] or source['content_key']!=inp['content_key']:raise FoundationError('Cycle input receipt identity mismatch')
                end=_clock(due)-timedelta(seconds=cfg.data_lag_seconds);start=end-timedelta(seconds=cfg.interval_seconds)
                request=ForecastRequest(model_job_id=cfg.model_job_id,model_sha256=cfg.model_sha256,bundle_id=source['bundle_id'],decision_from=start.isoformat(),decision_before=end.isoformat(),as_of=due,run_at=due,replacement_reviews=source['replacement_reviews'],partition_rows=cfg.partition_rows,confirm=True).model_dump(mode='json')
                db.execute("INSERT INTO df_cycle_slots(cycle_id,due_at,status,request,request_sha256,updated_at) VALUES(?,?,'dispatching',?,?,?)",(cid,due,json_text(request),content_sha(request),now))
            else:request=self._document(dict(slot),'request')
        jid=None;status='blocked';error=None
        try:
            with self._owner(pid,row['owner_id']):
                self.catalog.writable(pid);q=ForecastRequest.model_validate(request)
                # If a process died after submit, return the already enqueued
                # job without re-running preflight on a subsequently lost file.
                expected=content_sha({'project':pid,'owner':row['owner_id'],'request':content_sha(request)})
                try:existing=self.queue.get(pid,expected)
                except KeyError:existing=None
                if existing is None:
                    # Queue saturation is temporary. Keep the original bound
                    # request and its historical cutoff, then let the forecast
                    # worker drain the queue before retrying this slot.
                    with self.catalog._db() as db:
                        active=db.execute("SELECT count(*) FROM df_partition_forecasts WHERE project_id=? AND status IN ('queued','running')",(pid,)).fetchone()[0]
                    if active>=20:raise ForecastQueueFull('Forecast queue full')
                    preflight=self.queue.preflight(pid,q)
                    if preflight['selected_rows']<cfg.min_rows_per_slot:raise FoundationError('Forecast window below configured minimum member count')
                    existing=self.queue.submit(pid,q)
                jid=existing['job_id'];status='dispatched'
        except ForecastQueueFull:
            with self.catalog._db() as db:
                db.execute("UPDATE df_cycle_slots SET error=?,updated_at=? WHERE cycle_id=? AND due_at=? AND status='dispatching'",('Waiting for forecast queue capacity',utcnow(),cid,due))
            return False
        except Exception as exc:
            LOG.exception('Periodic forecast slot blocked %s %s',cid,due)
            error=str(exc)[:1200] if isinstance(exc,(FoundationError,SecurityError,ValueError)) else 'Dispatch failed; inspect system logs'
        with self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE');db.execute('UPDATE df_cycle_slots SET status=?,job_id=?,error=?,updated_at=? WHERE cycle_id=? AND due_at=?',(status,jid,error,utcnow(),cid,due));db.execute('UPDATE df_forecast_cycles SET next_run_at=?,updated_at=? WHERE cycle_id=? AND next_run_at=?',(after,utcnow(),cid,due))
        return True
