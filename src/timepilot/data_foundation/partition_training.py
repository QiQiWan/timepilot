"""Bounded-memory numeric temporal regression on immutable partition assets.

Development fits only pre-boundary mature labels. Final labels are not parsed
or scored until a separately approved frozen development receipt is queued.
The project-wide claim is invariant to partition size and ordinary max_rows.
This is a research regression lane, not an externally blinded evaluation or
production deployment interface.
"""
from __future__ import annotations
import csv
import hashlib
import io
import json
import logging
import math
from pathlib import Path
from typing import Literal
from pydantic import Field, model_validator
from .contracts import Strict, FoundationError, content_sha
from .partitioned_views import _manifest, _source_check, _state, _part_check
from .service import json_text, utcnow
from .standardization_jobs import StandardizationJobs, MAX_ATTEMPTS
from .temporal import parse_time
from .partition_source_index import micros

LOG = logging.getLogger(__name__)
RESERVED = {'sample_id','source_row','entity_id','decision_at','target_at','target','label_mature_at','feature_available_at'}
MAX_PART_BYTES = 128 * 1024 * 1024


def tick(value):
    return micros(parse_time(value, None, name='training clock'))


def candidate_budget(mode,strategy,alpha_count,rolling_count,entity_diagnostic):
    """Upper bound on development candidate/validation pairs; heldout/final scores separate."""
    count=alpha_count if mode=='ridge' else (4*alpha_count+6 if strategy=='multi_strategy' else 2*alpha_count+3)
    return count*(1+rolling_count+int(bool(entity_diagnostic)))


class PartitionTrainRequest(Strict):
    manifest_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    features: list[str] = Field(min_length=1,max_length=32)
    train_before: str = Field(min_length=10,max_length=80)
    final_from: str = Field(min_length=10,max_length=80)
    alphas: list[float] = Field(default_factory=lambda: [0.0001,0.01,1.0],min_length=1,max_length=4)
    mode: Literal['ridge', 'auto'] = 'ridge'
    feature_strategy: Literal['pearson', 'multi_strategy'] = 'pearson'
    rolling_starts: list[str] = Field(default_factory=list,max_length=3)
    holdout_entities: list[str] = Field(default_factory=list,max_length=64)
    max_candidate_evaluations: int|None = Field(default=None,ge=1,le=110)
    confirm: bool = False

    @model_validator(mode='after')
    def check(self):
        if len(set(self.features)) != len(self.features) or any(x in RESERVED or not x or len(x)>256 for x in self.features):
            raise ValueError('Choose unique predictor columns only')
        if not tick(self.train_before) < tick(self.final_from):
            raise ValueError('Training boundary must precede final boundary')
        if len(set(self.alphas)) != len(self.alphas) or any(not math.isfinite(a) or not 1e-10 <= a <= 1e6 for a in self.alphas):
            raise ValueError('Choose unique finite positive ridge penalties')
        starts=[tick(x) for x in self.rolling_starts if 10<=len(x)<=80]
        if len(starts)!=len(self.rolling_starts) or starts!=sorted(set(starts)) or any(x>=tick(self.train_before) for x in starts):
            raise ValueError('Rolling starts must be unique, increasing and before the main training boundary')
        if len(set(self.holdout_entities))!=len(self.holdout_entities) or any(not x.strip() or len(x)>256 for x in self.holdout_entities):
            raise ValueError('Choose unique nonempty entity IDs')
        if self.mode!='auto' and (self.feature_strategy!='pearson' or self.rolling_starts or self.holdout_entities):
            raise ValueError('Advanced feature and evaluation options require auto mode')
        if self.max_candidate_evaluations is not None and candidate_budget(self.mode,self.feature_strategy,len(self.alphas),len(self.rolling_starts),self.holdout_entities)>self.max_candidate_evaluations:
            raise ValueError('Requested development candidates exceed evaluation budget')
        return self


class PartitionTrainFinal(Strict):
    development_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    confirm: bool = False


class PartitionTrainPlan(Strict):
    request: PartitionTrainRequest
    use_llm: bool = False


