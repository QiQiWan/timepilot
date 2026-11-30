"""Immutable numeric model and final predictions, linked to completed training receipt.
CSV exports and a derived read-only SQLite index; no pickle or production approval.
"""
from __future__ import annotations
import csv
import hashlib
import json
import math
import os
import shutil
import sqlite3
from pathlib import Path
from contextlib import closing
from .contracts import FoundationError, content_sha
from .service import hash_file, json_text
from .temporal import parse_time

META=('sample_id','source_row','entity_id','decision_at','target_at','feature_available_at','label_mature_at')
FIELDS=(*META,'actual','prediction','residual','baseline_prediction')
FORMAT='partition-regression-result-v1'
MAX_BYTES=1024**3


def _root(service,pid):
    return Path(service.root)/hashlib.sha256(pid.encode()).hexdigest()[:24]/'partition_model_results'


def _write(path,doc):
    with path.open('w',encoding='utf-8') as f:
        f.write(json_text(doc)+'\n');f.flush();os.fsync(f.fileno())


def predict(model,x):
    import numpy as np
    if model['format']!='partition-frozen-regression-v1':raise FoundationError('Unknown frozen regression format')
    x=np.asarray(x,dtype=np.float64)
    if x.ndim!=2 or x.shape[1]!=len(model['features']) or np.any(np.isinf(x)) or np.any(np.abs(x)>1e100):raise FoundationError('Invalid frozen predictor matrix')
    if model['method']=='streamed_auto_regression_v1':
        from .partition_auto_training import predict_model
        out=predict_model(model['model'],x,np.asarray(model['train_mean_x']),np.asarray(model['train_scale_x']))
    elif model['method']=='streamed_centered_ridge_v1':
        if not np.all(np.isfinite(x)):raise FoundationError('Ridge requires complete predictors')
        out=x@np.asarray(model['model']['coef'])+model['model']['intercept']
    else:raise FoundationError('Unsupported frozen regression method')
    if not np.all(np.isfinite(out)):raise FoundationError('Non-finite frozen prediction')
    return out


