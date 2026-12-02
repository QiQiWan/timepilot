"""Verified result slices for inspection, export and reports.

References remain in the original stores. Native copies are private derived
outputs, never training assets. No native fallback is claimed as DuckDB.
"""
from __future__ import annotations
import csv
import io
import json
import math
import tempfile
from pathlib import Path
from collections import defaultdict
from typing import Literal
from pydantic import Field
from .contracts import Strict, FoundationError, content_sha
from .model_assets import ROW_FIELDS, _sequence_rows
from .service import hash_file
from .standardization_jobs import StandardizationJobs
from .feature_studies import FeatureStudies

FORMAT = 'prediction-slice-v1'
MAX_ROWS = 5000
FIELDS = ('prediction_id', 'result_kind', 'reference', 'evidence_sha256', 'run_id', 'model_id', 'task_kind', 'label_mature_at', 'actual_available_at', 'quantile', *ROW_FIELDS)
INTS = {'fold','horizon','source_row'}
FLOATS = {'actual','prediction','quantile'}

class ResultSelection(Strict):
    kind: Literal['sequence','comparison','tabular','study_development','study_final','tabular_frozen','model_hub_batch']
    reference: str = Field(min_length=1,max_length=150)
    variant: str | None = Field(default=None,max_length=100)
    fold: int | None = Field(default=None,ge=1,le=1000)
    model: str | None = Field(default=None,max_length=100)
    entity: str | None = Field(default=None,max_length=256)
    horizon: int | None = Field(default=None,ge=1,le=10000)
    scope: str | None = Field(default=None,max_length=100)
    expected_evidence_sha256: str | None = Field(default=None,pattern=r'^[0-9a-f]{64}$')
    expected_slice_sha256: str | None = Field(default=None,pattern=r'^[0-9a-f]{64}$')


def directory(registry,pid,offset=0,limit=50):
    owner=registry.auth._actor(pid,write=False)
    if not 0<=offset<=5000 or not 1<=limit<=100:raise FoundationError('Invalid result directory page')
    with registry.catalog._db() as db:
        db.execute('BEGIN')
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        parts=["SELECT kind,result_id AS reference,result_id AS version_ref,created_at AS updated_at FROM df_model_results WHERE project_id=?"]
        args=[pid]
        if 'df_raw_frozen_results' in tables:
            parts.append("SELECT 'tabular_frozen',result_id,result_id,created_at FROM df_raw_frozen_results WHERE project_id=? AND owner_id=?")
            args.extend((pid,owner))
        if 'df_feature_studies' in tables:
            for phase in ('development','final'):
                parts.append(f"SELECT 'study_{phase}',view_id,{phase}_sha256,updated_at FROM df_feature_studies WHERE project_id=? AND owner_id=? AND {phase}_sha256 IS NOT NULL")
                args.extend((pid,owner))
        if 'df_partition_training' in tables:
            # A partition result has a separate bounded reader; old completed
            # jobs with aggregate metrics only remain in the task directory.
            expr="CASE WHEN json_valid(result) THEN json_extract(result,'$.prediction_asset.manifest_sha256') END"
            parts.append(f"SELECT 'partition_final',job_id,{expr},updated_at FROM df_partition_training WHERE project_id=? AND owner_id=? AND status='completed' AND ({expr}) IS NOT NULL")
            args.extend((pid,owner))
        if 'df_partition_forecasts' in tables:
            expr="CASE WHEN json_valid(result) THEN json_extract(result,'$.manifest_sha256') END"
            parts.append(f"SELECT 'partition_forecast',job_id,{expr},updated_at FROM df_partition_forecasts WHERE project_id=? AND owner_id=? AND status='succeeded' AND ({expr}) IS NOT NULL")
            args.extend((pid,owner))
        if 'model_prediction_assets' in tables:
            # Historical references may no longer have active approval; open
            # verifies the original service and pins the current manifest.
            parts.append("SELECT 'tabular',task_id,run_id,created_at FROM model_prediction_assets WHERE project_id=?")
            args.append(registry.catalog._id(pid))
        if 'mh_binding_runs' in tables:
            parts.append("SELECT 'model_hub_batch',binding_run_id,binding_run_id,updated_at FROM mh_binding_runs WHERE project_id=? AND owner_id=? AND status='succeeded'")
            args.extend((pid, owner))
        sql=' UNION ALL '.join(parts)
        total=db.execute('SELECT count(*) FROM ('+sql+')',args).fetchone()[0]
        rows=db.execute('SELECT * FROM ('+sql+') ORDER BY updated_at DESC,kind,reference,version_ref LIMIT ? OFFSET ?',(*args,limit,offset)).fetchall()
    return dict(items=[dict(r) for r in rows],offset=offset,limit=limit,total=total,
                notice='Metadata only. Opening a result verifies its original source, approval and evidence. Old tabular runs may be unavailable.')


