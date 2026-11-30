"""Project-scoped model and result receipts. JSON numeric Ridge, no pickle.

Only server-computed documents enter the registry. Existing model tasks and
feature studies retain their original stores/authorization. A shared row shape
is exposed by read adapters, not a second copy of their training data.
"""
from __future__ import annotations
import csv
import io
import json
import math
from pydantic import Field
from .contracts import Strict, FoundationError, content_sha
from .service import json_text, utcnow, hash_file
from .standardization_jobs import StandardizationJobs
from .sequence_forecast import SequenceRequest, run
from .temporal import parse_time
from .feature_studies import FeatureStudies

MAX_BYTES=32*1024*1024
MAX_RESULTS=500
FORMAT='model-results-v1'
ROW_FIELDS=('scope','prediction_kind','model','variant','fold','sample_id','entity','decision_at','event_at','target_at','horizon','actual','prediction','source_row','source_row_sha256','unit')

class FreezeRidge(Strict):
    request: SequenceRequest
    confirm: bool=False

class PredictFrozen(Strict):
    asset_id: str=Field(min_length=1,max_length=150)
    version_id: str=Field(min_length=1,max_length=150)
    request: SequenceRequest


def _verified(doc,key):
    if doc.get(key)!=content_sha({k:v for k,v in doc.items() if k!=key}):
        raise FoundationError('Result or model checksum mismatch')
    return doc[key]


def _source(service,pid,aid,vid,sig):
    sem,src,_=service.semantic(pid,aid,vid,sig)
    sha=src['version']['data_sha256']
    if hash_file(src['path'])!=sha:raise FoundationError('Source bytes changed')
    return sem,{'asset_id':aid,'version_id':vid,'semantic_sha256':sig,'source_sha256':sha}


def _semantic_identity(sem):
    # Strict compatibility: only the version ID and review note may change.
    return content_sha(sem.model_dump(mode='json',exclude={'version_id','review_note'}))


def _config(req):
    # Only observation origin, semantic revision and source
    # versions may change at prediction. Input order and scope stay frozen.
    d=req.model_dump(mode='json',exclude={'semantic_sha256','origins'})
    if d['future']:
        for key in ('version_id','semantic_sha256'):d['future'].pop(key)
    d['horizons']=sorted(d['horizons'])
    return d


def _prediction_row(item,*,scope,model,prediction_kind='numeric_forecast',variant=None,fold=None,sample=None,entity=None,decision=None,event=None,target=None,horizon=None,source_row=None,source_row_sha256=None,unit=None):
    actual=item.get('actual');prediction=item.get('prediction')
    actual=float(actual) if actual not in (None,'') else None;prediction=float(prediction)
    if not math.isfinite(prediction) or actual is not None and not math.isfinite(actual):raise FoundationError('Nonfinite prediction row')
    # AP/classification scores are probabilities; error is meaningful
    # only for regression. Preserve scope and original evidence link.
    return dict(scope=scope,prediction_kind=prediction_kind,model=model,variant=variant,fold=fold,sample_id=sample,entity=entity,decision_at=decision,event_at=event,target_at=target,horizon=horizon,actual=actual,prediction=prediction,source_row=source_row,source_row_sha256=source_row_sha256,unit=unit)


def _sequence_rows(kind, document, variant=None):
    """Normalize rows from a result already verified by ModelAssets.result.

    Private helper shared by paginated reads and one-request slice collection.
    No trust decision is delegated to the caller of the HTTP API.
    """
    runs=[(None,document)] if kind=='sequence' else [(v['id'],v['result']) for v in document['runs'] if v['status']=='computed']
    for name,r in runs:
        if variant is not None and name!=variant:continue
        for i,x in enumerate(r['forecasts']):
            yield _prediction_row(x,scope=r.get('evaluation_scope') or ('frozen_inference' if r.get('model_id') else r['mode']),model=x['model'],variant=name,sample=str(i),entity=x['entity'],decision=x['decision_at'],target=x['target_at'],horizon=x['horizon'],source_row=x.get('actual_source_row'),unit=r['unit'])