def preview_plan(service,pid,aid,q,gateway=None):
    # Permission check before asset access or any provider request.
    PartitionTraining(service)._actor(pid)
    _,d,_=_input(service,pid,aid,q.request)
    mode=q.request.mode;source='deterministic';fallback_reason=None
    advanced=q.request.feature_strategy!='pearson' or bool(q.request.rolling_starts or q.request.holdout_entities)
    if q.use_llm and advanced:
        source='fallback';fallback_reason='advanced_options_require_auto'
    elif q.use_llm:
        if gateway is None:
            source='fallback';fallback_reason='gateway_unavailable'
        else:
            try:
                suggestion=gateway.propose_partition_training_mode(rows=d['rows'],feature_count=len(q.request.features),preferred_mode=mode)
                if suggestion not in ('ridge','auto'):raise ValueError('Invalid mode')
                mode=suggestion;source='llm'
            except (ValueError,RuntimeError,TypeError,KeyError,AttributeError):
                source='fallback';fallback_reason='provider_unavailable_or_invalid_response'
    if q.request.max_candidate_evaluations is not None and candidate_budget(mode,q.request.feature_strategy,len(q.request.alphas),len(q.request.rolling_starts),q.request.holdout_entities)>q.request.max_candidate_evaluations:
        mode=q.request.mode;source='fallback';fallback_reason='candidate_budget'
    tools=['verify_asset','fit_ridge','compare_validation'] if mode=='ridge' else ['verify_asset','profile_training','rank_features','fit_full_and_reduced_ridge','fit_incremental_sgd','fit_bounded_tree','compare_validation']
    if q.request.feature_strategy=='multi_strategy':tools+=['exploratory_statistics','compare_mi_and_permutation_subsets']
    if q.request.rolling_starts:tools+=['rolling_validation']
    if q.request.holdout_entities:tools+=['heldout_entity_diagnostic']
    request=q.request.model_copy(update={'mode':mode,'confirm':False}).model_dump(mode='json')
    plan={'request':request,'tool_sequence':tools,'max_candidates':4 if mode=='ridge' else (22 if q.request.feature_strategy=='multi_strategy' else 11),
          'max_development_runs':1+len(q.request.rolling_starts)+bool(q.request.holdout_entities),
          'max_candidate_evaluations':(4 if mode=='ridge' else (22 if q.request.feature_strategy=='multi_strategy' else 11))*(1+len(q.request.rolling_starts)+bool(q.request.holdout_entities)),
          'configured_candidate_evaluation_upper_bound':candidate_budget(mode,q.request.feature_strategy,len(q.request.alphas),len(q.request.rolling_starts),q.request.holdout_entities),
          'human_gated_next_tools':['submit_development','confirm_final'],'source':source,'fallback_reason':fallback_reason,
          'notice':'Advisory only; selected mode runs the registered deterministic executor after explicit submission. No raw rows, field names or time boundaries sent to provider.'}
    if advanced:plan['membership_preview']=preview_split_membership(service,pid,aid,q.request)
    return {'plan':plan,'plan_sha256':content_sha(plan),'writes_performed':0}


def _input(service,pid,aid,req,*,active=True):
    work,d = _manifest(service,pid,aid)
    if active and _state(work,aid)['status'] != 'active':
        raise FoundationError('Restore archived partition asset before training')
    if d['manifest_sha256'] != req.manifest_sha256:
        raise FoundationError('Partition manifest changed')
    spec=d['identity']['request']['specification']
    if spec['anchor_kind'] != 'temporal' or not 20_000 < d['rows'] <= 1_000_000:
        raise FoundationError('Large regression requires 20,001–1,000,000 temporal rows; use ordinary TaskView for smaller assets')
    if not {'decision_at','label_mature_at','target','feature_available_at','source_row','sample_id'}.issubset(d['columns']) or not set(req.features).issubset(d['columns']):
        raise FoundationError('Required temporal columns or predictors absent')
    if tick(req.final_from) >= tick(spec['training_cutoff']):
        raise FoundationError('Final boundary must precede the reviewed label cutoff')
    # Same bundle, source and feature recipe cannot reopen the holdout by
    # repacking partitions or changing selected columns/cutoffs/penalties.
    logical={**d['identity'],'request':{'specification':{k:v for k,v in spec.items() if k not in ('max_rows','confirm')}}}
    return work,d,content_sha(logical)