class ResultWriter:
    def __init__(self,service,row,req,dev,progress=lambda *a:None):
        from .partitioned_views import _manifest
        _,source=_manifest(service,row['project_id'],row['asset_id'])
        self.model={'format':'partition-frozen-regression-v1','job_id':row['job_id'],'project_id':row['project_id'],'asset_id':row['asset_id'],
                    'feature_manifest_sha256':req.manifest_sha256,'source_identity':source['identity'],'request_sha256':row['request_sha256'],
                    'development_sha256':row['development_sha256'],'method':dev['method'],'mode':req.mode,
                    **{k:dev[k] for k in ('features','train_before','final_from','train_mean_x','train_scale_x','train_mean_y','missing_policy')},
                    'model':dev['winner']['model'],'production_eligible':False}
        self.service=service;self.req=req;self.dev=dev;self.progress=progress;self.reference_sha=None
        self.validation_evidence={k:dev[k] for k in ('rolling_validation','entity_validation','statistical_evidence') if k in dev}
        root=_root(service,row['project_id']);root.mkdir(parents=True,exist_ok=True)
        self.dest=root/row['job_id'];self.stage=root/('.staging-'+row['job_id']);self.parts=[];self.rows=0;self.pending=None;self.bytes=0;self.member=hashlib.sha256();self.db=None

    def __enter__(self):
        shutil.rmtree(self.stage,ignore_errors=True);self.stage.mkdir()
        try:
            self.db=sqlite3.connect(self.stage/'index.sqlite')
            self.db.execute('PRAGMA journal_mode=DELETE');self.db.execute('PRAGMA synchronous=FULL')
            self.db.execute('CREATE TABLE predictions (sample_id TEXT NOT NULL UNIQUE, source_row INTEGER PRIMARY KEY, entity_id TEXT NOT NULL, decision_at TEXT NOT NULL, target_at TEXT NOT NULL, feature_available_at TEXT NOT NULL, label_mature_at TEXT NOT NULL, actual REAL NOT NULL, prediction REAL NOT NULL, residual REAL NOT NULL, baseline_prediction REAL NOT NULL, decision_us INTEGER NOT NULL, month TEXT NOT NULL, partition INTEGER NOT NULL)')
            _write(self.stage/'model.json',self.model)
            # A pre-upgrade published asset can be replayed byte-for-byte.
            existing=json.loads((self.dest/'manifest.json').read_text(encoding='utf-8')) if self.dest.exists() else None
            if existing is None or 'drift_reference_sha256' in existing:
                from .forecast_monitoring import build_training_reference,freeze_profile
                profile,membership=build_training_reference(self.service,self.model['project_id'],self.model,self.req,self.dev,self.progress)
                path=self.stage/'drift-reference.json';_write(path,freeze_profile(profile,membership,self.model));path.chmod(0o600);self.reference_sha=hash_file(path)
            return self
        except BaseException:
            self.__exit__();raise

    def __exit__(self,*_):
        if self.db:self.db.close();self.db=None
        shutil.rmtree(self.stage,ignore_errors=True)

    def capture(self,number,records):
        if self.pending is not None:raise FoundationError('Unconsumed result rows')
        self.pending=(number,records)

    def add(self,y,pred,base):
        if self.pending is None:raise FoundationError('Missing result identities')
        number,records=self.pending;self.pending=None
        if len(records)!=len(y) or len(y)!=len(pred) or len(y)!=len(base):raise FoundationError('Prediction membership mismatch')
        from .partition_training import tick
        data=[];indexed=[]
        for row,actual,estimate,baseline in zip(records,y,pred,base):
            a,p,b=map(float,(actual,estimate,baseline));r=p-a
            if not all(math.isfinite(v) for v in (a,p,b,r,r*r,(b-a)**2)):raise FoundationError('Non-finite prediction result')
            item=tuple(row[k] for k in META);data.append((item[0],int(item[1]),*item[2:],a,p,r,b))
            dt=parse_time(row['decision_at'],None,name='result decision clock');indexed.append((*data[-1],tick(dt),dt.strftime('%Y-%m'),number))
            self.member.update((row['sample_id']+'\n').encode())
        path=self.stage/f'{number:05}.csv'
        with path.open('w',newline='',encoding='utf-8') as out:
            writer=csv.writer(out);writer.writerow(FIELDS);writer.writerows(data);out.flush();os.fsync(out.fileno())
        self.db.executemany('INSERT INTO predictions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',indexed);self.db.commit()
        self.rows+=len(data);self.bytes+=path.stat().st_size
        if self.bytes+(self.stage/'index.sqlite').stat().st_size>MAX_BYTES:raise FoundationError('Prediction result exceeds 1 GiB budget')
        self.parts.append({'partition':number,'rows':len(data),'sha256':hash_file(path),'bytes':path.stat().st_size,'first_source_row':data[0][1],'last_source_row':data[-1][1]})

    def finish(self,result):
        if self.pending is not None or self.rows!=result['final']['rows'] or self.member.hexdigest()!=result['final_membership_sha256']:raise FoundationError('Prediction result membership differs from frozen evaluation')
        self.db.execute('CREATE INDEX ix_entity_time ON predictions(entity_id,decision_us)');self.db.execute('CREATE INDEX ix_time ON predictions(decision_us)');self.db.commit();self.db.close();self.db=None
        if self.bytes+(self.stage/'index.sqlite').stat().st_size>MAX_BYTES:raise FoundationError('Prediction result exceeds 1 GiB budget')
        report=self.stage/'report.md'
        with report.open('w',encoding='utf-8') as f:
            f.write('# Frozen regression evaluation\n\n')
            f.write('Scope: internal chronological holdout, not production approval. Residual = prediction - actual.\n\n')
            f.write('Job: `'+self.model['job_id']+'`\n\nFeature manifest: `'+self.model['feature_manifest_sha256']+'`\n\nDevelopment: `'+self.model['development_sha256']+'`\n\n')
            f.write('| Metric | Frozen model | Mean baseline |\n|---|---:|---:|\n')
            for name in ('rows','mae','rmse','wape','r2'):
                f.write(f"| {name} | {result['final'][name]} | {result['mean_baseline'][name]} |\n")
            if 'rolling_validation' in self.validation_evidence:
                r=self.validation_evidence['rolling_validation'];f.write('\n## Rolling development validation\n\n')
                f.write('Model policy chosen by pooled validation MAE over disjoint chronological windows; main fitted model frozen without main validation refit.\n\n')
                f.write('| Candidate policy | Pooled MAE | Worst fold MAE | Validation rows |\n|---|---:|---:|---:|\n')
                for c in r['comparison']:
                    f.write(f"| {c['id']} | {c['pooled_mae']} | {c['worst_fold_mae']} | {c['validation_rows']} |\n")
                f.write('\nSelected policy: `'+r['selected_id']+'`\n')
            if 'entity_validation' in self.validation_evidence:
                g=self.validation_evidence['entity_validation'];f.write('\n## Independent entity diagnostic\n\n')
                f.write(f"Held-out entities: {len(g['entities'])}. Seen-only selection policy: `{g['selected_policy']}`. Seen validation MAE {g['selection_validation']['mae']}; heldout MAE {g['validation']['mae']} over {g['validation']['rows']} rows; mean baseline MAE {g['mean_baseline']['mae']}.\n\n")
                f.write('This diagnostic does not select the main model. Prepared features may contain known history or cross-entity sources; not a cold-start test.\n')
            if 'statistical_evidence' in self.validation_evidence:
                e=self.validation_evidence['statistical_evidence'];f.write(f"\n## Statistical evidence\n\nTraining sample {e['sample_rows']} rows, {e['test_family_size']} nominal tests with within-fold Holm adjustment. Nominal IID p-values are exploratory under time/entity dependence; no significance gate. Full evidence is in the signed development receipt.\n")
            f.write('\nFeatures, preprocessing and numeric state: `model.json`. Row-level data and checksums: `manifest.json`.\n')
            f.flush();os.fsync(f.fileno())
        d={'format':FORMAT,'job_id':self.model['job_id'],'project_id':self.model['project_id'],'asset_id':self.model['asset_id'],
           'feature_manifest_sha256':self.model['feature_manifest_sha256'],'development_sha256':self.model['development_sha256'],
           'rows':self.rows,'columns':list(FIELDS),'membership_sha256':self.member.hexdigest(),'model_sha256':hash_file(self.stage/'model.json'),
           'index_sha256':hash_file(self.stage/'index.sqlite'),'report_sha256':hash_file(report),'parts':self.parts,'evaluation':result,'production_eligible':False,'residual_definition':'prediction - actual'}
        if self.reference_sha is not None:d['drift_reference_sha256']=self.reference_sha
        d['manifest_sha256']=content_sha(d);_write(self.stage/'manifest.json',d)
        if self.dest.exists():
            # Crash after publication but before DB receipt: exact replay only.
            if _verify(self.dest,d['manifest_sha256'],True)!=d:raise FoundationError('Existing result differs from frozen replay')
        else:os.replace(self.stage,self.dest)
        return {'format':FORMAT,'manifest_sha256':d['manifest_sha256'],'rows':self.rows,'partition_count':len(self.parts)}