def options(registry,pid,kind,reference,version_ref=None):
    registry.auth._actor(pid,write=False)
    if kind=='model_hub_batch':
        from .model_bindings import ModelDataBindings
        bundle=ModelDataBindings(registry.service).result_bundle(pid,reference)
        if version_ref is not None and version_ref!=reference:raise FoundationError('Model Hub binding result reference changed')
        choices=[dict(variant=None,fold=None,evidence_sha256=bundle['evidence_sha256'])]
    elif kind=='partition_forecast':
        from .partition_forecasts import PartitionForecasts
        d=PartitionForecasts(registry.service).manifest(pid,reference)
        if version_ref is not None and version_ref!=d['manifest_sha256']:raise FoundationError('Forecast result reference changed')
        return {'kind':kind,'reference':reference,'reader':'partition_forecast_asset','choices':[dict(variant=None,fold=None,evidence_sha256=d['manifest_sha256'])]}
    elif kind=='partition_final':
        from .partition_model_results import manifest
        d=manifest(registry.service,pid,reference)
        if version_ref is not None and version_ref!=d['manifest_sha256']:raise FoundationError('Partition result reference changed')
        return {'kind':kind,'reference':reference,'reader':'partition_prediction_asset','choices':[dict(variant=None,fold=None,evidence_sha256=d['manifest_sha256'])]}
    elif kind in ('study_development','study_final'):
        doc=FeatureStudies(registry.service).get(pid,reference)
        phase='development' if kind=='study_development' else 'final'
        if not doc.get(phase):raise KeyError('Study phase not available')
        if version_ref is not None and version_ref!=doc[phase+'_sha256']:raise FoundationError('Study reference changed')
        if phase=='development':
            choices=[dict(variant=v['id'],fold=i+1,evidence_sha256=f['prediction_sha256']) for v in doc['development']['variants'] for i,f in enumerate(v['folds'])]
        else:choices=[dict(variant=None,fold=None,evidence_sha256=doc['final']['predictions_sha256'])]
    elif kind=='tabular':
        if registry.unified_runs is None:raise FoundationError('Tabular service unavailable')
        scope=registry.unified_runs.summary(pid,reference)
        if not scope.get('report_available') or not scope.get('prediction_asset'):raise FoundationError('No current approved prediction asset')
        if version_ref is not None and version_ref!=scope['run_id']:raise FoundationError('Historical tabular run is not the current approved run')
        choices=[dict(variant=None,fold=None,evidence_sha256=scope['prediction_asset']['manifest_sha256'])]
    elif kind=='tabular_frozen':
        from .raw_frozen import RawPredictions
        d=RawPredictions(registry.service).get(pid,reference)
        if version_ref is not None and version_ref!=reference:raise FoundationError('Frozen inference result changed')
        choices=[dict(variant=None,fold=None,evidence_sha256=d['result_sha256'])]
    elif kind in ('sequence','comparison'):
        r=registry.result(pid,reference)
        if r['kind']!=kind or version_ref is not None and version_ref!=reference:raise FoundationError('Result reference mismatch')
        choices=[dict(variant=None,fold=None,evidence_sha256=reference)]
    else:raise FoundationError('Unknown result kind')
    return {'kind':kind,'reference':reference,'choices':choices}