def split_membership(decision,maturity,train,final):
    return ('train' if maturity<=train else 'embargo_train') if decision<train else (('validation' if maturity<=final else 'embargo_validation') if decision<final else 'final')


def batches(service,pid,aid,req,phase,progress=lambda *a:None,*,row_callback=None,metadata_callback=None,entity_holdout=None,entity_validation_mode='heldout',active=True):
    import numpy as np
    work,d,_ = _input(service,pid,aid,req,active=active)
    _source_check(service,pid,d)
    train,final=tick(req.train_before),tick(req.final_from)
    cutoff=tick(d['identity']['request']['specification']['training_cutoff'])
    last=seen=0
    counts={'train':0,'validation':0,'final':0,'embargo_train':0,'embargo_validation':0}
    if entity_holdout is not None:
        if entity_validation_mode not in ('seen','heldout'):raise FoundationError('Invalid entity validation scope')
        counts.update(excluded_entity_train=0,excluded_entity_validation=0)
    observed_heldout=set()
    membership=hashlib.sha256()
    for p in d['partitions']:
        i=p['partition']; data=work/f'{i:05}.csv'; links=work/f'{i:05}.json'
        if data.stat().st_size > MAX_PART_BYTES or links.stat().st_size > MAX_PART_BYTES:
            raise FoundationError('Partition exceeds 128 MiB per-file training budget')
        _part_check(work,p)
        raw=data.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=p['data_sha256']:
            raise FoundationError('Partition changed during training read')
        reader=csv.DictReader(io.StringIO(raw.decode('utf-8'),newline=''))
        if reader.fieldnames!=d['columns']:
            raise FoundationError('Partition training header mismatch')
        x=[]; y=[]; n=0; records=[]
        for n,row in enumerate(reader,1):
            if None in row or any(v is None for v in row.values()):raise FoundationError('Invalid partition training row')
            pos=int(row['source_row'])
            if not last<pos<=p['last_source_row'] or pos<p['first_source_row'] or not row['sample_id']:
                raise FoundationError('Partition training membership mismatch')
            last=pos
            decision=tick(row['decision_at']); maturity=tick(row['label_mature_at'])
            if maturity>cutoff or not row['feature_available_at'] or tick(row['feature_available_at'])>decision:
                raise FoundationError('Partition training time availability violation')
            if metadata_callback is not None:metadata_callback(row['entity_id'],decision,maturity)
            split=split_membership(decision,maturity,train,final)
            if entity_holdout is not None:
                held=row['entity_id'] in entity_holdout
                if split=='train' and held:split='excluded_entity_train'
                elif split=='validation':
                    if held:observed_heldout.add(row['entity_id'])
                    if held!=(entity_validation_mode=='heldout'):split='excluded_entity_validation'
            counts[split]+=1
            if split!=phase:continue
            try:
                values=[float('nan') if req.mode=='auto' and not row[k].strip() else float(row[k]) for k in req.features]; target=float(row['target'])
            except (TypeError,ValueError) as exc:
                raise FoundationError('Large regression requires complete numeric X and Y in evaluated rows; explicitly prepare missing values first') from exc
            if (not math.isfinite(target) or abs(target)>1e100 or any((not math.isfinite(v) or abs(v)>1e100) and not (req.mode=='auto' and not row[k].strip()) for k,v in zip(req.features,values))):raise FoundationError('Non-finite or out-of-range numeric training value')
            membership.update((row['sample_id']+'\n').encode())
            x.append(values);y.append(target)
            if row_callback is not None:records.append({k:(row.get(k,'') if k=='target_at' else row[k]) for k in ('sample_id','source_row','entity_id','decision_at','target_at','feature_available_at','label_mature_at')})
        if n!=p['row_count']:raise FoundationError('Partition training row count mismatch')
        seen+=n
        if x:
            if row_callback is not None:row_callback(i,records)
            yield np.asarray(x,dtype=np.float64),np.asarray(y,dtype=np.float64),None
        progress(phase,seen,d['rows'])
    if seen!=d['rows']:raise FoundationError('Partition training total mismatch')
    _source_check(service,pid,d)
    if entity_holdout is not None and observed_heldout!=entity_holdout:
        raise FoundationError('Every requested held-out entity must have eligible validation rows')
    yield None,None,{'counts':counts,'membership_sha256':membership.hexdigest(),'rows_scanned':seen,'partition_count':len(d['partitions'])}


