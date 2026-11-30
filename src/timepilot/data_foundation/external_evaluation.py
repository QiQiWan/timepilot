"""Separated label custody for one-shot frozen tabular and sequence evaluation.

Enterprise-only. Labels are never registered as normal data assets or returned
by an API. A separate private SQLite store avoids including them in project
catalog backups. The threat model is application users, not host administrators
or people who already possess the labels outside TimePilot.
"""
from __future__ import annotations
import json
import math
import os
import secrets
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from pydantic import Field
from timepilot.enterprise_security import CURRENT_PRINCIPAL, SecurityError
from .contracts import Strict, FoundationError, content_sha
from .service import json_text, utcnow
from .raw_frozen import RawPredictions
from .model_assets import _verified
from .temporal import parse_time
from .standardization_jobs import StandardizationJobs

class ExternalPlanInput(Strict):
    result_id: str=Field(pattern=r'^[a-f0-9]{64}$')
    result_kind: Literal['tabular_frozen','sequence']='tabular_frozen'
    reference: str=Field(min_length=4,max_length=200)
    evaluation_as_of: str|None=Field(default=None,max_length=80)
    primary_metric: Literal['mae','average_precision']
    threshold: float=Field(ge=0,le=1e100)
    confirm: bool=False

class ExternalLabel(Strict):
    position_sha256: str=Field(pattern=r'^[a-f0-9]{64}$')
    actual: str=Field(min_length=1,max_length=200)
    available_at: str|None=Field(default=None,max_length=80)

class ExternalDeposit(Strict):
    plan_sha256: str=Field(pattern=r'^[a-f0-9]{64}$')
    source_reference: str=Field(min_length=4,max_length=300)
    labels: list[ExternalLabel]=Field(min_length=15,max_length=5000)
    attest_independent_source: bool=False

class ExternalOpen(Strict):
    plan_sha256: str=Field(pattern=r'^[a-f0-9]{64}$')
    confirm_once: bool=False

class ExternalApproval(Strict):
    result_sha256: str=Field(pattern=r'^[a-f0-9]{64}$')
    note: str=Field(min_length=4,max_length=800)
    confirm: bool=False


def _signed(d,key):
    d[key]=content_sha(d);return d