def _checked(path,digest):
    try:
        if hash_file(path)!=digest:raise FoundationError('Prediction result file checksum mismatch')
    except OSError as exc:raise FoundationError('Prediction result file missing') from exc


def _verify(folder,sha,full=False):
    try:
        d=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
        if d['format']!=FORMAT or d['manifest_sha256']!=sha or content_sha({k:v for k,v in d.items() if k!='manifest_sha256'})!=sha:raise FoundationError('Prediction result manifest checksum mismatch')
        if full:
            _checked(folder/'model.json',d['model_sha256']);_checked(folder/'index.sqlite',d['index_sha256']);_checked(folder/'report.md',d['report_sha256'])
            if 'drift_reference_sha256' in d:_checked(folder/'drift-reference.json',d['drift_reference_sha256'])
            for p in d['parts']:_checked(folder/f"{p['partition']:05}.csv",p['sha256'])
        return d
    except (OSError,KeyError,TypeError,ValueError) as exc:
        if isinstance(exc,FoundationError):raise
        raise FoundationError('Prediction result manifest unreadable') from exc


def _load(service,pid,jid,full=False):
    from .partition_training import PartitionTraining
    q=PartitionTraining(service);row=q._row(pid,jid,q._actor(pid,write=False))
    if row['status']!='completed':raise FoundationError('Final result has not been committed')
    result=q._document(row,'result');ref=result.get('prediction_asset')
    if not ref:raise KeyError('Legacy completed job has no row-level result; no holdout replay authorized')
    folder=_root(service,pid)/jid;d=_verify(folder,ref['manifest_sha256'],full)
    if d['job_id']!=jid or d['project_id']!=pid or d['development_sha256']!=row['development_sha256'] or d['evaluation']!={k:v for k,v in result.items() if k!='prediction_asset'}:raise FoundationError('Prediction result job receipt mismatch')
    return folder,d


def manifest(service,pid,jid):return _load(service,pid,jid,True)[1]


def download(service,pid,jid,kind,number=0):
    folder,d=_load(service,pid,jid)
    if kind=='model':path=folder/'model.json';sha=d['model_sha256']
    elif kind=='report':path=folder/'report.md';sha=d['report_sha256']
    elif kind=='data':
        p=next((p for p in d['parts'] if p['partition']==number),None)
        if p is None:raise KeyError('Prediction partition not found')
        path=folder/f'{number:05}.csv';sha=p['sha256']
    else:raise KeyError('Unknown result download')
    try:raw=path.read_bytes()
    except OSError as exc:raise FoundationError('Prediction result file missing') from exc
    if hashlib.sha256(raw).hexdigest()!=sha:raise FoundationError('Prediction result file checksum mismatch')
    return raw