def preview_split_membership(service,pid,aid,req):
    """One verified metadata scan for all proposed folds and entity groups.

    This may take seconds on large assets. No numeric feature or target is
    parsed and no model/task/holdout is created. All memberships are counted
    under the same rule as the fitting reader, before a recipe is claimed.
    """
    starts=[*req.rolling_starts,req.train_before]
    ends=starts[1:]+[req.final_from]
    clocks=[(tick(a),tick(b)) for a,b in zip(starts,ends,strict=True)]
    folds=[{k:0 for k in ('train','validation','final','embargo_train','embargo_validation')} for _ in clocks]
    held=set(req.holdout_entities);observed=set();group={'seen_train':0,'excluded_heldout_train':0,'seen_validation':0,'heldout_validation':0}
    def observe(entity,decision,maturity):
        for (a,b),counts in zip(clocks,folds,strict=True):
            counts[split_membership(decision,maturity,a,b)]+=1
        if held:
            phase=split_membership(decision,maturity,*clocks[-1]);is_held=entity in held
            if phase=='train':group['excluded_heldout_train' if is_held else 'seen_train']+=1
            elif phase=='validation':
                group['heldout_validation' if is_held else 'seen_validation']+=1
                if is_held:observed.add(entity)
    for x,y,meta in batches(service,pid,aid,req,'metadata',metadata_callback=observe):
        if x is not None or y is not None:raise FoundationError('Unexpected numeric read during membership preview')
    for i,counts in enumerate(folds,1):
        if min(counts['train'],counts['validation'],counts['final'])<20:
            raise FoundationError(f'Fold {i} requires at least 20 mature training and validation rows and 20 later unscored rows; counts: {counts}')
    if held:
        if observed!=held:raise FoundationError('Every requested held-out entity must have eligible validation rows')
        if min(group['seen_train'],group['seen_validation'],group['heldout_validation'])<20:
            raise FoundationError(f'Entity diagnostic requires at least 20 rows in each seen-train, seen-validation and heldout-validation group; counts: {group}')
    return {'folds':[{'train_before':a,'validation_before':b,'train':c['train'],'validation':c['validation'],'post_validation_unscored':c['final'],'embargo_train':c['embargo_train'],'embargo_validation':c['embargo_validation']} for a,b,c in zip(starts,ends,folds,strict=True)],
            'entity_groups':group if held else None,'rows_scanned':meta['rows_scanned'],'numeric_values_parsed':0}


class Moments:
    def __init__(self):self.n=0;self.mean=None;self.scatter=None
    def add(self,z):
        n=len(z);mean=z.mean(axis=0);centered=z-mean;scatter=centered.T@centered
        if not self.n:self.n=n;self.mean=mean;self.scatter=scatter;return
        delta=mean-self.mean;total=self.n+n
        self.scatter+=scatter+__import__('numpy').outer(delta,delta)*(self.n*n/total)
        self.mean+=delta*(n/total);self.n=total


class Scores:
    def __init__(self):self.n=0;self.a=0.;self.s=0.;self.d=0.;self.mom=Moments()
    def add(self,y,pred):
        import numpy as np
        error=y-pred;self.n+=len(y);self.a+=float(np.abs(error).sum());self.s+=float(error@error);self.d+=float(np.abs(y).sum());self.mom.add(y[:,None])
    def result(self):
        if self.n<20:raise FoundationError('Each train, validation and final set must contain at least 20 eligible rows')
        tss=float(self.mom.scatter[0,0]);d={'rows':self.n,'mae':self.a/self.n,'rmse':math.sqrt(self.s/self.n),'wape':self.a/self.d if self.d else None,'r2':1-self.s/tss if tss>0 else None}
        if any(v is not None and not math.isfinite(v) for v in d.values()):raise FoundationError('Non-finite evaluation metric')
        return d


