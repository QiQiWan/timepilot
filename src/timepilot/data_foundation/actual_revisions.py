"""Explicit corrections to monitoring evidence. No changes to predictions or labels.

The current actual table remains compatible with existing trend/read APIs. Each
correction atomically archives its predecessor and stores a signed before/after
receipt. Historical monitoring chooses the evidence recorded and available by
its cutoff, including the original first-known clock for prospective comparisons.
"""
from __future__ import annotations
import json, math
from pydantic import Field
from .contracts import Strict, FoundationError, content_sha
from .service import json_text, utcnow
from .temporal import parse_time


def clock(v):return parse_time(v,None,name='actual revision clock')


class ActualRevision(Strict):
    manifest_sha256:str=Field(pattern=r'^[a-f0-9]{64}$')
    sample_id:str=Field(pattern=r'^[a-f0-9]{32}$')
    expected_record_sha256:str=Field(pattern=r'^[a-f0-9]{64}$')
    actual:float
    available_at:str=Field(max_length=80)
    evaluation_as_of:str=Field(max_length=80)
    source_reference:str=Field(min_length=3,max_length=500)
    reason:str=Field(min_length=12,max_length=800)
    confirm:bool=False


def initialize(db):
    db.execute('CREATE INDEX IF NOT EXISTS df_forecast_actuals_registered ON df_forecast_actuals(job_id,created_at)')
    db.execute('''CREATE TABLE IF NOT EXISTS df_actual_revisions(
        job_id TEXT NOT NULL,sample_id TEXT NOT NULL,revision INTEGER NOT NULL,
        request_sha256 TEXT NOT NULL,document TEXT NOT NULL,digest TEXT NOT NULL,
        PRIMARY KEY(job_id,sample_id,revision),UNIQUE(job_id,sample_id,request_sha256))''')


def _decode(row):
    d=json.loads(row['document'])
    if (content_sha(d)!=row['digest'] or content_sha(d['request'])!=row['request_sha256'] or
        any(d[k]!=row[k] for k in ('job_id','sample_id','revision'))):
        raise FoundationError('Actual revision receipt checksum mismatch')
    return d


def _history(cat,jid,sid,current):
    docs=[_decode(r) for r in cat.execute('SELECT * FROM df_actual_revisions WHERE job_id=? AND sample_id=? ORDER BY revision',(jid,sid))]
    for n,d in enumerate(docs):
        if d['revision']!=n+1 or (n and d['before']!=docs[n-1]['after']):
            raise FoundationError('Actual revision chain mismatch')
    if docs and docs[-1]['after']!=current:raise FoundationError('Current actual differs from revision receipt')
    return docs


def history(queue,pid,jid,sid):
    queue._asset(pid,jid)
    with queue.catalog._db() as cat:
        cat.execute('BEGIN');row=cat.execute('SELECT * FROM df_forecast_actuals WHERE job_id=? AND sample_id=?',(jid,sid)).fetchone()
        if row is None:raise KeyError('Actual not found')
        record=dict(row);docs=_history(cat,jid,sid,record)
    return {'current':record,'current_sha256':content_sha(record),'revision':len(docs),'history':docs}


def revise(queue,pid,jid,q):
    actor=queue._actor(pid);_,asset=queue._asset(pid,jid)
    if not q.confirm or len(q.reason.strip())<12:raise FoundationError('Confirm correction and provide a reason')
    if q.manifest_sha256!=asset['manifest_sha256']:raise FoundationError('Forecast version changed')
    request=q.model_dump(mode='json');request_sha=content_sha(request)
    cutoff,available,now=clock(q.evaluation_as_of),clock(q.available_at),clock(utcnow())
    if not available<=cutoff<=now or not math.isfinite(q.actual) or abs(q.actual)>1e100:
        raise FoundationError('Invalid correction value or clock')
    with queue.catalog._db() as cat:
        cat.execute('BEGIN IMMEDIATE')
        now=clock(utcnow())
        if cutoff>now:raise FoundationError('Correction cutoff is in the future')
        row=cat.execute('SELECT * FROM df_forecast_actuals WHERE job_id=? AND sample_id=?',(jid,q.sample_id)).fetchone()
        if not row:raise KeyError('Actual not found; register original evidence first')
        before=dict(row);docs=_history(cat,jid,q.sample_id,before)
        for doc in docs:
            if content_sha(doc['request'])==request_sha:return doc
        if content_sha(before)!=q.expected_record_sha256:raise FoundationError('Actual revision conflict; refresh current evidence')
        if len(docs)>=100:raise FoundationError('Actual revision history budget exceeded')
        if not clock(before['available_at'])<available or not clock(before['created_at'])<now:
            raise FoundationError('Correction must have a later known and registration time')
        after={**before,'actual':q.actual,'available_at':available.isoformat(),'evaluation_as_of':cutoff.isoformat(),
               'source_reference':q.source_reference,'actor':actor,'created_at':now.isoformat()}
        doc={'format':'forecast-actual-revision-v1','job_id':jid,'sample_id':q.sample_id,'revision':len(docs)+1,
             'request':request,'before':before,'after':after,'reason':q.reason.strip(),'actor':actor,'recorded_at':now.isoformat()}
        cat.execute('INSERT INTO df_actual_revisions VALUES(?,?,?,?,?,?)',(jid,q.sample_id,doc['revision'],request_sha,json_text(doc),content_sha(doc)))
        cat.execute('UPDATE df_forecast_actuals SET actual=?,available_at=?,evaluation_as_of=?,source_reference=?,actor=?,created_at=? WHERE job_id=? AND sample_id=?',
                    tuple(after[k] for k in ('actual','available_at','evaluation_as_of','source_reference','actor','created_at','job_id','sample_id')))
    return doc


def as_of(cat,jid,rows,cutoff):
    """At most 500 members per call; verify all revision receipts for those IDs."""
    ids=[r['sample_id'] for r in rows]
    if not ids:return {}
    params=(jid,*ids);marks=','.join('?' for _ in ids)
    records={r['sample_id']:dict(r) for r in cat.execute('SELECT * FROM df_forecast_actuals WHERE job_id=? AND sample_id IN ('+marks+')',params)}
    revisions={}
    for row in cat.execute('SELECT * FROM df_actual_revisions WHERE job_id=? AND sample_id IN ('+marks+') ORDER BY sample_id,revision',params):
        d=_decode(row);revisions.setdefault(row['sample_id'],[]).append(d)
    out={}
    for sid,current in records.items():
        docs=revisions.get(sid,[])
        for n,d in enumerate(docs):
            if d['revision']!=n+1 or (n and d['before']!=docs[n-1]['after']):raise FoundationError('Actual revision chain mismatch')
        if docs and docs[-1]['after']!=current:raise FoundationError('Current actual differs from revision receipt')
        candidates=[d['before'] for d in docs]+[current]
        visible=[r for r in candidates if clock(r['available_at'])<=cutoff and clock(r['created_at'])<=cutoff]
        if visible:
            result=visible[-1].copy()
            result['first_available_at']=candidates[0]['available_at']
            out[sid]=result
    if set(revisions)-set(records):raise FoundationError('Actual revision chain has no current record')
    return out