def _selection(q):
    return q.model_dump(mode='json',exclude={'expected_evidence_sha256','expected_slice_sha256'})


def _check_selection(q):
    if q.kind=='study_development' and (not q.variant or q.fold is None):raise FoundationError('Select study variant and fold')
    if q.kind in ('sequence','comparison','study_final','tabular_frozen','model_hub_batch') and q.fold is not None:raise FoundationError('Fold filter does not apply')
    if q.kind in ('sequence','study_final','tabular_frozen','model_hub_batch') and q.variant is not None:raise FoundationError('Variant filter does not apply')


def _normalized(row,q,sig,metadata):
    # CSV source adapters may represent nullable metadata with empty strings.
    out={k:row.get(k) for k in ROW_FIELDS}
    for k in ROW_FIELDS:
        if out[k]=='':out[k]=None
        if out[k] is not None:
            if k in INTS:
                v=float(out[k])
                if not math.isfinite(v) or v!=int(v):raise FoundationError('Invalid result integer')
                out[k]=int(v)
            elif k in FLOATS:
                out[k]=float(out[k])
                if not math.isfinite(out[k]):raise FoundationError('Nonfinite result value')
            else:out[k]=str(out[k])
    if out['prediction'] is None or out['sample_id'] is None:raise FoundationError('Missing prediction or identity')
    if out['prediction_kind']=='positive_class_probability':
        if not 0<=out['prediction']<=1 or out['actual'] not in (None,0.,1.):raise FoundationError('Invalid binary classification result')
    elif out['prediction_kind']!='numeric_forecast':raise FoundationError('Unsupported prediction kind')
    identity=content_sha([q.kind,q.reference,sig,*[out[k] for k in ('scope','variant','model','fold','sample_id','entity','decision_at','target_at','horizon')]])
    return dict(prediction_id=identity,result_kind=q.kind,reference=q.reference,evidence_sha256=sig,**metadata,**out)