class ExternalEvaluation:
    def __init__(self,service):
        self.service=service;self.catalog=service.catalog;self.security=getattr(self.catalog,'security',None)
        if self.security is None:raise FoundationError('External label custody requires enterprise identities; local mode is not independently isolated')
        self.auth=StandardizationJobs(service)
        self.path=Path(self.security.root)/'external_evaluation.sqlite3'
        # Security root is already private. Do not publish this file or a raw export.
        fd=os.open(self.path,os.O_CREAT|os.O_RDWR,0o600);os.close(fd)
        try:os.chmod(self.path,0o600)
        except OSError:pass
        with self._db() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS external_cases(
                project_id TEXT NOT NULL,case_id TEXT NOT NULL,owner_id TEXT NOT NULL,view_id TEXT NOT NULL,
                state TEXT NOT NULL,plan TEXT NOT NULL,custodian_id TEXT,deposit TEXT,secret_labels TEXT,
                result TEXT,approval TEXT,opened_at TEXT,updated_at TEXT NOT NULL,
                PRIMARY KEY(project_id,case_id),UNIQUE(project_id,view_id));
                CREATE TABLE IF NOT EXISTS external_members(
                project_id TEXT NOT NULL,position_sha256 TEXT NOT NULL,case_id TEXT NOT NULL,
                PRIMARY KEY(project_id,position_sha256));''')

    @contextmanager
    def _db(self):
        db=sqlite3.connect(self.path,timeout=15);db.row_factory=sqlite3.Row;db.execute('PRAGMA busy_timeout=15000')
        try:
            with db:yield db
        finally:db.close()

    def _actor(self,pid,*,admin=False,write=True):
        actor=self.auth._actor(pid,write=write);p=CURRENT_PRINCIPAL.get()
        with self.security._db() as db:
            u=db.execute('SELECT tenant_id,tenant_role,active FROM users WHERE user_id=?',(actor,)).fetchone()
        if not p or not u or not u['active'] or u['tenant_id']!=p.tenant_id or u['tenant_role']!=p.tenant_role:raise SecurityError('Active enterprise identity required')
        if admin:self.security.allowed_project(p,pid,required='project_admin')
        return actor

    def _row(self,pid,cid,db,*,secret=False):
        fields='*' if secret else 'project_id,case_id,owner_id,view_id,state,plan,custodian_id,deposit,result,approval,opened_at,updated_at'
        row=db.execute(f'SELECT {fields} FROM external_cases WHERE project_id=? AND case_id=?',(pid,cid)).fetchone()
        if not row:raise KeyError('External case not found')
        d=dict(row);plan=json.loads(d['plan']);_verified(plan,'plan_sha256')
        if plan['project_id']!=pid or plan['plan_sha256']!=cid or plan['owner_id']!=d['owner_id'] or plan['view_id']!=d['view_id']:raise FoundationError('External plan identity mismatch')
        d['plan']=plan
        for key,signature in (('deposit','deposit_sha256'),('result','result_sha256'),('approval','approval_sha256')):
            if d[key]:
                d[key]=json.loads(d[key]);_verified(d[key],signature)
                if d[key]['plan_sha256']!=cid:raise FoundationError('External receipt plan mismatch')
        if d['deposit'] and d['deposit']['custodian_id']!=d['custodian_id']:raise FoundationError('Custody identity mismatch')
        if d['result'] and (not d['deposit'] or d['result']['deposit_sha256']!=d['deposit']['deposit_sha256']):raise FoundationError('External result deposit mismatch')
        if d['approval'] and (not d['result'] or d['approval']['result_sha256']!=d['result']['result_sha256']):raise FoundationError('External approval result mismatch')
        if d['state'] not in ('reserved','sealed','opened','failed','completed','reviewed') or (d['state']!='reserved' and not d['deposit']) or (d['state'] in ('completed','reviewed') and not d['result']) or (d['state']=='reviewed' and not d['approval']):raise FoundationError('External case state receipt mismatch')
        if content_sha(plan['members'])!=plan['membership_sha256']:raise FoundationError('External member commitment mismatch')
        return d

    def _public(self,d):
        return {k:v for k,v in d.items() if k!='secret_labels'}|{'production_eligible':False,'scope':'external_custody_frozen_sequence' if d['plan'].get('result_kind')=='sequence' else 'external_custody_frozen_tabular','notice':'Application-level label custody. External source independence and historical non-access are attested, not proven. Production activation remains disabled.'}

    def _visible(self,pid,d):
        actor=self._actor(pid,write=False)
        if actor!=d['owner_id']:
            self._actor(pid,admin=True,write=False)
        return actor

    def get(self,pid,cid):
        self._actor(pid,write=False)
        with self._db() as db:d=self._row(pid,cid,db)
        self._visible(pid,d);return self._public(d)

    def list(self,pid):
        actor=self._actor(pid,write=False);p=CURRENT_PRINCIPAL.get()
        role=self.security.allowed_project(p,pid)
        with self._db() as db:
            if role in ('project_admin','tenant_admin'):
                refs=db.execute('SELECT case_id FROM external_cases WHERE project_id=? ORDER BY updated_at DESC LIMIT 200',(pid,)).fetchall()
            else:refs=db.execute('SELECT case_id FROM external_cases WHERE project_id=? AND owner_id=? ORDER BY updated_at DESC LIMIT 200',(pid,actor)).fetchall()
            items=[]
            for r in refs:
                d=self._row(pid,r[0],db);plan=d['plan']
                items.append({k:d[k] for k in ('case_id','state','owner_id','custodian_id','view_id','updated_at')}|{k:plan[k] for k in ('result_id','reference','primary_metric','threshold')}|{'member_count':len(plan['members']),'result_kind':plan.get('result_kind','tabular_frozen')})
            return {'items':items}

    def _predictions(self,pid,result_id,kind):
        if kind=='tabular_frozen':return RawPredictions(self.service).get(pid,result_id)
        from .model_assets import ModelAssets
        from .raw_frozen import _contract_identity
        registry=ModelAssets(self.service);stored=registry.result(pid,result_id)
        if stored['kind']!='sequence':raise FoundationError('Expected saved sequence result')
        r=stored['document'];mid=r.get('model_id')
        if (not mid or r.get('mode')!='future_inference' or r.get('model_execution')!='frozen_weights_no_refit' or r.get('fits') or r.get('metrics') or r.get('evaluation_scope') or any('actual' in row for row in r['forecasts'])):
            raise FoundationError('External sequence evaluation requires saved unlabelled frozen-weight inference')
        model=registry.model(pid,mid)
        sem,_,_=self.service.semantic(pid,r['asset_id'],r['version_id'],r['semantic_sha256'])
        domain=_contract_identity(sem);items=[];positions=set()
        fitted=parse_time(model['state']['fit']['origin_at'],sem.time_zone,name='fit origin')
        for row in r['forecasts']:
            decision=parse_time(row['decision_at'],'UTC',name='decision');target=parse_time(row['target_at'],'UTC',name='target')
            if target<=decision or parse_time(row['origin_at'],'UTC',name='origin')<fitted:raise FoundationError('Invalid frozen sequence target or origin')
            pos=content_sha({'reviewed_domain':domain,'target':r['request']['target'],'entity':row['entity'],'position':target.isoformat()})
            if pos in positions:raise FoundationError('Duplicate external business target')
            positions.add(pos)
            items.append(dict(position_sha256=pos,business_key=row['entity'],entity=row['entity'],decision_at=decision.isoformat(),target_at=target.isoformat(),sample_id=pos[:32],prediction=float(row['prediction']),horizon=row['horizon']))
        return dict(view_id=mid,state_sha256=content_sha(model['state']),task_kind='tabular_regression',anchor_kind='temporal',items=items)

    def create(self,pid,q):
        actor=self._actor(pid)
        if not q.confirm or not q.reference.strip():raise FoundationError('Confirm fixed external test plan')
        d=self._predictions(pid,q.result_id,q.result_kind)
        if not 15<=len(d['items'])<=5000:raise FoundationError('External evaluation requires 15–5000 fixed predictions')
        classification=d['task_kind']=='tabular_classification'
        if q.primary_metric!=('average_precision' if classification else 'mae') or not math.isfinite(q.threshold) or classification and not 0<q.threshold<=1:raise FoundationError('Invalid declared primary metric or threshold')
        members=[{k:x[k] for k in ('position_sha256','business_key','entity','decision_at','target_at','sample_id')}|({'horizon':x['horizon']} if 'horizon' in x else {}) for x in d['items']]
        if d['anchor_kind']=='temporal':
            if not q.evaluation_as_of:raise FoundationError('Temporal external evaluation needs a fixed evaluation cutoff')
            cutoff=parse_time(q.evaluation_as_of,None,name='external cutoff')
            if any(cutoff<parse_time(x['target_at'] or x['decision_at'],'UTC',name='external target') for x in members):raise FoundationError('External cutoff precedes a target')
        elif q.evaluation_as_of is not None:raise FoundationError('Static external evaluation cannot invent time')
        plan=_signed(dict(format='external-evaluation-plan-v1',**({'result_kind':q.result_kind} if q.result_kind!='tabular_frozen' else {}),project_id=pid,owner_id=actor,view_id=d['view_id'],result_id=q.result_id,state_sha256=d['state_sha256'],reference=q.reference,primary_metric=q.primary_metric,threshold=q.threshold,evaluation_as_of=q.evaluation_as_of,classification=classification,classification_threshold=.5 if classification else None,members=members,membership_sha256=content_sha(members),created_at=utcnow()),'plan_sha256')
        cid=plan['plan_sha256']
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT count(*) FROM external_cases WHERE project_id=?',(pid,)).fetchone()[0]>=200:raise FoundationError('External case limit reached')
            if db.execute('SELECT 1 FROM external_cases WHERE project_id=? AND view_id=?',(pid,d['view_id'])).fetchone():raise FoundationError('A fixed external test already exists for this model study')
            if any(db.execute('SELECT 1 FROM external_members WHERE project_id=? AND position_sha256=?',(pid,x['position_sha256'])).fetchone() for x in members):raise FoundationError('External test member already reserved by another case')
            db.execute('INSERT INTO external_cases(project_id,case_id,owner_id,view_id,state,plan,updated_at) VALUES(?,?,?,?,?,?,?)',(pid,cid,actor,d['view_id'],'reserved',json_text(plan),utcnow()))
            db.executemany('INSERT INTO external_members VALUES(?,?,?)',[(pid,x['position_sha256'],cid) for x in members])
        return self.get(pid,cid)

    def _validate_labels(self,d,labels):
        plan=d['plan'];members={r['position_sha256']:r for r in plan['members']}
        if len(labels)!=len(members) or {x['position_sha256'] for x in labels}!=set(members):raise FoundationError('External label membership must exactly match frozen positions')
        if plan['evaluation_as_of']:
            cutoff=parse_time(plan['evaluation_as_of'],'UTC',name='external cutoff')
            for item in labels:
                if not item['available_at']:raise FoundationError('Temporal labels require a declared availability time')
                t=parse_time(item['available_at'],None,name='external label availability');m=members[item['position_sha256']]
                if t<parse_time(m['target_at'] or m['decision_at'],'UTC',name='external target') or t>cutoff:raise FoundationError('External label availability falls outside frozen evaluation window')
        elif any(x['available_at'] is not None for x in labels):raise FoundationError('Static external labels cannot invent clocks')

    def deposit(self,pid,cid,q):
        actor=self._actor(pid,admin=True)
        if q.plan_sha256!=cid or not q.attest_independent_source or not q.source_reference.strip():raise FoundationError('Confirm independent external source and fixed plan')
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE');d=self._row(pid,cid,db)
            if actor==d['owner_id']:raise SecurityError('Model submitter cannot deposit external labels')
            if d['state']!='reserved':raise FoundationError('External case is no longer reserved')
            labels=sorted([x.model_dump(mode='json') for x in q.labels],key=lambda x:x['position_sha256']);self._validate_labels(d,labels)
            # Salt commitment avoids publishing a brute-forceable small-label digest.
            secret={'nonce':secrets.token_hex(32),'labels':labels}
            receipt=_signed(dict(plan_sha256=cid,custodian_id=actor,source_reference=q.source_reference,attested=True,label_count=len(labels),label_commitment=content_sha(secret),created_at=utcnow()),'deposit_sha256')
            db.execute('UPDATE external_cases SET state=?,custodian_id=?,deposit=?,secret_labels=?,updated_at=? WHERE project_id=? AND case_id=?',('sealed',actor,json_text(receipt),json_text(secret),utcnow(),pid,cid))
        return self.get(pid,cid)

    def open_once(self,pid,cid,q):
        actor=self._actor(pid,admin=True)
        if q.plan_sha256!=cid or not q.confirm_once:raise FoundationError('Confirm irreversible external evaluation')
        # Consume opportunity before reading any label values. Crash leaves
        # opened state, deliberately no automatic replay or release of members.
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE');d=self._row(pid,cid,db)
            if actor!=d['custodian_id'] or actor==d['owner_id']:raise SecurityError('Only the independent custodian may execute evaluation')
            if d['state']!='sealed':raise FoundationError('External evaluation already consumed or not sealed')
            db.execute('UPDATE external_cases SET state=?,opened_at=?,updated_at=? WHERE project_id=? AND case_id=?',('opened',utcnow(),utcnow(),pid,cid))
        try:
            plan=d['plan']
            # Internal worker checks the submitting owner's current access and
            # source/model integrity. Never impersonate that owner for public reads.
            with self.auth._owner(pid,d['owner_id']):pred=self._predictions(pid,plan['result_id'],plan.get('result_kind','tabular_frozen'))
            if pred['state_sha256']!=plan['state_sha256'] or [x['position_sha256'] for x in pred['items']]!=[x['position_sha256'] for x in plan['members']]:raise FoundationError('Frozen prediction members changed')
            self._actor(pid,admin=True)
            with self._db() as db:
                secret=json.loads(self._row(pid,cid,db,secret=True)['secret_labels'])
            if content_sha(secret)!=d['deposit']['label_commitment']:raise FoundationError('External sealed labels checksum mismatch')
            self._validate_labels(d,secret['labels']);lookup={x['position_sha256']:x for x in secret['labels']}
            import numpy as np
            y=[];p=[]
            for x in pred['items']:
                value=lookup[x['position_sha256']]['actual']
                if plan['classification']:
                    if value not in (pred['positive_label'],pred['negative_label']):raise FoundationError('External binary label mapping mismatch')
                    y.append(int(value==pred['positive_label']))
                else:
                    v=float(value)
                    if not math.isfinite(v) or abs(v)>1e100:raise FoundationError('External numeric label outside finite bounds')
                    y.append(v)
                p.append(x['prediction'])
            from timepilot.model_task_diagnostics import metrics,diagnostics
            a,b=np.asarray(y,dtype=float),np.asarray(p,dtype=float)
            scores=metrics(a,b,plan['classification']);metric=scores[plan['primary_metric']]
            # Gate on unrounded metric; report the exact score used.
            if plan['classification']:
                from sklearn.metrics import average_precision_score
                exact=float(average_precision_score(a,b)) if len(np.unique(a))==2 else None
            else:exact=float(np.mean(np.abs(a-b)))
            passed=bool(exact is not None and math.isfinite(exact) and (exact>=plan['threshold'] if plan['classification'] else exact<=plan['threshold']))
            if metric is None:passed=False
            self._actor(pid,admin=True)
            receipt=_signed(dict(plan_sha256=cid,deposit_sha256=d['deposit']['deposit_sha256'],prediction_result_id=plan['result_id'],state_sha256=plan['state_sha256'],executor_id=actor,rows=len(y),metrics=scores,diagnostics=diagnostics(a,b,plan['classification']),primary_score=exact,passed=passed,created_at=utcnow(),notice='Aggregate evidence only; sealed labels and per-row actuals are not exposed.'),'result_sha256')
            with self._db() as db:
                db.execute('BEGIN IMMEDIATE');current=self._row(pid,cid,db)
                if current['state']!='opened' or current['deposit']['deposit_sha256']!=d['deposit']['deposit_sha256']:raise FoundationError('External state changed during evaluation')
                db.execute('UPDATE external_cases SET state=?,result=?,updated_at=? WHERE project_id=? AND case_id=?',('completed',json_text(receipt),utcnow(),pid,cid))
        except Exception:
            with self._db() as db:
                db.execute("UPDATE external_cases SET state='failed',updated_at=? WHERE project_id=? AND case_id=? AND state='opened'",(utcnow(),pid,cid))
            # Do not leak private label values via exception messages.
            raise FoundationError('External evaluation failed; opportunity consumed, no label values exposed') from None
        return self.get(pid,cid)

    def approve(self,pid,cid,q):
        actor=self._actor(pid,admin=True)
        if not q.confirm or not q.note.strip():raise FoundationError('Confirm independent evidence review')
        with self._db() as db:d=self._row(pid,cid,db)
        if actor in (d['owner_id'],d['custodian_id']):raise SecurityError('Approval requires a third independent identity')
        if d['state']!='completed' or not d['result']['passed'] or q.result_sha256!=d['result']['result_sha256']:raise FoundationError('Passing external result required')
        with self.auth._owner(pid,d['owner_id']):pred=self._predictions(pid,d['plan']['result_id'],d['plan'].get('result_kind','tabular_frozen'))
        if pred['state_sha256']!=d['plan']['state_sha256']:raise FoundationError('External model state changed')
        self._actor(pid,admin=True)
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE');current=self._row(pid,cid,db)
            if current['state']!='completed' or current['result']['result_sha256']!=q.result_sha256:raise FoundationError('External result changed or already reviewed')
            # Evidence approval is not a production deployment permission.
            r=_signed(dict(plan_sha256=cid,result_sha256=q.result_sha256,approver_id=actor,note=q.note,scope='external_evidence_review_only',created_at=utcnow()),'approval_sha256')
            db.execute('UPDATE external_cases SET state=?,approval=?,updated_at=? WHERE project_id=? AND case_id=?',('reviewed',json_text(r),utcnow(),pid,cid))
        return self.get(pid,cid)