def develop(service,pid,aid,req,progress=lambda *a:None):
    if req.mode=='auto':
        from .partition_auto_training import develop_auto
        if req.rolling_starts or req.holdout_entities:
            from .partition_validation import develop_validated
            return develop_validated(service,pid,aid,req,progress)
        return develop_auto(service,pid,aid,req,progress)
    import numpy as np
    mom=Moments();train_meta=None
    for x,y,meta in batches(service,pid,aid,req,'train',progress):
        if meta:train_meta=meta;continue
        mom.add(np.column_stack((x,y)))
    counts=train_meta['counts']
    if min(counts[k] for k in ('train','validation','final'))<20 or mom.n!=counts['train']:
        raise FoundationError('Each temporal split requires at least 20 eligible rows')
    cov=mom.scatter/mom.n;scale=np.sqrt(np.maximum(np.diag(cov)[:-1],0));scale=np.where(scale>0,scale,1.)
    gram=cov[:-1,:-1]/np.outer(scale,scale);xy=cov[:-1,-1]/scale
    models=[]
    for a in sorted(req.alphas):
        coef=np.linalg.solve(gram+a*np.eye(len(scale)),xy)/scale
        intercept=float(mom.mean[-1]-mom.mean[:-1]@coef)
        if not np.all(np.isfinite(coef)) or not math.isfinite(intercept):raise FoundationError('Non-finite fitted parameters')
        models.append({'alpha':a,'coef':coef.tolist(),'intercept':intercept})
    scores=[Scores() for _ in models];baseline=Scores();valid_meta=None
    for x,y,meta in batches(service,pid,aid,req,'validation',progress):
        if meta:valid_meta=meta;continue
        baseline.add(y,np.full(len(y),mom.mean[-1]))
        for m,s in zip(models,scores):s.add(y,x@np.asarray(m['coef'])+m['intercept'])
    if valid_meta['counts']!=counts:raise FoundationError('Split membership changed between training passes')
    candidates=[{'model':m,'validation':s.result()} for m,s in zip(models,scores)]
    winner=min(candidates,key=lambda m:(m['validation']['mae'],m['model']['alpha']))
    return {'method':'streamed_centered_ridge_v1','features':req.features,'train_before':req.train_before,'final_from':req.final_from,'membership':counts,'train_membership_sha256':train_meta['membership_sha256'],'validation_membership_sha256':valid_meta['membership_sha256'],'train_mean_y':float(mom.mean[-1]),'train_mean_x':mom.mean[:-1].tolist(),'train_scale_x':scale.tolist(),'candidates':candidates,'validation_mean_baseline':baseline.result(),'winner':winner,'refit':'none; winner trained only on pre-boundary mature labels','final_labels_scored':False,'rows_scanned_per_pass':train_meta['rows_scanned'],'partition_count':train_meta['partition_count'],'missing_policy':'reject selected split if X or Y not finite numeric'}


def evaluate(service,pid,aid,req,development,progress=lambda *a:None,*,sink=None):
    import numpy as np
    if development['features']!=req.features or development['train_before']!=req.train_before or development['final_from']!=req.final_from:raise FoundationError('Frozen development contract differs')
    if development['method']=='streamed_auto_regression_v1':
        from .partition_auto_training import evaluate_auto
        return evaluate_auto(service,pid,aid,req,development,progress,sink=sink)
    m=development['winner']['model'];s=Scores();base=Scores();final_meta=None
    for x,y,meta in batches(service,pid,aid,req,'final',progress,**({'row_callback':sink.capture} if sink is not None else {})):
        if meta:final_meta=meta;continue
        pred=x@np.asarray(m['coef'])+m['intercept'];baseline=np.full(len(y),development['train_mean_y']);s.add(y,pred);base.add(y,baseline)
        if sink is not None:sink.add(y,pred,baseline)
    if final_meta['counts']!=development['membership']:raise FoundationError('Frozen split membership changed')
    return {'method':development['method'],'final':s.result(),'mean_baseline':base.result(),'final_membership_sha256':final_meta['membership_sha256'],'rows_scanned':final_meta['rows_scanned'],'production_eligible':False,'scope':'internal chronological holdout; source labels are not externally blinded'}