def collect(registry,pid,q):
    _check_selection(q)
    sig=q.expected_evidence_sha256;offset=0;rows=[];seen=set();scanned=0
    base=dict(run_id=None,model_id=None,task_kind=None,label_mature_at=None,actual_available_at=None,quantile=None)
    study_rows={};sequence_runs={};single_read=None
    if q.kind.startswith('study_'):
        from .feature_studies import _source
        d=FeatureStudies(registry.service).get(pid,q.reference)
        base.update(run_id=d.get('study_id'),task_kind=d['plan']['request']['task_kind']) if d.get('plan') else None
        _,source,ids=_source(registry.service,pid,q.reference)
        study_rows={i:r for i,r in zip(ids,source)}
    elif q.kind=='model_hub_batch':
        from .model_bindings import ModelDataBindings
        bundle=ModelDataBindings(registry.service).result_bundle(pid,q.reference)
        if sig is not None and sig!=bundle['evidence_sha256']:raise FoundationError('Model Hub result evidence changed')
        sig=bundle['evidence_sha256']
        base.update(run_id=q.reference,model_id=bundle['manifest']['model_id'],task_kind='model_hub_forecast')
        single_read=bundle['rows']
    elif q.kind=='tabular_frozen':
        from .raw_frozen import RawPredictions, rows as frozen_rows
        doc=RawPredictions(registry.service).get(pid,q.reference)
        if sig is not None and sig!=q.reference:raise FoundationError('Result evidence changed')
        sig=q.reference;base.update(task_kind=doc['task_kind'],model_id=doc['state_sha256'])
        single_read=list(frozen_rows(doc))
    elif q.kind=='tabular':
        if registry.bridge is None or registry.unified_runs is None:raise FoundationError('Tabular service unavailable')
        current=registry.unified_runs.summary(pid,q.reference)
        if not current.get('report_available') or not current.get('prediction_asset'):raise FoundationError('No current approved prediction asset')
        current_sig=current['prediction_asset']['manifest_sha256']
        if sig is not None and sig!=current_sig:raise FoundationError('Result evidence changed')
        sig=current_sig;base.update(run_id=current['run_id'],task_kind=registry.bridge.tasks.get(pid,q.reference)['spec']['task_kind'])
    else:
        d=registry.result(pid,q.reference)
        if d['kind']!=q.kind:raise FoundationError('Result kind mismatch')
        doc=d['document'];sequence_runs={None:doc} if q.kind=='sequence' else {v['id']:v['result'] for v in doc['runs'] if v['status']=='computed'}
        base['task_kind']='sequence_forecast'
        # The complete result was just verified with its immutable sources.
        # Avoid reloading and rehashing it for every 200-row internal page.
        if sig is not None and sig!=q.reference:raise FoundationError('Result evidence changed')
        sig=q.reference
        single_read=[]
        for r in _sequence_rows(q.kind,doc,q.variant):
            if len(single_read)>=MAX_ROWS:raise FoundationError('Result slice exceeds 5000 source rows; no truncation')
            single_read.append(r)

    while offset is not None:
        if single_read is not None:
            page=dict(items=single_read,total=len(single_read),evidence_sha256=sig,next_offset=None)
        else:
            page=registry.rows(pid,q.kind,q.reference,offset,200,q.variant,q.fold,sig)
        sig=page['evidence_sha256']
        if page['total'] is not None and page['total']>MAX_ROWS:raise FoundationError('Result slice exceeds 5000 source rows; select a narrower supported variant/fold')
        for raw in page['items']:
            scanned+=1
            if scanned>MAX_ROWS:raise FoundationError('Result slice exceeds 5000 source rows; no truncation')
            meta=dict(base)
            if study_rows:
                src=study_rows.get(raw['sample_id'])
                if src is None:raise FoundationError('Study prediction sample not in verified source')
                raw={**raw,'entity':src.get('entity_id'),'decision_at':src.get('decision_at'),'target_at':src.get('target_at'),'source_row':src.get('source_row')}
                meta['label_mature_at']=src.get('label_mature_at') or None
            if sequence_runs:
                seq=sequence_runs[raw['variant']];original=seq['forecasts'][int(raw['sample_id'])]
                meta.update(run_id=seq.get('sequence_job_id'),model_id=seq.get('model_id'),actual_available_at=original.get('actual_available_at'))
            r=_normalized(raw,q,sig,meta)
            if r['prediction_id'] in seen:raise FoundationError('Duplicate prediction identity')
            seen.add(r['prediction_id'])
            if all(getattr(q,k) is None or getattr(q,k)==r[k] for k in ('model','entity','horizon','scope')):rows.append(r)
        nxt=page['next_offset']
        if nxt is not None and (nxt<=offset or nxt!=offset+len(page['items'])):raise FoundationError('Invalid source pagination')
        offset=nxt
    if not rows:raise FoundationError('No predictions match the selected slice')
    manifest=dict(format=FORMAT,selection=_selection(q),evidence_sha256=sig,rows=len(rows),source_rows_scanned=scanned,rows_sha256=content_sha(rows))
    manifest['slice_sha256']=content_sha(manifest)
    if q.expected_slice_sha256 is not None and q.expected_slice_sha256!=manifest['slice_sha256']:raise FoundationError('Result slice changed')
    return manifest,rows


