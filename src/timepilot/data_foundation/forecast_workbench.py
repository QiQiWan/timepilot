"""Explicit model-use revisions, business-key actual matching, and full-range trends.

All mutations are scoped to the existing owner/project boundary. A model-use
pointer is a user selection aid, not a deployment approval or automatic dispatch.
"""
from __future__ import annotations

import math
from collections import defaultdict
from contextlib import closing
from datetime import timedelta

from pydantic import Field
from .contracts import Strict, FoundationError, content_sha
from .partition_forecasts import PartitionForecasts, ActualBatch, ActualItem, _model, _clock
from .raw_frozen import _contract_identity
from .service import utcnow, json_text


class ModelUseChange(Strict):
    name: str = Field(min_length=1, max_length=80, pattern=r'^[A-Za-z0-9_-]+$')
    expected_revision: int = Field(ge=0)
    model_job_id: str = Field(pattern=r'^[a-f0-9]{64}$')
    model_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    note: str = Field(min_length=12, max_length=800)
    confirm: bool = False


class BusinessActual(Strict):
    entity_id: str = Field(min_length=1, max_length=1024)
    target_at: str = Field(max_length=80)
    business_key: str | None = Field(default=None, min_length=1, max_length=1024)
    decision_at: str | None = Field(default=None, max_length=80)
    actual: float
    available_at: str = Field(max_length=80)


class BusinessActualBatch(Strict):
    manifest_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    evaluation_as_of: str = Field(max_length=80)
    source_reference: str = Field(min_length=3, max_length=500)
    items: list[BusinessActual] = Field(min_length=1, max_length=5000)
    confirm: bool = False


def _contract(service, pid, jid, sha):
    _, _, spec, _ = _model(service, pid, jid, sha)
    bundle = service.bundle(pid, spec.bundle_id)
    anchor = next(b for b in bundle['assets'] if b['alias'] == spec.anchor_alias)
    sem, _, _ = service.semantic(pid, anchor['asset_id'], anchor['version_id'], anchor['semantic_sha256'])
    # Deliberately conservative: keep source semantic and target/time contract
    # stable. Different fitted weights and feature subsets remain permissible.
    return content_sha({'semantic': _contract_identity(sem), 'target': spec.target_column,
                        'anchor_id': spec.anchor_id, 'decision_at': spec.decision_at,
                        'target_at': spec.target_at, 'horizon': spec.forecast_horizon_seconds,
                        'calendar': spec.calendar_horizon.model_dump(mode='json') if spec.calendar_horizon else None})