class ModelAssets:
    def __init__(self,service,bridge=None,*,unified_runs=None):
        self.service,self.catalog,self.bridge=service,service.catalog,bridge
        self.unified_runs=unified_runs
        self.auth=StandardizationJobs(service)
        with self.catalog._lock,self.catalog._db() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS df_model_artifacts(
              project_id TEXT NOT NULL,model_id TEXT NOT NULL,document TEXT NOT NULL,
              created_at TEXT NOT NULL,PRIMARY KEY(project_id,model_id));
            CREATE TABLE IF NOT EXISTS df_model_results(
              project_id TEXT NOT NULL,result_id TEXT NOT NULL,kind TEXT NOT NULL,
              document TEXT NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(project_id,result_id));''')

    def _insert(self,db,pid,table,key,identity,doc,kind=None):
        payload=json_text(doc)
        if len(payload.encode('utf-8'))>MAX_BYTES:raise FoundationError('Receipt exceeds 32 MiB storage limit')
        old=db.execute(f'SELECT document FROM {table} WHERE project_id=? AND {key}=?',(pid,identity)).fetchone()
        if old:
            if old['document']!=payload:raise FoundationError('Immutable receipt conflict')
            return
        count,total=db.execute(f'SELECT COUNT(*),COALESCE(SUM(length(CAST(document AS BLOB))),0) FROM {table} WHERE project_id=?',(pid,)).fetchone()
        if count>=MAX_RESULTS or total+len(payload.encode('utf-8'))>256*1024*1024:raise FoundationError('Project receipt storage limit reached; no automatic deletion')
        if kind is None:db.execute(f'INSERT INTO {table} VALUES(?,?,?,?)',(pid,identity,payload,utcnow()))
        else:db.execute(f'INSERT INTO {table} VALUES(?,?,?,?,?)',(pid,identity,kind,payload,utcnow()))

    def _store(self,pid,table,key,identity,doc,kind=None):
        self.auth._actor(pid)
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            self._insert(db,pid,table,key,identity,doc,kind)

    def _get(self,pid,table,key,identity):
        self.auth._actor(pid,write=False)
        with self.catalog._db() as db:
            row=db.execute(f'SELECT * FROM {table} WHERE project_id=? AND {key}=?',(pid,identity)).fetchone()
        if row is None:raise KeyError('Project model/result not found')
        return dict(row),json.loads(row['document'])

    def _check_source(self,pid,ref):
        sem,actual=_source(self.service,pid,ref['asset_id'],ref['version_id'],ref['semantic_sha256'])
        if any(actual[k]!=ref[k] for k in actual):raise FoundationError('Frozen source changed')
        return sem

    def _verify_sequence(self,pid,r):
        _verified(r,'result_sha256')
        self._check_source(pid,r)
        if r['future_source']:self._check_source(pid,r['future_source'])
        if r.get('model_id'):self.model(pid,r['model_id'])

    def validate_result(self,pid,kind,doc):
        if kind=='sequence':
            self._verify_sequence(pid,doc);identity=doc['result_sha256']
        elif kind=='comparison':
            identity=_verified(doc,'comparison_sha256')
            for item in doc['runs']:
                if item['status']=='computed':self._verify_sequence(pid,item['result'])
            # Check source even when all candidates failed.
            p=doc['plan']['plan_identity']
            self._check_source(pid,dict(asset_id=p['asset_id'],version_id=p['version_id'],semantic_sha256=p['request']['template']['semantic_sha256'],source_sha256=p['source_sha256']))
            if p['external_identity']:self._check_source(pid,p['external_identity'])
        else:raise FoundationError('Unsupported result kind')
        return identity

    def save_result(self,pid,kind,doc):
        identity=self.validate_result(pid,kind,doc)
        self._store(pid,'df_model_results','result_id',identity,doc,kind)
        return identity

    def result(self,pid,identity):
        row,doc=self._get(pid,'df_model_results','result_id',identity)
        # Reverify all underlying pinned sources before exposing records.
        if row['kind']=='sequence':self._verify_sequence(pid,doc);sig=doc['result_sha256']
        elif row['kind']=='comparison':
            sig=_verified(doc,'comparison_sha256')
            p=doc['plan']['plan_identity']
            self._check_source(pid,dict(asset_id=p['asset_id'],version_id=p['version_id'],semantic_sha256=p['request']['template']['semantic_sha256'],source_sha256=p['source_sha256']))
            if p['external_identity']:self._check_source(pid,p['external_identity'])
            for item in doc['runs']:
                if item['status']=='computed':self._verify_sequence(pid,item['result'])
        else:raise FoundationError('Unknown stored result kind')
        if identity!=sig:raise FoundationError('Stored result identity mismatch')
        return {'result_id':identity,'kind':row['kind'],'created_at':row['created_at'],'document':doc}

    def fit(self,pid,aid,vid,submission):
        self.auth._actor(pid)
        q=submission.request
        if not submission.confirm:raise FoundationError('Explicit model freeze confirmation required')
        sem,source=_source(self.service,pid,aid,vid,q.semantic_sha256)
        future=None
        if q.future:
            es,future=_source(self.service,pid,q.future.asset_id,q.future.version_id,q.future.semantic_sha256)
            future['semantic_identity']=_semantic_identity(es)
        state=[];result=run(self.service,pid,aid,vid,q,capture_fit=state)
        if len(state)!=1:raise FoundationError('One fitted Ridge state required')
        if result['source_sha256']!=source['source_sha256'] or (future and result['future_source']['source_sha256']!=future['source_sha256']):raise FoundationError('Source changed during fit')
        source['semantic_identity']=_semantic_identity(sem)
        from .sequence_forecast import ENGINE
        import scipy
        doc={'engine':ENGINE,'scipy_version':scipy.__version__,'format':'frozen-sequence-ridge-v1','model':'multioutput_ridge','source':source,'future':future,'configuration':_config(q),'fit_request':q.model_dump(mode='json'),'state':state[0],'backend':result['backend'],'training_result_sha256':result['result_sha256'],'scope':'fitted_candidate_not_final_validated'}
        identity=content_sha(doc);doc['model_id']=identity
        self._verify_sequence(pid,result)
        # Both the fitted state and its training result commit in one SQLite transaction.
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            self._insert(db,pid,'df_model_results','result_id',result['result_sha256'],result,'sequence')
            self._insert(db,pid,'df_model_artifacts','model_id',identity,doc)
        return {'model_id':identity,'model':doc,'result_id':result['result_sha256'],'result':result}

    def model(self,pid,identity):
        _,doc=self._get(pid,'df_model_artifacts','model_id',identity)
        if _verified(doc,'model_id')!=identity or doc['format']!='frozen-sequence-ridge-v1':raise FoundationError('Frozen model identity or format mismatch')
        self._check_source(pid,doc['source'])
        if doc['future']:self._check_source(pid,doc['future'])
        _,training=self._get(pid,'df_model_results','result_id',doc['training_result_sha256'])
        if (_verified(training,'result_sha256')!=doc['training_result_sha256'] or training.get('model_id') or
                training['fits']!=[doc['state']['fit']] or training['request']!=doc['fit_request'] or
                training['source_sha256']!=doc['source']['source_sha256']):
            raise FoundationError('Frozen model training receipt mismatch')
        return doc

    def _predict_document(self,pid,identity,submission,*,validation=False):
        self.auth._actor(pid)
        doc=self.model(pid,identity);q=submission.request
        from .sequence_forecast import ENGINE
        import scipy
        if doc['engine']!=ENGINE or (q.spectral_features and doc['scipy_version']!=scipy.__version__):raise FoundationError('Frozen feature engine changed; revalidate or train a new model')
        config=_config(q)
        if validation:config.update(mode='future_inference',evaluation_as_of=None,confirm_development_only=False)
        if config!=doc['configuration']:raise FoundationError('Frozen input contract differs from prediction request')
        sem,source=_source(self.service,pid,submission.asset_id,submission.version_id,q.semantic_sha256)
        if submission.asset_id!=doc['source']['asset_id'] or _semantic_identity(sem)!=doc['source']['semantic_identity']:
            raise FoundationError('Prediction source or reviewed semantics incompatible with frozen model')
        # A later origin may use a new compatible immutable version, but not
        # retroactively use weights trained at a later decision time.
        if parse_time(q.origins[0],sem.time_zone,name='prediction origin')<parse_time(doc['state']['fit']['origin_at'],sem.time_zone,name='fit origin'):
            raise FoundationError('Prediction origin precedes model training origin')
        if validation:
            if q.mode!='development_backtest' or len(q.origins)<2 or parse_time(q.origins[0],sem.time_zone,name='validation origin')<=parse_time(doc['state']['fit']['origin_at'],sem.time_zone,name='fit origin'):
                raise FoundationError('Frozen validation needs at least two strictly later origins')
        elif q.mode!='future_inference':raise FoundationError('Frozen inference requires future inference request')
        if q.future:
            es,ext=_source(self.service,pid,q.future.asset_id,q.future.version_id,q.future.semantic_sha256)
            if _semantic_identity(es)!=doc['future']['semantic_identity']:raise FoundationError('Future source reviewed semantics incompatible')
        r=run(self.service,pid,submission.asset_id,submission.version_id,q,frozen=doc['state'],frozen_evaluation=validation)
        if r['source_sha256']!=source['source_sha256'] or q.future and r['future_source']['source_sha256']!=ext['source_sha256']:raise FoundationError('Prediction source changed during execution')
        r.pop('result_sha256');r['model_id']=identity;r['result_sha256']=content_sha(r)
        return r

    def predict(self,pid,identity,submission):
        r=self._predict_document(pid,identity,submission)
        self.save_result(pid,'sequence',r)
        return {'model_id':identity,'result_id':r['result_sha256'],'result':r}

    def list(self,pid,offset=0,limit=50):
        self.auth._actor(pid,write=False)
        if not 0<=offset<=MAX_RESULTS or not 1<=limit<=100:raise FoundationError('Invalid registry pagination')
        with self.catalog._db() as db:
            models=[dict(r) for r in db.execute('SELECT model_id,created_at FROM df_model_artifacts WHERE project_id=? ORDER BY created_at DESC,model_id LIMIT ? OFFSET ?',(pid,limit,offset))]
            results=[dict(r) for r in db.execute('SELECT result_id,kind,created_at FROM df_model_results WHERE project_id=? ORDER BY created_at DESC,result_id LIMIT ? OFFSET ?',(pid,limit,offset))]
        return {'format':FORMAT,'offset':offset,'limit':limit,'models':models,'results':results,'notice':'Registry index only; individual reads verify checksums and pinned sources.'}

    def rows(self,pid,kind,reference,offset=0,limit=100,variant=None,fold=None,expected_evidence_sha256=None):
        self.auth._actor(pid,write=False)
        if not 0<=offset<=2000000 or not 1<=limit<=200:raise FoundationError('Invalid result page')
        if kind in ('sequence','comparison'):
            stored=self.result(pid,reference)
            if stored['kind']!=kind:raise FoundationError('Result kind mismatch')
            items=list(_sequence_rows(kind,stored['document'],variant))
            total=len(items);items=items[offset:offset+limit];sig=reference
        elif kind in ('study_development','study_final'):
            studies=FeatureStudies(self.service);d=studies.get(pid,reference)
            if kind=='study_development':
                if not variant or fold is None:raise FoundationError('Choose study variant and fold')
                r=studies.evidence(pid,reference,variant,fold,offset,limit);sig=r['prediction_sha256'];total=r['total'];source=r['items']
                model=r.get('model',d['plan']['request']['model'])
            else:
                final=d.get('final')
                if not final:raise KeyError('No final study evaluation')
                source=final['predictions'];sig=final['predictions_sha256']
                if content_sha(source)!=sig:raise FoundationError('Final predictions checksum mismatch')
                total=len(source);source=source[offset:offset+limit];model=final['model'];variant=final['winner'];fold=None
            pk='positive_class_probability' if d['plan']['request']['task_kind']=='tabular_classification' else 'numeric_forecast'
            items=[_prediction_row(x,scope=kind,model=model,prediction_kind=pk,variant=variant,fold=fold,sample=x['sample_id']) for x in source]
        elif kind=='tabular':
            if self.bridge is None or self.unified_runs is None:raise FoundationError('Tabular model service not configured')
            from timepilot.model_task_spec import CLASSIFICATION_KINDS
            spec=self.bridge.tasks.get(pid,reference)['spec']
            pk='positive_class_probability' if spec['task_kind'] in CLASSIFICATION_KINDS else 'numeric_forecast'
            r=self.unified_runs.prediction_rows(pid,reference,model=variant,fold=fold,offset=offset,limit=limit)
            a=r['asset'];sig=a['manifest_sha256'];total=a['rows'] if variant is None and fold is None else None
            items=[_prediction_row(x,scope='tabular_validation',model=x['model'],prediction_kind=pk,fold=int(x['fold']),sample=str(x['__tp_rowid']),entity=x.get('series_id'),decision=x.get('decision_time_utc'),event=x.get('event_time_utc'),target=x.get('event_time_utc') if spec['task_kind']=='continuous_forecast' else None,source_row=x.get('source_row_index'),source_row_sha256=x.get('source_row_sha256')) for x in r['items']]
            if expected_evidence_sha256 is not None and expected_evidence_sha256!=sig:raise FoundationError('Result evidence changed between pages')
            return dict(format=FORMAT,kind=kind,reference=reference,evidence_sha256=sig,offset=offset,limit=limit,total=total,items=items,next_offset=r.get('next_offset'))
        else:raise FoundationError('Unknown model result kind')
        if expected_evidence_sha256 is not None and expected_evidence_sha256!=sig:raise FoundationError('Result evidence changed between pages')
        return dict(format=FORMAT,kind=kind,reference=reference,evidence_sha256=sig,offset=offset,limit=limit,total=total,items=items,next_offset=offset+len(items) if offset+len(items)<total else None)

    def csv(self,pid,identity):
        doc=self.result(pid,identity);out=io.StringIO(newline='');offset=0;writer=csv.DictWriter(out,fieldnames=ROW_FIELDS);writer.writeheader()
        while offset is not None:
            page=self.rows(pid,doc['kind'],identity,offset,200)
            for item in page['items']:
                # Protect spreadsheet opening: raw identities remain available in JSON.
                safe={k:("'"+v if isinstance(v,str) and v.lstrip().startswith(('=','+','-','@')) else v) for k,v in item.items()}
                writer.writerow(safe)
            offset=page['next_offset']
        return out.getvalue()