def summarize(rows):
    # Never combine evaluation scopes, different models, horizons or units.
    groups=defaultdict(list)
    for r in rows:groups[tuple(r[k] for k in ('scope','prediction_kind','model','variant','unit','horizon'))].append(r)
    if len(groups)>256:raise FoundationError('Too many metric groups; narrow the result slice')
    out=[]
    for key,rs in groups.items():
        g=dict(zip(('scope','prediction_kind','model','variant','unit','horizon'),key))
        ys=[(r['actual'],r['prediction']) for r in rs if r['actual'] is not None];n=len(ys)
        g.update(rows=len(rs),scored=n,unscored=len(rs)-n,metrics=None,diagnostics=None)
        if n:
            if g['prediction_kind']=='numeric_forecast':
                errors=[p-y for y,p in ys]
                try:
                    ae=math.fsum(abs(x) for x in errors);denom=math.fsum(abs(y) for y,p in ys)
                    g['metrics']=dict(mae=ae/n,rmse=math.sqrt(math.fsum(x*x for x in errors)/n),bias=math.fsum(errors)/n,wape=ae/denom if denom else None)
                except (OverflowError,ValueError) as exc:raise FoundationError('Prediction error statistics overflow') from exc
                if not all(v is None or math.isfinite(v) for v in g['metrics'].values()):raise FoundationError('Prediction error statistics overflow')
                lo,hi=min(errors),max(errors)
                if lo==hi:bins=[dict(lower=lo,upper=hi,count=n)]
                else:
                    width=(hi-lo)/10
                    if not math.isfinite(width) or width<=0:raise FoundationError('Residual histogram range is not finite')
                    counts=[0]*10
                    for e in errors:counts[min(9,max(0,int((e-lo)/width)))]+=1
                    bins=[dict(lower=lo+i*width,upper=hi if i==9 else lo+(i+1)*width,count=count) for i,count in enumerate(counts)]
                g['diagnostics']=dict(kind='signed_residual_histogram',bins=bins)
            else:
                from sklearn.metrics import average_precision_score,roc_auc_score
                y=[a for a,p in ys];p=[p for a,p in ys];tp=sum(a==1 and b>=.5 for a,b in ys);fp=sum(a==0 and b>=.5 for a,b in ys);tn=sum(a==0 and b<.5 for a,b in ys);fn=n-tp-fp-tn
                both=len(set(y))==2
                g['metrics']=dict(brier=math.fsum((a-b)**2 for a,b in ys)/n,average_precision=float(average_precision_score(y,p)) if both else None,roc_auc=float(roc_auc_score(y,p)) if both else None,threshold=.5,tp=tp,fp=fp,tn=tn,fn=fn)
                bins=[[] for _ in range(10)]
                for actual,prob in ys:bins[min(9,int(prob*10))].append((actual,prob))
                g['diagnostics']=dict(kind='probability_calibration',bins=[dict(lower=i/10,upper=(i+1)/10,count=len(b),mean_probability=math.fsum(p for a,p in b)/len(b) if b else None,positive_fraction=math.fsum(a for a,p in b)/len(b) if b else None) for i,b in enumerate(bins)])
        out.append(g)
    return out


def page(registry,pid,q,offset=0,limit=50):
    if not 0<=offset<=MAX_ROWS or not 1<=limit<=200:raise FoundationError('Invalid slice page')
    m,rows=collect(registry,pid,q)
    return dict(manifest=m,backend='verified_bounded_rows',items=rows[offset:offset+limit],offset=offset,limit=limit,next_offset=offset+limit if offset+limit<len(rows) else None,groups=summarize(rows))


def report(registry,pid,q):
    m,rows=collect(registry,pid,q)
    doc=dict(manifest=m,groups=summarize(rows),notice='Metrics describe the selected prediction positions only. Repeated folds may reuse samples. No inference of business efficacy, causality or external blind evaluation.')
    return {**doc,'report_sha256':content_sha(doc)}


def export_csv(registry,pid,q):
    m,rows=collect(registry,pid,q);out=io.StringIO(newline='');w=csv.DictWriter(out,fieldnames=FIELDS);w.writeheader()
    for r in rows:w.writerow({k:("'"+v if isinstance(v,str) and v.lstrip().startswith(('=','+','-','@')) else v) for k,v in r.items()})
    return m,out.getvalue()