class ModelUse:
    def __init__(self, service):
        self.service = service
        self.queue = PartitionForecasts(service)
        self.catalog = service.catalog
        with self.catalog._lock, self.catalog._db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS df_forecast_model_use(
                project_id TEXT NOT NULL, owner_id TEXT NOT NULL, name TEXT NOT NULL,
                revision INTEGER NOT NULL, document TEXT NOT NULL, digest TEXT NOT NULL,
                PRIMARY KEY(project_id,owner_id,name,revision))''')

    @staticmethod
    def _decode(row):
        import json
        d = json.loads(row['document'])
        if content_sha(d) != row['digest'] or d['revision'] != row['revision'] or d['name'] != row['name'] or d['project_id'] != row['project_id'] or d['owner_id'] != row['owner_id']:
            raise FoundationError('Model-use history signature mismatch')
        return d

    def list(self, pid):
        actor = self.queue._actor(pid, write=False)
        with self.catalog._db() as db:
            rows = db.execute('''SELECT a.* FROM df_forecast_model_use a WHERE project_id=? AND owner_id=?
                AND revision=(SELECT max(b.revision) FROM df_forecast_model_use b WHERE b.project_id=a.project_id AND b.owner_id=a.owner_id AND b.name=a.name)
                ORDER BY name''', (pid, actor)).fetchall()
        return {'items': [self._decode(r) for r in rows], 'scope': 'selection_only_not_deployment'}

    def history(self, pid, name, offset=0, limit=50):
        actor = self.queue._actor(pid, write=False)
        if not 0 <= offset <= 10000 or not 1 <= limit <= 100:
            raise FoundationError('Invalid model-use history pagination')
        with self.catalog._db() as db:
            rows = db.execute('SELECT * FROM df_forecast_model_use WHERE project_id=? AND owner_id=? AND name=? ORDER BY revision DESC LIMIT ? OFFSET ?', (pid, actor, name, limit, offset)).fetchall()
            total = db.execute('SELECT count(*) FROM df_forecast_model_use WHERE project_id=? AND owner_id=? AND name=?', (pid, actor, name)).fetchone()[0]
        return {'items': [self._decode(r) for r in rows], 'total': total, 'offset': offset, 'limit': limit}

    def change(self, pid, q):
        actor = self.queue._actor(pid)
        if not q.confirm or len(q.note.strip()) < 12:
            raise FoundationError('Confirm model-use version and reason')
        contract = _contract(self.service, pid, q.model_job_id, q.model_sha256)
        with self.catalog._lock, self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM df_forecast_model_use WHERE project_id=? AND owner_id=? AND name=? ORDER BY revision DESC LIMIT 1', (pid, actor, q.name)).fetchone()
            old = self._decode(row) if row else None
            revision = old['revision'] if old else 0
            if revision != q.expected_revision:
                raise TimeoutError('Model-use revision changed; refresh before switching')
            if old and old['contract_sha256'] != contract:
                raise FoundationError('Model-use target or semantic time contract differs; choose another name')
            if old and old['model_job_id'] == q.model_job_id and old['model_sha256'] == q.model_sha256:
                return old
            if revision >= 10000:
                raise FoundationError('Model-use history budget exceeded')
            if not old and db.execute('SELECT count(DISTINCT name) FROM df_forecast_model_use WHERE project_id=? AND owner_id=?', (pid, actor)).fetchone()[0] >= 100:
                raise FoundationError('Model-use slot budget exceeded')
            doc = {'project_id': pid, 'owner_id': actor, 'name': q.name, 'revision': revision+1,
                   'model_job_id': q.model_job_id, 'model_sha256': q.model_sha256, 'contract_sha256': contract,
                   'previous_model_job_id': old['model_job_id'] if old else None,
                   'previous_model_sha256': old['model_sha256'] if old else None,
                   'note': q.note.strip(), 'updated_at': utcnow(), 'production_eligible': False}
            db.execute('INSERT INTO df_forecast_model_use VALUES(?,?,?,?,?,?)', (pid, actor, q.name, revision+1, json_text(doc), content_sha(doc)))
        return doc


def resolve_actuals(queue, pid, jid, q):
    """Resolve exact entity/target, optionally anchor key and decision clock.

    A one-pass scan works for old immutable prediction indexes too. Reject
    ambiguous matches instead of assigning one actual to several origins.
    """
    folder, d = queue._asset(pid, jid)
    if q.manifest_sha256 != d['manifest_sha256']:
        raise FoundationError('Forecast version changed')
    cutoff = _clock(q.evaluation_as_of)
    if cutoff > _clock(utcnow()):
        raise FoundationError('Actual evaluation cutoff in future')
    wanted = {}
    for i, item in enumerate(q.items):
        target = _clock(item.target_at)
        if not item.entity_id.strip() or not target <= _clock(item.available_at) <= cutoff or not math.isfinite(item.actual) or abs(item.actual) > 1e100:
            raise FoundationError(f'Actual row {i+1}: invalid key, value or maturity clock')
        key = (item.entity_id, target.isoformat(), item.business_key, _clock(item.decision_at).isoformat() if item.decision_at else None)
        if key in wanted:
            raise FoundationError('Duplicate actual business key in batch')
        wanted[key] = i
    matches = [None] * len(q.items)
    ambiguous = set()
    with closing(queue._index(folder, d)) as db:
        for p in db.execute("SELECT sample_id,entity_id,business_key,decision_at,target_at FROM predictions WHERE target_at IS NOT NULL AND target_at!=''"):
            # Compiler persists canonical UTC ISO strings. Four probes cover
            # exact key/decision refinements without quadratic scanning.
            for key, decision in ((None, None), (p['business_key'], None), (None, p['decision_at']), (p['business_key'], p['decision_at'])):
                i = wanted.get((p['entity_id'], p['target_at'], key, decision))
                if i is None:
                    continue
                if matches[i] is not None and matches[i] != p['sample_id']:
                    ambiguous.add(i)
                matches[i] = p['sample_id']
    missing = [i+1 for i, value in enumerate(matches) if value is None]
    duplicate = len([m for m in matches if m is not None]) != len({m for m in matches if m is not None})
    blockers = []
    if missing: blockers.append('Unmatched rows: '+','.join(map(str, missing[:30])))
    if ambiguous: blockers.append('Ambiguous forecast origins; specify business_key or decision_at: '+','.join(str(i+1) for i in sorted(ambiguous)[:30]))
    if duplicate: blockers.append('Multiple business actual rows resolve to the same sample')
    resolved = []
    conflicts = set()
    if not blockers:
        resolved = [ActualItem(sample_id=m, actual=a.actual, available_at=a.available_at) for m,a in zip(matches,q.items,strict=True)]
        with queue.catalog._db() as cat:
            cat.execute('BEGIN')
            for i, a in enumerate(resolved):
                old = cat.execute('SELECT actual,available_at,source_reference FROM df_forecast_actuals WHERE job_id=? AND sample_id=?', (jid,a.sample_id)).fetchone()
                if old and tuple(old) != (a.actual,_clock(a.available_at).isoformat(),q.source_reference):
                    conflicts.add(i)
                    if len(conflicts)<=30: blockers.append(f'Conflicting immutable actual at row {i+1}')
    return {'manifest_sha256':d['manifest_sha256'], 'input_rows':len(q.items), 'matched_rows':sum(m is not None and i not in ambiguous for i,m in enumerate(matches)),
            'unmatched_rows':len(missing),'ambiguous_rows':len(ambiguous),'conflicting_rows':len(conflicts),'ready':not blockers,'blockers':blockers,
            'preview_rows':[{'row':i+1,'entity_id':a.entity_id,'target_at':_clock(a.target_at).isoformat(),'sample_id':matches[i] if i not in ambiguous else None,'status':'ambiguous' if i in ambiguous else 'unmatched' if matches[i] is None else 'conflict' if i in conflicts else 'matched'} for i,a in enumerate(q.items[:100])]}, resolved


def business_actuals(service, pid, jid, q, preview=False):
    queue = PartitionForecasts(service)
    queue._actor(pid, write=not preview)
    report, resolved = resolve_actuals(queue,pid,jid,q)
    if preview: return {**report,'writes_performed':0}
    if not q.confirm: raise FoundationError('Confirm business actual evidence')
    if not report['ready']: raise FoundationError('; '.join(report['blockers']))
    return queue.backfill(pid,jid,ActualBatch(manifest_sha256=q.manifest_sha256,evaluation_as_of=q.evaluation_as_of,
                                              source_reference=q.source_reference,items=resolved,confirm=True))


class Metrics:
    def __init__(self):
        self.rows = self.matched = 0
        self.pred = self.paired = self.actual = self.ae = self.se = self.den = self.bias = 0.
    def add(self,p,a):
        self.rows += 1; self.pred += p
        if a is not None:
            self.matched += 1; self.paired += p; self.actual += a
            e=p-a; self.ae+=abs(e); self.se+=e*e; self.den+=abs(a); self.bias+=e
    def result(self, aggregation="mean"):
        if not all(math.isfinite(v) for v in (self.pred,self.paired,self.actual,self.ae,self.se,self.den,self.bias)):
            raise FoundationError("Trend numeric aggregation exceeds finite range")
        n=self.matched; w=self.ae/self.den if self.den else None
        result={'rows':self.rows,'matched':n,'pending':self.rows-n,'mean_prediction':self.pred/self.rows if self.rows else None,
                'mean_paired_prediction':self.paired/n if n else None,'mean_actual':self.actual/n if n else None,
                'mae':self.ae/n if n else None,'rmse':math.sqrt(self.se/n) if n else None,
                'wape':w if w is not None and math.isfinite(w) else None,'bias':self.bias/n if n else None}
        if aggregation=='sum':
            result.update(sum_prediction=self.pred if self.rows else None,
                          sum_paired_prediction=self.paired if n else None,
                          sum_actual=self.actual if n else None)
        return result


def _sum_guard(db,cond,args,entity):
    # Refuse to silently double-count multiple forecast origins/rows for the
    # same entity and target. Caller explicitly elects additive quantities.
    missing=db.execute("SELECT count(*) FROM predictions WHERE (target_at IS NULL OR target_at='' OR entity_id IS NULL OR entity_id='')"+(' AND entity_id=?' if entity else ''),[entity] if entity else []).fetchone()[0]
    if missing:raise FoundationError('Quantity sum requires explicit entity and target clocks for all rows in the entity scope')
    duplicate=db.execute('SELECT 1 FROM predictions WHERE '+' AND '.join(cond)+' GROUP BY entity_id,target_at HAVING count(*)>1 LIMIT 1',args).fetchone()
    if duplicate:raise FoundationError('Quantity sum would double count entity/target; select an unambiguous asset or narrower range')


def _check_aggregation(axis,aggregation):
    if aggregation not in ('mean','sum') or (aggregation=='sum' and axis!='target'):
        raise FoundationError('Quantity sum requires target time and explicit additive aggregation')


def _aggregation_metadata(result,aggregation):
    if aggregation=='sum':
        result.update(aggregation='sum',aggregation_scope='caller-confirmed additive quantity; unique entity/target; paired sums compare identical rows; errors remain per-row')
    return result


def trend(service,pid,jid,entity='',start='',end='',axis='target',bucket='month',aggregation='mean'):
    _check_aggregation(axis,aggregation)
    if len(entity)>1024 or axis not in ('target','decision') or bucket not in ('day','week','month'):
        raise FoundationError('Invalid forecast trend filters')
    lo=_clock(start) if start else None; hi=_clock(end) if end else None
    if lo and hi and lo>=hi: raise FoundationError('Invalid trend range')
    queue=PartitionForecasts(service); folder,d=queue._asset(pid,jid)
    column='target_at' if axis=='target' else 'decision_at'
    cond=[f"{column} IS NOT NULL",f"{column}!=''"]; args=[]
    if entity:cond.append('entity_id=?');args.append(entity)
    if lo:cond.append(f'{column}>=?');args.append(lo.isoformat())
    if hi:cond.append(f'{column}<?');args.append(hi.isoformat())
    groups={}; total=Metrics()
    with closing(queue._index(folder,d)) as db, queue.catalog._db() as cat:
        cat.execute('BEGIN')  # one snapshot for all aggregated actuals
        if aggregation=='sum':_sum_guard(db,cond,args,entity)
        cursor=db.execute('SELECT sample_id,prediction,'+column+' AS clock FROM predictions WHERE '+' AND '.join(cond),args)
        while rows:=cursor.fetchmany(500):
            actuals=dict(cat.execute('SELECT sample_id,actual FROM df_forecast_actuals WHERE job_id=? AND sample_id IN ('+','.join('?' for _ in rows)+')',(jid,*(r['sample_id'] for r in rows))))
            for r in rows:
                dt=_clock(r['clock']); day=dt.date()
                key=(day-timedelta(days=day.weekday())).isoformat() if bucket=='week' else day.isoformat()[:7] if bucket=='month' else day.isoformat()
                if key not in groups:
                    if len(groups)>=2000:raise FoundationError('More than 2000 time buckets; choose a coarser bucket or narrower range')
                    groups[key]=Metrics()
                p=r['prediction']; a=actuals.get(r['sample_id']); groups[key].add(p,a);total.add(p,a)
        missing=db.execute(f"SELECT count(*) FROM predictions WHERE ({column} IS NULL OR {column}='')"+(' AND entity_id=?' if entity else ''),[entity] if entity else []).fetchone()[0]
    result={'manifest_sha256':d['manifest_sha256'],'filters':{'entity':entity,'start':lo.isoformat() if lo else '', 'end':hi.isoformat() if hi else ''},'axis':axis,'bucket':bucket,'timezone':'UTC','summary':total.result(aggregation),'missing_clock_rows':missing,
            'items':[{'period':k,**groups[k].result(aggregation)} for k in sorted(groups)],'scope':'all filtered prediction rows; actual comparisons paired only; monitoring evidence'}
    _aggregation_metadata(result,aggregation)
    return {**result,'trend_sha256':content_sha(result)}


def final_trend(service,pid,jid,entity='',start='',end='',axis='decision',bucket='month',aggregation='mean'):
    """Full filtered final holdout aggregate; does not reopen model selection."""
    import sqlite3
    from . import partition_model_results as pm
    _check_aggregation(axis,aggregation)
    if len(entity)>1024 or axis not in ('decision','target') or bucket not in ('day','week','month'):
        raise FoundationError('Invalid final trend filters')
    lo=_clock(start) if start else None; hi=_clock(end) if end else None
    if lo and hi and lo>=hi:raise FoundationError('Invalid trend range')
    folder,d=pm._load(service,pid,jid); path=folder/'index.sqlite';pm._checked(path,d['index_sha256'])
    column='decision_at' if axis=='decision' else 'target_at'
    cond=[f"{column} IS NOT NULL",f"{column}!=''"];args=[]
    if entity:cond.append('entity_id=?');args.append(entity)
    if lo:cond.append(f'{column}>=?');args.append(lo.isoformat())
    if hi:cond.append(f'{column}<?');args.append(hi.isoformat())
    groups={};total=Metrics()
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
        if aggregation=='sum':_sum_guard(db,cond,args,entity)
        for clock,p,a in db.execute('SELECT '+column+',prediction,actual FROM predictions WHERE '+' AND '.join(cond),args):
            day=_clock(clock).date();key=(day-timedelta(days=day.weekday())).isoformat() if bucket=='week' else day.isoformat()[:7] if bucket=='month' else day.isoformat()
            if key not in groups:
                if len(groups)>=2000:raise FoundationError('More than 2000 time buckets; choose a coarser bucket or narrower range')
                groups[key]=Metrics()
            groups[key].add(p,a);total.add(p,a)
        missing=db.execute(f"SELECT count(*) FROM predictions WHERE ({column} IS NULL OR {column}='')"+(' AND entity_id=?' if entity else ''),[entity] if entity else []).fetchone()[0]
    result={'manifest_sha256':d['manifest_sha256'],'filters':{'entity':entity,'start':lo.isoformat() if lo else '', 'end':hi.isoformat() if hi else ''},'axis':axis,'bucket':bucket,'timezone':'UTC','summary':total.result(aggregation),'missing_clock_rows':missing,
            'items':[{'period':k,**groups[k].result(aggregation)} for k in sorted(groups)],'scope':'all filtered final holdout rows; no new model selection'}
    _aggregation_metadata(result,aggregation)
    return {**result,'trend_sha256':content_sha(result)}


def trend_arrow(service,pid,jid,expected_sha256,entity='',start='',end='',axis='target',bucket='month',final=False,aggregation='mean'):
    """Export the exact verified aggregate to Arrow, via real native dependencies.

    Only the bounded aggregate is registered in DuckDB; raw prediction rows
    remain in the signed index. No simulated native fallback is permitted.
    """
    from .result_workbench import _native_dependencies
    data=(final_trend if final else trend)(service,pid,jid,entity,start,end,axis,bucket,aggregation)
    if data['trend_sha256']!=expected_sha256:
        raise TimeoutError('Trend snapshot changed; recompute before native export')
    duckdb,pa,_=_native_dependencies()
    ints=('rows','matched','pending')
    floats=('mean_prediction','mean_paired_prediction','mean_actual','mae','rmse','wape','bias')
    if aggregation=='sum':floats+=('sum_prediction','sum_paired_prediction','sum_actual')
    schema=pa.schema([pa.field('period',pa.string(),nullable=False),*[pa.field(k,pa.int64()) for k in ints],*[pa.field(k,pa.float64()) for k in floats]])
    table=pa.Table.from_pylist(data['items'],schema=schema)
    with duckdb.connect(':memory:') as db:
        db.register('trend',table)
        checked=db.execute('SELECT * FROM trend ORDER BY period').fetch_arrow_table()
    if checked.column_names!=schema.names or any(checked.schema.field(k).type!=schema.field(k).type for k in schema.names):raise FoundationError('Native trend Arrow schema mismatch')
    if checked.to_pylist()!=table.to_pylist():raise FoundationError('Native trend roundtrip mismatch')
    # DuckDB query output can relax nullability; export the reviewed schema.
    checked=checked.cast(schema,safe=True)
    sink=pa.BufferOutputStream()
    with pa.ipc.new_stream(sink,checked.schema) as writer:writer.write_table(checked)
    raw=sink.getvalue().to_pybytes()
    if len(raw)>8*1024*1024:raise FoundationError('Trend Arrow budget exceeded')
    return raw
