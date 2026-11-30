"""Bounded internal pilot deployment lifecycle for verified frozen sequence Ridge.

Internal later-period validation is not an external blind test. Production
approval remains unavailable. Only numeric states created by ModelAssets enter
the lifecycle. Slot changes and batch commits use a revision fence in SQLite.
Actual observations are recorded separately, never written into historical forecasts.
"""
from __future__ import annotations
from typing import Literal
import json
import time
from pydantic import Field
from .contracts import Strict, FoundationError, content_sha
from .model_assets import ModelAssets, PredictFrozen, _source, _semantic_identity, _verified
from .service import json_text, utcnow
from .sequence_forecast import _read, _clock, _field, _number
from .temporal import parse_time

SHA=r'^[a-f0-9]{64}$'
SLOT=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$'
SCOPE='internal_pilot_only'
MAX_REVISIONS=100
MAX_BATCHES=500

class ValidateFrozen(Strict):
    prediction: PredictFrozen
    max_mae: float=Field(gt=0,le=1e100)
    max_wape: float|None=Field(default=None,gt=0,le=1000)
    confirm_internal_evaluation: bool=False

class ApproveFrozen(Strict):
    validation_sha256: str=Field(pattern=SHA)
    confirm_internal_pilot: bool=False
    note: str=Field(min_length=5,max_length=500)

class ChangeDeployment(Strict):
    expected_revision: int=Field(ge=0,le=MAX_REVISIONS)
    model_id: str|None=Field(default=None,pattern=SHA)
    confirm_internal_pilot: bool=False
    note: str=Field(min_length=5,max_length=500)

class DeploymentBatch(Strict):
    expected_revision: int=Field(ge=1,le=MAX_REVISIONS)
    requests: list[PredictFrozen]=Field(min_length=1,max_length=5)

class MonitorInput(Strict):
    result_id: str=Field(pattern=SHA)
    version_id: str=Field(min_length=1,max_length=150)
    semantic_sha256: str=Field(pattern=SHA)
    as_of: str=Field(min_length=10,max_length=80)


def _signed(doc,key):
    doc[key]=content_sha(doc);return doc


def _slot(slot):
    import re
    if not re.fullmatch(SLOT,slot):raise FoundationError('Invalid deployment name; use 1–64 ASCII letters, digits, underscore or hyphen')