def lineage(registry,pid,q,prediction_id):
    m,rows=collect(registry,pid,q)
    r=next((v for v in rows if v['prediction_id']==prediction_id),None)
    if r is None:raise KeyError('Prediction not in selected slice')
    if q.kind=='model_hub_batch':
        from .model_bindings import ModelDataBindings
        evidence=ModelDataBindings(registry.service).lineage(pid,q.reference,r['sample_id'])
    elif q.kind in ('sequence','comparison'):
        d=registry.result(pid,q.reference)['document']
        if q.kind=='comparison':d=next(v['result'] for v in d['runs'] if v['id']==r['variant'] and v['status']=='computed')
        evidence=dict(source={k:d[k] for k in ('asset_id','version_id','source_sha256','semantic_sha256')},future_source=d['future_source'],prediction=d['forecasts'][int(r['sample_id'])])
    elif q.kind=='tabular_frozen':
        from .raw_frozen import RawPredictions
        d=RawPredictions(registry.service).get(pid,q.reference)
        evidence={'source_refs':d['source_refs'],'state_sha256':d['state_sha256'],'prediction':next(x for x in d['items'] if x['sample_id']==r['sample_id'])}
    elif q.kind.startswith('study_'):
        evidence=registry.service.view(pid,q.reference,sample_id=r['sample_id'])
    else:
        evidence=registry.unified_runs.prediction_lineage(pid,q.reference,row_id=int(r['sample_id']))
    # Re-pin after retrieving evidence, particularly a mutable current tabular pointer.
    collect(registry,pid,q.model_copy(update={'expected_slice_sha256':m['slice_sha256']}))
    return dict(manifest=m,prediction=r,lineage=evidence)


def _native_dependencies():
    try:
        import duckdb
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise FoundationError('Native result publication/query blocked: '+str(exc)) from exc
    return duckdb,pa,pq


def _native_schema(pa):
    return pa.schema([pa.field('_position',pa.int64(),nullable=False)]+[
        pa.field(k,pa.int64() if k in INTS else pa.float64() if k in FLOATS else pa.string()) for k in FIELDS])


def _native_folder(registry,pid,m):
    return Path(registry.catalog.root)/'prediction_result_slices'/content_sha(pid)[:24]/m['slice_sha256']


def _native_receipt(folder,m,pq,schema):
    path=folder/'predictions.parquet'
    try:
        receipt=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
        if (receipt['manifest']!=m or receipt['backend']!='pyarrow_parquet_duckdb' or
                receipt['receipt_sha256']!=content_sha({k:v for k,v in receipt.items() if k!='receipt_sha256'}) or
                receipt['parquet_sha256']!=hash_file(path)):
            raise FoundationError('Native result snapshot checksum mismatch')
        if pq.read_schema(path)!=schema:
            raise FoundationError('Native result schema mismatch')
    except (OSError,KeyError,TypeError,ValueError) as exc:
        if isinstance(exc,FoundationError):raise
        raise FoundationError('Native result snapshot is incomplete or invalid') from exc
    return receipt,path


def _read_rows(db,path,offset,limit):
    cur=db.execute('SELECT * FROM read_parquet(?) ORDER BY _position LIMIT ? OFFSET ?', [str(path),limit,offset])
    if [d[0] for d in cur.description]!=['_position',*FIELDS]:
        raise FoundationError('Native result columns changed')
    output=[]
    for i,record in enumerate(cur.fetchall(),offset):
        if record[0]!=i:raise FoundationError('Native result position mismatch')
        output.append(dict(zip(FIELDS,record[1:])))
    return output


_GROUP_KEYS=('scope','prediction_kind','model','variant','unit','horizon')


def _verify_native_aggregates(db,path,groups):
    # Fixed SQL, no caller-supplied identifiers or expressions. Grouped
    # arithmetic is computed by DuckDB; AP/AUC, bins and canonical report
    # numbers still use the existing Python contract. Verify against it.
    keys=','.join('"'+k+'"' for k in _GROUP_KEYS)
    sql=f"""SELECT {keys}, count(*), count(actual),
        avg(abs(prediction-actual)), sqrt(avg(pow(prediction-actual,2))),
        avg(prediction-actual), sum(abs(prediction-actual))/nullif(sum(abs(actual)),0),
        avg(pow(prediction-actual,2)),
        count(*) FILTER (WHERE actual=1 AND prediction>=0.5),
        count(*) FILTER (WHERE actual=0 AND prediction>=0.5),
        count(*) FILTER (WHERE actual=0 AND prediction<0.5),
        count(*) FILTER (WHERE actual=1 AND prediction<0.5)
        FROM read_parquet(?) GROUP BY {keys}"""
    found=db.execute(sql,[str(path)]).fetchall()
    expected={tuple(g[k] for k in _GROUP_KEYS):g for g in groups}
    if len(found)!=len(expected):raise FoundationError('Native metric group mismatch')
    def equal(a,b):
        return a is None and b is None or a is not None and b is not None and math.isfinite(float(a)) and math.isclose(float(a),float(b),rel_tol=1e-10,abs_tol=1e-10)
    for record in found:
        g=expected.pop(tuple(record[:len(_GROUP_KEYS)]),None)
        n,scored,mae,rmse,bias,wape,brier,tp,fp,tn,fn=record[len(_GROUP_KEYS):]
        if g is None or (n,scored)!=(g['rows'],g['scored']):raise FoundationError('Native metric membership mismatch')
        if not scored:continue
        values=dict(mae=mae,rmse=rmse,bias=bias,wape=wape) if g['prediction_kind']=='numeric_forecast' else dict(brier=brier,tp=tp,fp=fp,tn=tn,fn=fn)
        if not all(equal(v,g['metrics'][k]) for k,v in values.items()):raise FoundationError('Native metric numerical mismatch')
    if expected:raise FoundationError('Native metric groups missing')