class PartitionTraining(StandardizationJobs):
    """One project/recipe claim; explicit final authorization; replay frozen work."""
    def __init__(self,service):
        self.service=service;self.catalog=service.catalog;self.lock=Path(service.root)/'partition-training-worker.lock'
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS df_partition_training(job_id TEXT PRIMARY KEY,project_id TEXT NOT NULL,owner_id TEXT NOT NULL,asset_id TEXT NOT NULL,request TEXT NOT NULL,request_sha256 TEXT NOT NULL,status TEXT NOT NULL,phase TEXT NOT NULL,attempts INTEGER NOT NULL DEFAULT 0,done INTEGER NOT NULL DEFAULT 0,total INTEGER NOT NULL DEFAULT 0,development TEXT,development_sha256 TEXT,result TEXT,result_sha256 TEXT,error TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL)''')

    def _row(self,pid,jid,actor):
        with self.catalog._db() as db:row=db.execute('SELECT * FROM df_partition_training WHERE project_id=? AND job_id=? AND owner_id=?',(pid,jid,actor)).fetchone()
        if not row:raise KeyError('Partition training job not found')
        return dict(row)

    def _public(self,row):
        out={k:row[k] for k in ('job_id','asset_id','status','phase','attempts','done','total','error','updated_at','development_sha256','result_sha256')}
        for k in ('development','result'):
            if row[k] is not None:out[k]=self._document(row,k)
        return out

    def list(self,pid):
        actor=self._actor(pid,write=False)
        with self.catalog._db() as db:rows=db.execute('SELECT * FROM df_partition_training WHERE project_id=? AND owner_id=? ORDER BY updated_at DESC LIMIT 50',(pid,actor)).fetchall()
        return {'items':[self._public(dict(r)) for r in rows]}

    def submit(self,pid,aid,req):
        actor=self._actor(pid)
        if not req.confirm:raise FoundationError('Explicit development confirmation required')
        _,d,jid=_input(self.service,pid,aid,req)
        doc=req.model_dump(mode='json');digest=content_sha(doc);now=utcnow()
        # Avoid an irrevocable recipe claim on invalid *metadata-only* split
        # configurations. Existing claims are handled by the transaction below.
        if req.feature_strategy!='pearson' or req.rolling_starts or req.holdout_entities:
            with self.catalog._db() as db:
                claimed=db.execute('SELECT 1 FROM df_partition_training WHERE job_id=? AND project_id=?',(jid,pid)).fetchone()
            if not claimed:preview_split_membership(self.service,pid,aid,req)
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE');existing=db.execute('SELECT * FROM df_partition_training WHERE job_id=? AND project_id=?',(jid,pid)).fetchone()
            if existing:
                if existing['owner_id']!=actor:raise FoundationError('A project-wide training claim already exists for this feature recipe')
                old=PartitionTrainRequest.model_validate(self._document(existing,'request')).model_dump(mode='json')
                if {k:v for k,v in old.items() if k!='manifest_sha256'}!={k:v for k,v in doc.items() if k!='manifest_sha256'}:raise FoundationError('Training recipe already claimed; holdout cannot be reopened by changing configuration')
                return self._public(dict(existing))
            if db.execute("SELECT COUNT(*) FROM df_partition_training WHERE project_id=? AND status IN ('queued','running','final_queued','final_running')",(pid,)).fetchone()[0]>=10:raise FoundationError('Project training queue is full')
            db.execute("INSERT INTO df_partition_training(job_id,project_id,owner_id,asset_id,request,request_sha256,status,phase,total,created_at,updated_at) VALUES(?,?,?,?,?,?,'queued','queued',?,?,?)",(jid,pid,actor,aid,json_text(doc),digest,d['rows'],now,now))
        return self.get(pid,jid)

    def confirm_final(self,pid,jid,req):
        actor=self._actor(pid)
        if not req.confirm:raise FoundationError('Explicit final confirmation required')
        with self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE');row=db.execute('SELECT * FROM df_partition_training WHERE project_id=? AND job_id=? AND owner_id=?',(pid,jid,actor)).fetchone()
            if not row:raise KeyError('Partition training job not found')
            if row['development_sha256']!=req.development_sha256 or row['development'] is None:raise FoundationError('Development receipt mismatch')
            self._document(row,'development')
            if row['status'] in ('final_queued','final_running','completed','final_failed'):return self._public(dict(row))
            if row['status']!='development_ready':raise FoundationError('Development must be completed first')
            db.execute("UPDATE df_partition_training SET status='final_queued',phase='final_queued',attempts=0,done=0,updated_at=? WHERE job_id=?",(utcnow(),jid))
        return self.get(pid,jid)

    def retry(self,pid,jid):
        actor=self._actor(pid)
        with self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE');row=db.execute('SELECT * FROM df_partition_training WHERE project_id=? AND job_id=? AND owner_id=?',(pid,jid,actor)).fetchone()
            if not row:raise KeyError('Partition training job not found')
            if row['status'] not in ('failed','final_failed') or row['attempts']>=MAX_ATTEMPTS:raise FoundationError('Only failed jobs below the attempt limit may retry')
            state='final_queued' if row['status']=='final_failed' else 'queued'
            db.execute('UPDATE df_partition_training SET status=?,phase=?,done=0,error=NULL,updated_at=? WHERE job_id=?',(state,state,utcnow(),jid))
        return self.get(pid,jid)

    def _work_locked(self):
        with self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE');row=db.execute("SELECT * FROM df_partition_training WHERE status IN ('queued','running','final_queued','final_running') ORDER BY CASE WHEN status IN ('running','final_running') THEN 0 ELSE 1 END,created_at,rowid LIMIT 1").fetchone()
            if not row:return False
            row=dict(row);jid=row['job_id'];final=row['status'].startswith('final');state='final_running' if final else 'running'
            exhausted=row['attempts']>=MAX_ATTEMPTS
            if not exhausted:db.execute('UPDATE df_partition_training SET status=?,phase=?,attempts=attempts+1,done=0,updated_at=? WHERE job_id=?',(state,'verifying',utcnow(),jid))
        def progress(phase,done,total):
            with self.catalog._db() as db:db.execute('UPDATE df_partition_training SET phase=?,done=?,total=?,updated_at=? WHERE job_id=?',(phase,done,total,utcnow(),jid))
        try:
            if exhausted:raise FoundationError('Interrupted attempt limit reached')
            with self._owner(row['project_id'],row['owner_id']):
                self.catalog.writable(row['project_id']);req=PartitionTrainRequest.model_validate(self._document(row,'request'))
                if final:
                    from .partition_model_results import ResultWriter
                    dev=self._document(row,'development')
                    with ResultWriter(self.service,row,req,dev,progress) as sink:
                        result=evaluate(self.service,row['project_id'],row['asset_id'],req,dev,progress,sink=sink);result['development_sha256']=row['development_sha256']
                        result['prediction_asset']=sink.finish(result)
                else:result=develop(self.service,row['project_id'],row['asset_id'],req,progress)
            key='result' if final else 'development';status='completed' if final else 'development_ready'
            with self.catalog._db() as db:db.execute(f'UPDATE df_partition_training SET status=?,phase=?,{key}=?,{key}_sha256=?,error=NULL,done=total,updated_at=? WHERE job_id=?',(status,status,json_text(result),content_sha(result),utcnow(),jid))
        except Exception as exc:
            LOG.exception('Partition training failed: %s',jid);status='final_failed' if final else 'failed'
            with self.catalog._db() as db:db.execute('UPDATE df_partition_training SET status=?,phase=?,error=?,updated_at=? WHERE job_id=?',(status,status,str(exc)[:1200] if isinstance(exc,FoundationError) else 'Training execution failed; inspect system logs',utcnow(),jid))
        return True