class Deployments:
    def __init__(self,service,registry=None):
        self.service=service;self.registry=registry or ModelAssets(service);self.catalog=self.registry.catalog;self.auth=self.registry.auth
        with self.catalog._lock,self.catalog._db() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS df_pilot_validations(
              project_id TEXT NOT NULL,model_id TEXT NOT NULL,document TEXT NOT NULL,PRIMARY KEY(project_id,model_id));
            CREATE TABLE IF NOT EXISTS df_pilot_approvals(
              project_id TEXT NOT NULL,model_id TEXT NOT NULL,document TEXT NOT NULL,PRIMARY KEY(project_id,model_id));
            CREATE TABLE IF NOT EXISTS df_pilot_revisions(
              project_id TEXT NOT NULL,slot TEXT NOT NULL,revision INTEGER NOT NULL,document TEXT NOT NULL,PRIMARY KEY(project_id,slot,revision));
            CREATE TABLE IF NOT EXISTS df_pilot_batches(
              project_id TEXT NOT NULL,receipt_id TEXT NOT NULL,document TEXT NOT NULL,PRIMARY KEY(project_id,receipt_id));
            CREATE TABLE IF NOT EXISTS df_pilot_monitor(
              project_id TEXT NOT NULL,receipt_id TEXT NOT NULL,document TEXT NOT NULL,PRIMARY KEY(project_id,receipt_id));''')

    def _record(self,pid,table,mid,key):
        with self.catalog._db() as db:r=db.execute(f'SELECT document FROM {table} WHERE project_id=? AND model_id=?',(pid,mid)).fetchone()
        if not r:return None
        d=json.loads(r['document']);_verified(d,key)
        if d['model_id']!=mid:raise FoundationError('Lifecycle model identity mismatch')
        return d

    def _validation(self,pid,mid):
        v=self._record(pid,'df_pilot_validations',mid,'validation_sha256')
        if v:
            r=self.registry.result(pid,v['result_id'])['document']
            if r.get('model_id')!=mid or r.get('evaluation_scope')!='frozen_internal_validation' or r.get('fits') or r['metrics']!=v['metrics']:
                raise FoundationError('Validation result mismatch')
        return v

    def status(self,pid,mid):
        self.auth._actor(pid,write=False);self.registry.model(pid,mid)
        v=self._validation(pid,mid);a=self._record(pid,'df_pilot_approvals',mid,'approval_sha256')
        if a and (not v or not v['passed'] or a['validation_sha256']!=v['validation_sha256']):raise FoundationError('Approval receipt mismatch')
        return {'model_id':mid,'state':'approved_for_internal_pilot' if a else 'validated' if v and v['passed'] else 'validation_failed' if v else 'candidate','validation':v,'approval':a,'scope':SCOPE,'production_eligible':False}

    def validate(self,pid,mid,request):
        actor=self.auth._actor(pid)
        if not request.confirm_internal_evaluation:raise FoundationError('Explicit internal evaluation confirmation required')
        if self._validation(pid,mid):raise FoundationError('This model already has an immutable internal validation')
        r=self.registry._predict_document(pid,mid,request.prediction,validation=True)
        metrics=r['metrics'];passed=bool(metrics) and all(m['mae']<=request.max_mae and (request.max_wape is None or m['wape'] is not None and m['wape']<=request.max_wape) for m in metrics)
        v=_signed({'scope':SCOPE,'model_id':mid,'result_id':r['result_sha256'],'criteria':{'max_mae_per_horizon':request.max_mae,'max_wape_per_horizon':request.max_wape},'metrics':metrics,'passed':passed,'actor':actor,'created_at':utcnow(),'notice':'Frozen later-period internal evaluation only; source labels may have been inspected elsewhere. No external blind-test claim.'},'validation_sha256')
        self.registry.validate_result(pid,'sequence',r);self.auth._actor(pid)
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM df_pilot_validations WHERE project_id=? AND model_id=?',(pid,mid)).fetchone():raise FoundationError('Internal validation already committed')
            self.registry._insert(db,pid,'df_model_results','result_id',r['result_sha256'],r,'sequence')
            db.execute('INSERT INTO df_pilot_validations VALUES(?,?,?)',(pid,mid,json_text(v)))
        return self.status(pid,mid)

    def approve(self,pid,mid,request):
        actor=self.auth._actor(pid);state=self.status(pid,mid);v=state['validation']
        if not request.confirm_internal_pilot or not v or not v['passed'] or v['validation_sha256']!=request.validation_sha256:
            raise FoundationError('Passing frozen validation and explicit internal pilot approval required')
        if not request.note.strip():raise FoundationError('Approval note required')
        if state['approval']:return state
        a=_signed({'scope':SCOPE,'model_id':mid,'validation_sha256':v['validation_sha256'],'actor':actor,'note':request.note,'created_at':utcnow()},'approval_sha256')
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM df_pilot_approvals WHERE project_id=? AND model_id=?',(pid,mid)).fetchone():raise FoundationError('Approval already committed')
            db.execute('INSERT INTO df_pilot_approvals VALUES(?,?,?)',(pid,mid,json_text(a)))
        return self.status(pid,mid)

    def _history(self,pid,slot,db):
        rows=db.execute('SELECT revision,document FROM df_pilot_revisions WHERE project_id=? AND slot=? ORDER BY revision',(pid,slot)).fetchall();out=[]
        for row in rows:
            d=json.loads(row['document']);_verified(d,'revision_sha256')
            if (d['slot']!=slot or d['revision']!=row['revision'] or d['revision']!=len(out)+1 or d['previous_sha256']!=(out[-1]['revision_sha256'] if out else None)):
                raise FoundationError('Deployment revision chain mismatch')
            out.append(d)
        return out

    def get(self,pid,slot):
        self.auth._actor(pid,write=False);_slot(slot)
        with self.catalog._db() as db:history=self._history(pid,slot,db)
        current=history[-1] if history else None
        active=current['model_id'] if current else None
        model=self.status(pid,active) if active else None
        if active and (not model['approval'] or current['approval_sha256']!=model['approval']['approval_sha256']):raise FoundationError('Active deployment approval mismatch')
        return {'slot':slot,'revision':len(history),'active':current if active else None,'history':history,'model':model,'scope':SCOPE,'production_eligible':False}

    def list(self,pid):
        self.auth._actor(pid,write=False)
        with self.catalog._db() as db:slots=[r[0] for r in db.execute('SELECT DISTINCT slot FROM df_pilot_revisions WHERE project_id=? ORDER BY slot',(pid,))]
        # Only read index/history here; invalid artifacts must not prevent retirement.
        with self.catalog._db() as db:return {'items':[{'slot':s,'current':self._history(pid,s,db)[-1]} for s in slots],'scope':SCOPE}

    @staticmethod
    def _compatibility(doc):
        return content_sha({'config':doc['configuration'],'source':doc['source']['asset_id'],'sem':doc['source']['semantic_identity'],'future':doc['future']['semantic_identity'] if doc['future'] else None})

    def change(self,pid,slot,request):
        actor=self.auth._actor(pid);_slot(slot)
        if not request.confirm_internal_pilot or not request.note.strip():raise FoundationError('Explicit internal pilot version change confirmation required')
        mid=request.model_id;approval=None;compat=None
        if mid:
            st=self.status(pid,mid);approval=st['approval']
            if not approval:raise FoundationError('Model not approved for internal pilot')
            compat=self._compatibility(self.registry.model(pid,mid))
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE');history=self._history(pid,slot,db);prior=history[-1] if history else None
            if request.expected_revision!=len(history):raise FoundationError('Deployment revision changed; refresh before modifying')
            if len(history)>=MAX_REVISIONS:raise FoundationError('Deployment revision budget exhausted')
            if prior and prior['model_id']==mid or not prior and not mid:raise FoundationError('No deployment state change')
            if prior and mid and prior['compatibility_sha256']!=compat:raise FoundationError('Model input contract incompatible with deployment slot')
            if not prior and db.execute('SELECT COUNT(DISTINCT slot) FROM df_pilot_revisions WHERE project_id=?',(pid,)).fetchone()[0]>=50:raise FoundationError('Deployment slot limit reached')
            d=_signed({'slot':slot,'revision':len(history)+1,'previous_sha256':prior['revision_sha256'] if prior else None,'model_id':mid,'approval_sha256':approval['approval_sha256'] if approval else None,'compatibility_sha256':compat if mid else prior['compatibility_sha256'],'actor':actor,'note':request.note,'created_at':utcnow(),'scope':SCOPE},'revision_sha256')
            db.execute('INSERT INTO df_pilot_revisions VALUES(?,?,?,?)',(pid,slot,d['revision'],json_text(d)))
        return self.get(pid,slot)

    def predict(self,pid,slot,request):
        actor=self.auth._actor(pid);st=self.get(pid,slot);active=st['active']
        if not active or st['revision']!=request.expected_revision:raise FoundationError('Deployment inactive or revision changed')
        if len({content_sha(q.model_dump(mode='json')) for q in request.requests})!=len(request.requests):raise FoundationError('Duplicate requests in batch')
        mid=active['model_id'];start=time.monotonic();docs=[]
        # All requests are bounded and use the same active version. No commit until every request has passed.
        for item in request.requests:
            if time.monotonic()-start>60:raise FoundationError('Batch exceeded cooperative wall budget')
            r=self.registry._predict_document(pid,mid,item)
            r.pop('result_sha256');r.update(deployment={'slot':slot,'revision':active['revision'],'revision_sha256':active['revision_sha256'],'scope':SCOPE},evaluation_scope='pilot_frozen_inference')
            _signed(r,'result_sha256');docs.append(r)
        members=[(f['entity'],f['decision_at'],f['target_at'],f['horizon']) for r in docs for f in r['forecasts']]
        if len(set(members))!=len(members):raise FoundationError('Duplicate forecast positions in batch')
        for r in docs:self.registry.validate_result(pid,'sequence',r)
        if time.monotonic()-start>60:raise FoundationError('Batch exceeded cooperative wall budget')
        self.auth._actor(pid)
        receipt=_signed({'scope':SCOPE,'slot':slot,'revision':active['revision'],'revision_sha256':active['revision_sha256'],'model_id':mid,'result_ids':[r['result_sha256'] for r in docs],'predictions':len(members),'actor':actor,'created_at':utcnow(),'wall_seconds':round(time.monotonic()-start,6)},'batch_sha256')
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE');history=self._history(pid,slot,db)
            if not history or history[-1]['revision_sha256']!=active['revision_sha256']:raise FoundationError('Deployment revision changed during batch; no result committed')
            if db.execute('SELECT COUNT(*) FROM df_pilot_batches WHERE project_id=?',(pid,)).fetchone()[0]>=MAX_BATCHES:raise FoundationError('Batch receipt budget exhausted')
            for r in docs:self.registry._insert(db,pid,'df_model_results','result_id',r['result_sha256'],r,'sequence')
            db.execute('INSERT INTO df_pilot_batches VALUES(?,?,?)',(pid,receipt['batch_sha256'],json_text(receipt)))
        return receipt

    def _prediction(self,pid,slot,rid):
        r=self.registry.result(pid,rid)['document'];d=r.get('deployment') or {}
        if d.get('slot')!=slot or r.get('evaluation_scope')!='pilot_frozen_inference':raise FoundationError('Not a prediction of this deployment')
        with self.catalog._db() as db:history=self._history(pid,slot,db)
        if not any(v['revision_sha256']==d.get('revision_sha256') and v['revision']==d.get('revision') and v['model_id']==r['model_id'] for v in history):raise FoundationError('Prediction revision mismatch')
        return r

    def monitor(self,pid,slot,request):
        actor=self.auth._actor(pid);_slot(slot);r=self._prediction(pid,slot,request.result_id)
        sem,source=_source(self.service,pid,r['asset_id'],request.version_id,request.semantic_sha256)
        old=self.registry._check_source(pid,r)
        if _semantic_identity(sem)!=_semantic_identity(old):raise FoundationError('Monitoring actual semantics differ from forecast')
        as_of=parse_time(request.as_of,sem.time_zone,name='evaluation cutoff');field=_field(sem,r['request']['target'])
        members={(f['entity'],parse_time(f['target_at'],sem.time_zone,name='target')) for f in r['forecasts']}
        if any(as_of<parse_time(f['decision_at'],sem.time_zone,name='decision') for f in r['forecasts']):raise FoundationError('Monitoring cutoff precedes forecast decision')
        sha,raw=_read(self.service,pid,r['asset_id'],request.version_id,request.semantic_sha256,sem,[field]);obs={}
        if sha!=source['source_sha256']:raise FoundationError('Monitoring source changed')
        for i,row in enumerate(raw,1):
            e=row[sem.entity_key] if sem.entity_key else '';t=parse_time(row[sem.event_time],sem.time_zone,name='event')
            if (e,t) not in members:continue
            if (e,t) in obs:raise FoundationError('Duplicate observation at monitoring target')
            _,available=_clock(row,sem,field,i,True);obs[e,t]=(row[field.source_column],available,i)
        items=[]
        for f in r['forecasts']:
            o=obs.get((f['entity'],parse_time(f['target_at'],sem.time_zone,name='target')));matched=o is not None and o[1]<=as_of
            items.append({'entity':f['entity'],'decision_at':f['decision_at'],'target_at':f['target_at'],'horizon':f['horizon'],'prediction':f['prediction'],'actual':_number(o[0]) if matched else None,'actual_available_at':o[1].isoformat() if matched else None,'actual_source_row':o[2] if matched else None,'status':'matched' if matched else 'not_mature_or_missing'})
        metrics=[]
        for h in sorted({v['horizon'] for v in items}):
            group=[v for v in items if v['horizon']==h];m=[v for v in group if v['actual'] is not None];errors=[v['prediction']-v['actual'] for v in m];den=sum(abs(v['actual']) for v in m)
            metrics.append({'horizon':h,'forecast_count':len(group),'matched':len(m),'coverage':len(m)/len(group),'mae':sum(map(abs,errors))/len(m) if m else None,'bias':sum(errors)/len(m) if m else None,'wape':sum(map(abs,errors))/den if den else None})
        d=_signed({'scope':SCOPE,'slot':slot,'result_id':request.result_id,'model_id':r['model_id'],'revision':r['deployment']['revision'],'as_of':as_of.isoformat(),'actual_source':source,'items':items,'metrics':metrics,'actor':actor,'notice':'Matched mature observations only; missing coverage is explicit. Historical prediction result remains unchanged.'},'monitor_sha256')
        self.registry._check_source(pid,source);self.auth._actor(pid)
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE');exists=db.execute('SELECT document FROM df_pilot_monitor WHERE project_id=? AND receipt_id=?',(pid,d['monitor_sha256'])).fetchone()
            if not exists:
                if db.execute('SELECT COUNT(*) FROM df_pilot_monitor WHERE project_id=?',(pid,)).fetchone()[0]>=MAX_BATCHES:raise FoundationError('Monitoring receipt budget exhausted')
                db.execute('INSERT INTO df_pilot_monitor VALUES(?,?,?)',(pid,d['monitor_sha256'],json_text(d)))
        return d

    def monitor_read(self,pid,slot,receipt_id):
        self.auth._actor(pid,write=False);_slot(slot)
        with self.catalog._db() as db:row=db.execute('SELECT document FROM df_pilot_monitor WHERE project_id=? AND receipt_id=?',(pid,receipt_id)).fetchone()
        if not row:raise KeyError('Monitoring receipt not found')
        d=json.loads(row['document']);_verified(d,'monitor_sha256')
        if d['monitor_sha256']!=receipt_id or d['slot']!=slot:raise FoundationError('Monitoring receipt identity mismatch')
        self._prediction(pid,slot,d['result_id']);self.registry._check_source(pid,d['actual_source']);return d

    def receipts(self,pid,slot,offset=0,limit=50):
        self.auth._actor(pid,write=False);_slot(slot)
        if not 0<=offset<=1000 or not 1<=limit<=100:raise FoundationError('Invalid receipt pagination')
        # Bounded 500+500 records; return metadata only, reverify on item reads.
        items=[]
        with self.catalog._db() as db:
            for table,key in [('df_pilot_batches','batch_sha256'),('df_pilot_monitor','monitor_sha256')]:
                for row in db.execute(f'SELECT receipt_id,document FROM {table} WHERE project_id=?',(pid,)):
                    d=json.loads(row['document']);_verified(d,key)
                    if d[key]!=row['receipt_id']:raise FoundationError('Deployment receipt identity mismatch')
                    if d['slot']!=slot:continue
                    items.append({'kind':'batch' if key=='batch_sha256' else 'monitor','receipt_id':d[key],'revision':d['revision'],'model_id':d['model_id'],'time':d.get('created_at',d.get('as_of')),'result_ids':d.get('result_ids',[d.get('result_id')])})
        items.sort(key=lambda v:(v['time'],v['receipt_id']),reverse=True)
        return {'items':items[offset:offset+limit],'total':len(items),'offset':offset,'scope':SCOPE}

    def batch_read(self,pid,slot,receipt_id):
        self.auth._actor(pid,write=False);_slot(slot)
        with self.catalog._db() as db:row=db.execute('SELECT document FROM df_pilot_batches WHERE project_id=? AND receipt_id=?',(pid,receipt_id)).fetchone()
        if not row:raise KeyError('Batch receipt not found')
        d=json.loads(row['document']);_verified(d,'batch_sha256')
        if d['batch_sha256']!=receipt_id or d['slot']!=slot:raise FoundationError('Batch receipt identity mismatch')
        results=[self._prediction(pid,slot,rid) for rid in d['result_ids']]
        if not results or sum(len(r['forecasts']) for r in results)!=d['predictions'] or any(r['model_id']!=d['model_id'] or r['deployment']['revision_sha256']!=d['revision_sha256'] for r in results):raise FoundationError('Batch member evidence mismatch')
        return d