def native_snapshot(registry,pid,q):
    """Publish a bounded private Parquet twin; never a training asset."""
    registry.auth._actor(pid)
    duckdb,pa,pq=_native_dependencies()
    from timepilot.project_migrations import catalog_startup_lock
    m,rows=collect(registry,pid,q)
    dest=_native_folder(registry,pid,m);root=dest.parent
    root.mkdir(parents=True,exist_ok=True)
    schema=_native_schema(pa)
    def check(folder):
        receipt,path=_native_receipt(folder,m,pq,schema)
        with duckdb.connect(':memory:') as db:
            count=db.execute('SELECT count(*) FROM read_parquet(?)',[str(path)]).fetchone()[0]
            found=_read_rows(db,path,0,len(rows))
            _verify_native_aggregates(db,path,summarize(rows))
        if count!=len(rows) or found!=rows or hash_file(path)!=receipt['parquet_sha256']:
            raise FoundationError('Native result rows differ from verified source')
        return receipt
    with catalog_startup_lock(root/'.publication.lock',timeout_seconds=30):
        if dest.exists():return check(dest)
        if sum(p.is_dir() for p in root.iterdir())>=100:raise FoundationError('Native result slice storage limit reached')
        import shutil
        stage=Path(tempfile.mkdtemp(prefix='.pending-',dir=root))
        try:
            pq.write_table(pa.Table.from_pylist([dict(_position=i,**r) for i,r in enumerate(rows)],schema=schema),stage/'predictions.parquet',compression='zstd')
            receipt=dict(manifest=m,parquet_sha256=hash_file(stage/'predictions.parquet'),backend='pyarrow_parquet_duckdb',pyarrow_version=pa.__version__,duckdb_version=duckdb.__version__)
            receipt['receipt_sha256']=content_sha(receipt)
            (stage/'manifest.json').write_text(json.dumps(receipt,ensure_ascii=False),encoding='utf-8')
            check(stage)
            collect(registry,pid,q.model_copy(update={'expected_slice_sha256':m['slice_sha256']}))
            stage.rename(dest)
            return receipt
        finally:
            if stage.exists():shutil.rmtree(stage)


def _open_native(registry,pid,q):
    # Source authorization, current approval and bytes are revalidated on
    # every read. The snapshot does not bypass the 5000-row source bound.
    m,rows=collect(registry,pid,q)
    root=_native_folder(registry,pid,m)
    if not root.is_dir():raise FoundationError('No native snapshot for this exact selection; publish first')
    duckdb,pa,pq=_native_dependencies()
    schema=_native_schema(pa)
    receipt,path=_native_receipt(root,m,pq,schema)
    return m,rows,receipt,path,duckdb,pa,schema