def query(service,pid,jid,entity='',start='',end='',offset=0,limit=50,group='entity',group_offset=0):
    from .partition_training import tick
    if not (0<=offset<=1_000_000 and 1<=limit<=200 and 0<=group_offset<=1_000_000) or group not in ('entity','month') or len(entity)>1024:raise FoundationError('Invalid result query bounds')
    conditions=[];args=[]
    if entity:conditions.append('entity_id=?');args.append(entity)
    if start:conditions.append('decision_us>=?');args.append(tick(start))
    if end:conditions.append('decision_us<?');args.append(tick(end))
    if start and end and tick(start)>=tick(end):raise FoundationError('Invalid decision time range')
    where=' WHERE '+' AND '.join(conditions) if conditions else ''
    folder,d=_load(service,pid,jid);path=folder/'index.sqlite';_checked(path,d['index_sha256'])
    db=sqlite3.connect(path.resolve().as_uri()+'?mode=ro&immutable=1',uri=True);db.row_factory=sqlite3.Row
    agg='COUNT(*) AS rows, AVG(ABS(residual)) AS mae, AVG(residual*residual) AS mse, SUM(ABS(residual)) AS ae, SUM(ABS(actual)) AS denominator, AVG(residual) AS bias, AVG(ABS(baseline_prediction-actual)) AS baseline_mae, AVG(actual) AS mean_actual, AVG(prediction) AS mean_prediction'
    def metrics(row):
        out=dict(row);mse=out.pop('mse');den=out.pop('denominator');ae=out.pop('ae');out['rmse']=math.sqrt(mse) if mse is not None else None;out['wape']=ae/den if den else None
        if any(isinstance(v,float) and not math.isfinite(v) for v in out.values()):raise FoundationError('Non-finite filtered metrics')
        return out
    try:
        summary=metrics(db.execute('SELECT '+agg+' FROM predictions'+where,args).fetchone())
        rows=[dict(r) for r in db.execute('SELECT '+','.join(FIELDS)+' FROM predictions'+where+' ORDER BY decision_us,source_row LIMIT ? OFFSET ?',(*args,limit,offset))]
        key='entity_id' if group=='entity' else 'month'
        groups=[metrics(r) for r in db.execute('SELECT '+key+' AS name,'+agg+' FROM predictions'+where+' GROUP BY '+key+' ORDER BY '+key+' LIMIT 50 OFFSET ?',(*args,group_offset))]
        total_groups=db.execute('SELECT COUNT(DISTINCT '+key+') FROM predictions'+where,args).fetchone()[0]
        lo,hi=db.execute('SELECT MIN(residual),MAX(residual) FROM predictions'+where,args).fetchone();hist=[]
        if lo is not None:
            width=(hi-lo)/20
            if width==0:hist=[{'lower':lo,'upper':hi,'rows':summary['rows']}]
            else:
                counts=dict(db.execute('SELECT MIN(19,MAX(0,CAST((residual-?)/? AS INTEGER))) AS bin,COUNT(*) FROM predictions'+where+' GROUP BY bin',(lo,width,*args)))
                hist=[{'lower':lo+i*width,'upper':hi if i==19 else lo+(i+1)*width,'rows':counts.get(i,0)} for i in range(20)]
    finally:db.close()
    return {'manifest_sha256':d['manifest_sha256'],'summary':summary,'items':rows,'offset':offset,'limit':limit,'group':group,'groups':groups,'group_offset':group_offset,'total_groups':total_groups,'histogram':hist,'time_zone':'UTC','scope':'frozen final holdout; filtered summaries do not reopen selection'}


def lineage(service,pid,jid,sample_id):
    """Reopen the exact original feature lineage for one signed final sample."""
    from . import partitioned_views as pv
    if not 1<=len(sample_id)<=256:raise FoundationError('Invalid sample identifier')
    folder,d=_load(service,pid,jid);path=folder/'index.sqlite';_checked(path,d['index_sha256'])
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
        row=db.execute('SELECT source_row,partition FROM predictions WHERE sample_id=?',(sample_id,)).fetchone()
    if row is None:raise KeyError('Final sample not found')
    source_row,number=row
    _,source=pv._manifest(service,pid,d['asset_id'])
    if source['manifest_sha256']!=d['feature_manifest_sha256']:raise FoundationError('Original feature manifest changed')
    raw=pv.part(service,pid,d['asset_id'],number,'lineage');matches=[r for r in json.loads(raw) if r['sample_id']==sample_id]
    if len(matches)!=1:raise FoundationError('Original feature lineage membership mismatch')
    return {'sample_id':sample_id,'source_row':source_row,'partition':number,'feature_asset_id':d['asset_id'],'feature_manifest_sha256':d['feature_manifest_sha256'],'prediction_manifest_sha256':d['manifest_sha256'],'lineage':matches[0]}