def native_page(registry,pid,q,offset=0,limit=50):
    if not 0<=offset<=MAX_ROWS or not 1<=limit<=200:raise FoundationError('Invalid slice page')
    m,rows,receipt,path,duckdb,_,_=_open_native(registry,pid,q)
    groups=summarize(rows)
    with duckdb.connect(':memory:') as db:
        count=db.execute('SELECT count(*) FROM read_parquet(?)',[str(path)]).fetchone()[0]
        found=_read_rows(db,path,offset,limit)
        _verify_native_aggregates(db,path,groups)
    if count!=len(rows) or found!=rows[offset:offset+limit] or hash_file(path)!=receipt['parquet_sha256']:
        raise FoundationError('Native result page differs from verified source')
    return dict(manifest=m,backend='pyarrow_parquet_duckdb',items=found,offset=offset,limit=limit,next_offset=offset+limit if offset+limit<len(rows) else None,groups=groups,native_receipt_sha256=receipt['receipt_sha256'],native_aggregates_verified=True)


def native_arrow(registry,pid,q):
    """Read the exact published slice as Arrow IPC, for bounded local BI.

    The Arrow payload is an immutable presentation copy, not a new dataset.
    Both pinned signatures are mandatory; no implicit publication or fallback.
    """
    if not q.expected_slice_sha256 or not q.expected_evidence_sha256:
        raise FoundationError('Pin result evidence and slice before Arrow export')
    m,rows,receipt,path,duckdb,pa,schema=_open_native(registry,pid,q)
    with duckdb.connect(':memory:') as db:
        arrow=db.execute('SELECT * FROM read_parquet(?) ORDER BY _position',[str(path)]).fetch_arrow_table()
        # DuckDB may expose large strings or nullable position; enforce our
        # canonical schema and independently verify all rows before release.
        arrow=arrow.cast(schema,safe=True)
        _verify_native_aggregates(db,path,summarize(rows))
    if arrow.to_pylist()!=[dict(_position=i,**r) for i,r in enumerate(rows)] or hash_file(path)!=receipt['parquet_sha256']:
        raise FoundationError('Native Arrow rows differ from verified source')
    sink=pa.BufferOutputStream()
    with pa.ipc.new_stream(sink,schema) as writer:writer.write_table(arrow)
    payload=sink.getvalue().to_pybytes()
    if len(payload)>32*1024*1024:raise FoundationError('Arrow presentation payload exceeds 32 MiB')
    # Recheck current approval and authorization before handing over bytes.
    collect(registry,pid,q)
    return m,receipt,payload


def report_markdown(registry,pid,q):
    d=report(registry,pid,q);m=d['manifest']
    # Markdown is plain text, no executable HTML or raw user-controlled links.
    def safe(v):
        import html
        return html.escape(str(v if v is not None else '—')).replace('|','&#124;').replace('\r',' ').replace('\n',' ').replace('`','&#96;').replace('[','&#91;').replace(']','&#93;')
    lines=['# 预测结果分析报告','','- 结果类型：'+safe(m['selection']['kind']),'- 结果引用：'+safe(m['selection']['reference']),'- 原结果证据：`'+m['evidence_sha256']+'`','- 分析切片签名：`'+m['slice_sha256']+'`','- 行签名：`'+m['rows_sha256']+'`','- 报告签名：`'+d['report_sha256']+'`',f"- 选中 {m['rows']} 条预测位置；扫描 {m['source_rows_scanned']} 条。",'', '## 分组评价','','|评价范围|模型|方案|跨度|单位|有效评价/总数|指标|','|---|---|---|---|---|---|---|']
    for g in d['groups']:
        metrics='；'.join(f'{k}={v:.8g}' if isinstance(v,(int,float)) else f'{k}=不可计算' for k,v in (g['metrics'] or {}).items()) or '尚无真实值，不计算误差'
        lines.append('|'+ '|'.join(safe(v) for v in [g['scope'],g['model'],g['variant'],g['horizon'],g['unit'],f"{g['scored']}/{g['rows']}",metrics])+'|')
    lines+=['','## 适用范围','','各组按评价范围、预测类型、模型、方案、目标单位及跨度分别计算。验证折可能重复使用同一业务样本；上述统计针对预测位置。分类阈值固定为0.5，仅用于本次诊断。没有真实值时不计算误差。结果不证明真实业务收益、因果关系或外部盲测有效性。','']
    return m,'\n'.join(lines)
