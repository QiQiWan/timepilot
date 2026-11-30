"""Bounded, persistent feature studies over an immutable signed TaskView.

Development selection and final evaluation are separate commits. This is an
experiment-local holdout, not an access-control barrier for the source asset.
No held-out labels or measurements are parsed by the development evaluator.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import math
import time
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import Field, model_validator
from .contracts import Strict, FoundationError, content_sha
from .service import utcnow, json_text
from .model_bridge import TaskViewModelBridge
from .domain_evaluation import DomainHoldout, domain_members, binary_evidence
from .classification_operating_point import OperatingPointPolicy, fit_operating_point, evaluate_operating_point
from .standardization_jobs import StandardizationJobs
from timepilot.feature_contracts import QualitySelectionPolicy
from timepilot.project_migrations import catalog_startup_lock

ENGINE = 'feature-study-1'
MAX_ROWS = 20_000
MAX_SOURCE_BYTES = 64*1024*1024
MAX_FEATURES = 16
MAX_ABLATIONS = 3
MAX_SECONDS = 300
MAX_ATTEMPTS = 2
MAX_ACTIVE_PROJECT = 10
STUDY_VARIANTS = (
    {'id':'baseline','selection_scope':'fixed','purpose':'Reviewed raw/base X'},
    {'id':'all','selection_scope':'fixed','purpose':'Base and all reviewed candidates'},
    {'id':'selected','selection_scope':'training_fold_only','purpose':'Quality, association and redundancy selection'},
    {'id':'ablation','selection_scope':'fixed','purpose':'Remove one reviewed candidate group; at most three'},
    {'id':'preprocessing','selection_scope':'fixed_all_features_training_fold_fit','purpose':'Optional robust, Yeo-Johnson and PCA95 comparisons; linear only'},
)
LOG = logging.getLogger(__name__)


class StudyRequest(Strict):
    baseline: list[str] = Field(min_length=1, max_length=MAX_FEATURES)
    candidates: list[str] = Field(min_length=1, max_length=MAX_FEATURES)
    ablation_groups: dict[str, list[str]] = Field(default_factory=dict, max_length=MAX_ABLATIONS)
    task_kind: Literal['tabular_regression', 'tabular_classification'] = 'tabular_regression'
    positive_label: str | None = Field(default=None, max_length=200)
    negative_label: str | None = Field(default=None, max_length=200)
    model: Literal['linear', 'forest'] = 'linear'
    compare_forest: bool = False
    preprocessing_candidates: list[Literal['robust','yeo_johnson','pca95']] = Field(default_factory=list,max_length=3)
    folds: int = Field(default=2, ge=2, le=3)
    test_fraction: float = Field(default=.2, ge=.2, le=.3)
    policy: QualitySelectionPolicy = Field(default_factory=QualitySelectionPolicy)
    domain_holdout: DomainHoldout | None = None
    operating_point: OperatingPointPolicy | None = None

    @model_validator(mode='after')
    def verify(self):
        names = self.baseline + self.candidates
        if len(names) > MAX_FEATURES or len(set(names)) != len(names):
            raise ValueError('Need disjoint base and candidate columns; total <=16')
        if any(not name or len(name)>200 for name in names):
            raise ValueError('Invalid feature column')
        if len(set(self.preprocessing_candidates))!=len(self.preprocessing_candidates) or (self.preprocessing_candidates and self.model!='linear'):
            raise ValueError('Preprocessing candidates must be distinct and use the linear model')
        if self.compare_forest and self.model!='linear':
            raise ValueError('Cross-family search uses linear baseline and optional forest comparator')
        if not self.policy.enabled:
            raise ValueError('Selection policy must be enabled')
        if self.task_kind == 'tabular_classification':
            if not self.positive_label or not self.negative_label or self.positive_label == self.negative_label:
                raise ValueError('Confirm two distinct nonempty target labels')
        elif self.positive_label is not None or self.negative_label is not None or self.policy.rank_method=='chi_square_binary' or self.operating_point is not None:
            raise ValueError('Classification labels and binary chi-square require a classification task')
        if self.domain_holdout and self.domain_holdout.condition_feature in names:
            raise ValueError('Condition group code is used only for evaluation membership; exclude it from model X')
        seen = set()
        for name, cols in self.ablation_groups.items():
            if not name.strip() or len(name)>60 or not cols or len(cols)!=len(set(cols)) or not set(cols)<=set(self.candidates):
                raise ValueError('Ablation groups must name nonempty subsets of candidate columns')
            key=frozenset(cols)
            if key in seen or key==frozenset(self.candidates):
                raise ValueError('Duplicate ablation or ablation equivalent to baseline')
            seen.add(key)
        return self


class StudySubmission(Strict):
    request: StudyRequest
    plan_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    confirm: bool = False
    confirm_test_not_used: bool = False


class FinalConfirmation(Strict):
    development_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    confirm: bool = False


def _versions():
    import numpy, sklearn, scipy, pandas
    return {m.__name__: m.__version__ for m in (numpy, sklearn, scipy, pandas)}


def _source(service, pid, view_id):
    view=service.view(pid,view_id)
    if view.get('requires_recompile') or not (100 <= view['row_count'] <= MAX_ROWS):
        raise FoundationError('Recompile historical TaskView; feature study requires 100–20000 rows')
    if (service.view_path(pid,view_id)/'data.csv').stat().st_size>MAX_SOURCE_BYTES:
        raise FoundationError('Feature study source exceeds 64 MiB')
    raw=service.view_csv_bytes(pid,view_id)
    import hashlib
    if hashlib.sha256(raw).hexdigest()!=view['data_sha256']:
        raise FoundationError('TaskView changed during study read')
    reader=csv.DictReader(io.StringIO(raw.decode('utf-8'),newline=''))
    required=TaskViewModelBridge.RESERVED-{'target_at'}
    if reader.fieldnames!=view['columns'] or not required<=set(reader.fieldnames or []):
        raise FoundationError('Missing verified TaskView sample/clock contract')
    rows=list(reader)
    if len(rows)!=view['row_count']:
        raise FoundationError('TaskView row count mismatch')
    ids=[r['sample_id'] for r in rows]
    if len(set(ids))!=len(ids) or any(len(v)!=32 or any(c not in '0123456789abcdef' for c in v) for v in ids):
        raise FoundationError('Missing or duplicate signed sample IDs')
    return view, rows, ids


def _clocks(rows):
    from datetime import datetime, timezone
    def parse(value):
        try:
            t=datetime.fromisoformat(value.replace('Z','+00:00'))
            if t.tzinfo is None: raise ValueError()
            return t.astimezone(timezone.utc)
        except (ValueError,TypeError,AttributeError):
            raise FoundationError('Invalid signed timestamp') from None
    decisions=[parse(r['decision_at']) for r in rows]
    maturity=[parse(r['label_mature_at']) for r in rows]
    known=[parse(r['feature_available_at']) for r in rows]
    if any(k>d or m<d for k,d,m in zip(known,decisions,maturity)):
        raise FoundationError('Feature availability or label maturity violation')
    return decisions,maturity


def _membership(view, rows, ids, request):
    """Freeze row membership using clocks, IDs and the optional grouping code, never model X or labels."""
    import numpy as np
    from sklearn.model_selection import KFold, GroupKFold
    from math import ceil
    n=len(rows);all_idx=list(range(n));rng=np.random.default_rng(42)
    confirmed=view.get('group_key_confirmed',False)
    groups=[r['entity_id'] for r in rows] if confirmed else []
    if confirmed and any(not g.strip() for g in groups):
        raise FoundationError('Reviewed entity keys must be nonempty')
    temporal=view.get('anchor_kind')!='row_independent'
    cutoff=None;purged=[];folds=[];excluded=[];domain_info=None
    if request.domain_holdout and not temporal:
        raise FoundationError('Future domain holdout requires a temporal TaskView')
    if temporal:
        d,m=_clocks(rows)
        times=sorted(set(d))
        if len(times)<20:raise FoundationError('Study requires at least 20 decision times')
        cutoff=times[len(times)-ceil(len(times)*request.test_fraction)]
        held=[False]*n
        if request.domain_holdout:
            held,domain_groups=domain_members(view,rows,request.domain_holdout)
            excluded=[i for i in all_idx if (held[i] and d[i]<cutoff) or (not held[i] and d[i]>=cutoff)]
            test=[i for i in all_idx if held[i] and d[i]>=cutoff]
            dev=[i for i in all_idx if not held[i] and d[i]<cutoff and m[i]<=cutoff]
            purged=[i for i in all_idx if not held[i] and d[i]<cutoff and m[i]>cutoff]
            wanted=set(request.domain_holdout.entities if request.domain_holdout.kind=='entity' else request.domain_holdout.condition_values)
            if {domain_groups[i] for i in test}!=wanted:
                raise FoundationError('Every held-out domain needs future test members')
            domain_info={'kind':request.domain_holdout.kind,'development_domain_count':len({domain_groups[i] for i in dev}),'final_domain_count':len(wanted),'heldout_values':sorted(wanted)}
        else:
            test=[i for i in all_idx if d[i]>=cutoff]
            dev=[i for i in all_idx if d[i]<cutoff and m[i]<=cutoff]
            purged=[i for i in all_idx if d[i]<cutoff and m[i]>cutoff]
        # Reuse the ordinary expanding-window geometry: two initial blocks,
        # then K nonoverlapping validation blocks; all same-time rows stay together.
        blocks=np.array_split(np.array(sorted(set(d[i] for i in dev)),dtype=object),request.folds+2)
        if any(len(b)==0 for b in blocks):raise FoundationError('Insufficient development decision times')
        for j,b in enumerate(blocks[2:]):
            bound=b[0];end=blocks[j+3][0] if j+3<len(blocks) else None
            tr=[i for i in dev if d[i]<bound and m[i]<=bound]
            va=[i for i in dev if d[i]>=bound and (end is None or d[i]<end)]
            folds.append((tr,va,bound.isoformat()))
        mode='future_domain_holdout' if request.domain_holdout else 'forward_time'
    elif confirmed and len(set(groups))<n:
        keys=sorted(set(groups));k=ceil(len(keys)*request.test_fraction)
        held=set(rng.choice(keys,size=k,replace=False).tolist())
        test=[i for i in all_idx if groups[i] in held];dev=[i for i in all_idx if groups[i] not in held]
        if len(set(groups[i] for i in dev))<request.folds:
            raise FoundationError('Not enough development groups after holdout')
        for tr,va in GroupKFold(n_splits=request.folds).split(dev,groups=[groups[i] for i in dev]):
            folds.append(([dev[i] for i in tr],[dev[i] for i in va],None))
        mode='heldout_entities'
    else:
        # Deterministic by sample identity, independent of label values/order.
        ordered=sorted(all_idx,key=lambda i:ids[i]);p=rng.permutation(ordered).tolist()
        k=ceil(n*request.test_fraction);test=sorted(p[:k]);dev=sorted(p[k:])
        for tr,va in KFold(n_splits=request.folds,shuffle=True,random_state=42).split(dev):
            folds.append(([dev[i] for i in tr],[dev[i] for i in va],None))
        mode='independent_rows'
    if len(dev)<60 or len(test)<15:
        raise FoundationError('Insufficient development or final holdout rows (60/15)')
    if len(dev)+len(test)+len(purged)+len(excluded)!=n or len(set(dev+test+purged+excluded))!=n:
        raise FoundationError('Invalid holdout partition')
    for tr,va,_ in folds:
        if len(tr)<40 or len(va)<15 or set(tr)&set(va) or not set(tr+va)<=set(dev):
            raise FoundationError('Development fold needs >=40 training and >=15 validation rows, disjoint from final test')
        if mode=='heldout_entities' and set(groups[i] for i in tr)&set(groups[i] for i in va):
            raise FoundationError('Development entity leakage')
    def evidence(indices):
        return {'rows':len(indices),'sample_ids_sha256':content_sha([ids[i] for i in indices])}
    info={'mode':mode,'cutoff_utc':cutoff.isoformat() if cutoff else None,'development':evidence(dev),
          'final_test':evidence(test),'purged_unmatured':evidence(purged),
          'folds':[{'fold':j+1,'train':evidence(tr),'validation':evidence(va),'cutoff_utc':c} for j,(tr,va,c) in enumerate(folds)]}
    if domain_info:
        info['domain']=domain_info;info['excluded_domain_time']=evidence(excluded)
    if mode=='heldout_entities':
        info['development_group_count']=len(set(groups[i] for i in dev));info['final_group_count']=len(set(groups[i] for i in test))
    return info,dev,test,folds


def _variants(req):
    all_cols=req.baseline+req.candidates
    return [{'id':'baseline','features':req.baseline,'selection':False},
            {'id':'all','features':all_cols,'selection':False},
            {'id':'selected','features':all_cols,'selection':True},
            *[{'id':f'ablation_{i+1}','group':name,'features':[v for v in all_cols if v not in cols],
               'removed':cols,'selection':False} for i,(name,cols) in enumerate(sorted(req.ablation_groups.items()))],
            *[{'id':'preprocess_'+recipe,'features':all_cols,'selection':False,'preprocessing':recipe} for recipe in req.preprocessing_candidates],
            *([{'id':'forest_all','features':all_cols,'selection':False,'model':'forest'}] if req.compare_forest else [])]


def make_plan(service,pid,view_id,request):
    view,rows,ids=_source(service,pid,view_id)
    features=request.baseline+request.candidates
    if not set(features)<=set(view['columns'])-TaskViewModelBridge.RESERVED:
        raise FoundationError('Feature study must use signed nontechnical X columns')
    if view.get('forecast_contract') and request.task_kind!='tabular_regression':
        raise FoundationError('Fixed-horizon TaskView requires regression')
    if request.domain_holdout and request.domain_holdout.kind=='condition':
        # The group code must be a signed, direct numeric anchor measurement,
        # not a derived outcome or post-fact feature. TaskView compiler already
        # enforces field availability, but direct-only guards the grouping meaning.
        document=json.loads((service.view_path(pid,view_id)/'manifest.json').read_text(encoding='utf-8'))
        spec=document['identity']['spec'];group=request.domain_holdout.condition_feature
        rule=next((r for r in spec['features'] if r['name']==group),None)
        if not rule or rule['operation']!='direct' or rule['source_alias']!=spec['anchor_alias']:
            raise FoundationError('Condition grouping requires a direct reviewed anchor feature')
    split,dev,test,folds=_membership(view,rows,ids,request)
    plan={'engine':ENGINE,'library_versions':_versions(),'project_id':pid,'view_id':view_id,'source_sha256':view['data_sha256'],
          'lineage_sha256':view['lineage_sha256'],'request':request.model_dump(mode='json',exclude=({'preprocessing_candidates'} if not request.preprocessing_candidates else set())|({'compare_forest'} if not request.compare_forest else set())|({'domain_holdout'} if request.domain_holdout is None else set())|({'operating_point'} if request.operating_point is None else set())),
          'target_column':view.get('target_column'),
          'cohort_sha256':content_sha({'sample_ids':sorted(ids),'target_column':view.get('target_column')}),
          'membership':split,'variants':_variants(request),'primary_metric':'average_precision' if request.task_kind=='tabular_classification' else 'mae',
          'fit_budget':{'max_rows':MAX_ROWS,'max_features':MAX_FEATURES,'max_source_bytes':MAX_SOURCE_BYTES,'max_seconds_per_stage':MAX_SECONDS,'seed':42},
          'notice':'Experiment-local holdout; source remains accessible elsewhere. Use previously unseen data and do not reuse test outcomes to tune.'}
    if request.preprocessing_candidates:
        from timepilot.model_adapters.preprocessing import RECIPES
        plan['preprocessing_contract']={'version':'fold-preprocessing-1','recipes':{key:RECIPES[key] for key in request.preprocessing_candidates}}
    return {'plan':plan,'plan_sha256':content_sha(plan)}


def _arrays(rows,indices,columns,req):
    import numpy as np
    x=[];y=[]
    for i in indices:
        row=rows[i];vals=[]
        for name in columns:
            s=row[name].strip()
            if not s:vals.append(float('nan'));continue
            try:v=float(s)
            except ValueError:raise FoundationError('Study X must be numeric or missing') from None
            if not math.isfinite(v):raise FoundationError('Study X contains nonfinite value')
            vals.append(v)
        label=row['target'].strip()
        if req.task_kind=='tabular_classification':
            if label not in (req.positive_label,req.negative_label):raise FoundationError('Target outside confirmed binary mapping')
            y.append(int(label==req.positive_label))
        else:
            try:v=float(label)
            except ValueError:raise FoundationError('Numeric target required') from None
            if not math.isfinite(v):raise FoundationError('Nonfinite target')
            y.append(v)
        x.append(vals)
    return np.asarray(x,dtype=float),np.asarray(y,dtype=float)


def recommend_preprocessing(service,pid,view_id,request):
    """Exploratory X-only advice from the earliest development training fold.

    No fit, target scoring, validation or holdout values are used. Candidate
    choices still require a fresh signed study plan and manual confirmation.
    """
    import numpy as np
    view,rows,ids=_source(service,pid,view_id)
    plan=make_plan(service,pid,view_id,request)['plan']
    _,_,_,folds=_membership(view,rows,ids,request)
    indices=folds[0][0];names=request.baseline+request.candidates
    matrix=[]
    for i in indices:
        raw=[rows[i][name].strip() for name in names]
        try:values=[float(v) if v else np.nan for v in raw]
        except (ValueError,TypeError):raise FoundationError('Recommendation requires numeric X or missing') from None
        if any(r and not np.isfinite(v) for r,v in zip(raw,values)):raise FoundationError('Recommendation X contains nonfinite values')
        matrix.append(values)
    x=np.asarray(matrix,dtype=float);profiles=[]
    for j,name in enumerate(names):
        a=x[:,j];a=a[np.isfinite(a)]
        if len(a):
            scale=float(np.abs(a).max()) or 1.;a=a/scale
            q1,q3=np.quantile(a,[.25,.75]);iqr=float(q3-q1)
            spread=float(a.std());skew=float(np.mean(((a-a.mean())/spread)**3)) if spread>0 else None
            if skew is not None and not np.isfinite(skew):skew=None
            tail=float(np.mean((a<q1-1.5*iqr)|(a>q3+1.5*iqr))) if iqr>0 else None
            distinct=len(np.unique(a))
        else:distinct=0;skew=None;tail=None
        profiles.append({'feature':name,'valid':len(a),'distinct':distinct,'skew':skew,'tukey_fraction':tail})
    from timepilot.feature_selection import _abs_corr
    correlated=[]
    for i in range(len(names)):
        for j in range(i+1,len(names)):
            # scale each vector before correlation, preserve missing values
            a=x[:,i];b=x[:,j]
            if not np.isfinite(a).any() or not np.isfinite(b).any():continue
            sa=float(np.nanmax(np.abs(a))) or 1.;sb=float(np.nanmax(np.abs(b))) or 1.
            r=_abs_corr(a/sa,b/sb,16)
            if r is not None and r>=.9:correlated.append({'left':names[i],'right':names[j],'abs_correlation':r})
    available=all(p['valid']>0 for p in profiles) and request.model=='linear'
    skewed=any(p['skew'] is not None and abs(p['skew'])>=1 for p in profiles)
    outliers=any(p['tukey_fraction'] is not None and p['tukey_fraction']>=.05 for p in profiles)
    suggested=[]
    if available and (skewed or outliers):suggested.append({'recipe':'robust','reason':'Training-fold skew or Tukey candidate fraction indicates a scaling comparison is useful'})
    if available and skewed and all(p['distinct']>=3 for p in profiles):suggested.append({'recipe':'yeo_johnson','reason':'Training-fold skew and sufficient numerical support; compare nonlinear transform'})
    if available and correlated:suggested.append({'recipe':'pca95','reason':'Training-fold high pairwise absolute correlation; compare dimensionality reduction'})
    result={'scope':'first_development_training_fold_only','fit_performed':False,'uses_y':False,'view_id':view_id,
            'source_sha256':view['data_sha256'],'membership':plan['membership']['folds'][0]['train'],
            'profiles':profiles,'correlated_pairs':correlated,'suggestions':suggested,'requires_confirmation':True,
            'notice':'Heuristic X-only advice, not evidence of predictive benefit. Each recipe fits separately inside every training fold. No held-out values used.'}
    return {**result,'evidence_sha256':content_sha(result)}


def _require_classes(y,req):
    import numpy as np
    if req.task_kind=='tabular_classification' and len(np.unique(y))!=2:
        raise FoundationError('Both classes must occur in each training and evaluation partition')


def _select(x,y,req):
    from timepilot.feature_selection import select_training_features
    r=select_training_features(x,y,req.baseline,req.candidates,req.policy,
        task_type='binary_classification' if req.task_kind=='tabular_classification' else 'regression')
    return req.baseline+r['selected_features'],r


def _check_plan(service,pid,view_id,plan):
    req=StudyRequest.model_validate(plan['request'])
    current=make_plan(service,pid,view_id,req)
    # A queued plan signed under the former limit retains that limit.
    if plan.get('fit_budget',{}).get('max_rows')==5000:
        if service.view(pid,view_id)['row_count']>5000:raise FoundationError('Old study plan exceeds its signed row budget')
        current['plan']['fit_budget']['max_rows']=5000
    if current['plan']!=plan:raise FoundationError('Study plan, runtime or source changed; do not reuse this holdout')
    view,rows,ids=_source(service,pid,view_id)
    if (view['data_sha256'],view['lineage_sha256'])!=(plan['source_sha256'],plan['lineage_sha256']):
        raise FoundationError('Study source changed')
    _,dev,test,folds=_membership(view,rows,ids,req)
    return req,rows,ids,dev,test,folds


def _fit(x,y,v,req,names,deadline,preprocessing="default",capture_state=False):
    import numpy as np
    from timepilot.model_fit_isolation import fit_fold,FIT_SECONDS
    def ensure():
        if time.monotonic()>=deadline:raise FoundationError('Feature study stage exceeded wall budget')
    ensure();remaining=deadline-time.monotonic()
    if remaining<1:raise FoundationError('Feature study stage exceeded wall budget')
    # No validation/test labels sent to estimator child. All fitting and
    # train-only imputation/scaling reuse the established killable runner.
    from timepilot.model_task_store import ModelTaskError
    try:
        prediction,_,cost=fit_fold(x,y,v,np.zeros(len(v)),kind='binary_classification' if req.task_kind=='tabular_classification' else 'regression',
            family=req.model,features=names,seed=42,importance=False,seconds=min(FIT_SECONDS,remaining),stop_check=ensure,preprocessing=preprocessing,capture_state=capture_state)
    except ModelTaskError as exc:
        raise FoundationError(f'Study model candidate {preprocessing} failed: {str(exc)[:250]}') from exc
    ensure()
    return prediction,cost


def _metrics(y,pred,req):
    from timepilot.model_task_diagnostics import metrics
    return metrics(y,pred,req.task_kind=='tabular_classification')


def develop(service,pid,view_id,plan,progress=lambda *a:None):
    import numpy as np
    req,rows,ids,dev,test,folds=_check_plan(service,pid,view_id,plan)
    names=req.baseline+req.candidates;deadline=time.monotonic()+MAX_SECONDS
    results=[{'id':v['id'],'folds':[]} for v in plan['variants']]
    total=len(results)*len(folds);done=0
    for k,(tr,va,cutoff) in enumerate(folds,1):
        if set(tr+va)&set(test):raise FoundationError('Final holdout reached development fold')
        x,y=_arrays(rows,tr,names,req);v,actual=_arrays(rows,va,names,req)
        _require_classes(y,req);_require_classes(actual,req)
        if any(np.isnan(x[:,i]).all() for i in range(len(req.baseline))):raise FoundationError('Baseline feature has no training observations')
        # Selection uses the outer training fold alone. It never sees va/test.
        selected,evidence=_select(x,y,req)
        for variant,result in zip(plan['variants'],results):
            cols=selected if variant['selection'] else variant['features'];idx=[names.index(c) for c in cols]
            vreq=req.model_copy(update={'model':variant.get('model',req.model)})
            p,cost=_fit(x[:,idx],y,v[:,idx],vreq,cols,deadline,preprocessing=variant.get('preprocessing','default'))
            scores=_metrics(actual,p,req)
            if scores[plan['primary_metric']] is None:raise FoundationError('Undefined primary validation metric')
            records=[{'sample_id':ids[i],'actual':float(t),'prediction':float(z)} for i,t,z in zip(va,actual,p)]
            rec={'fold':k,'features':cols,'metrics':scores,'cost':cost,
                 'membership':plan['membership']['folds'][k-1],
                 **({'model':vreq.model} if req.compare_forest else {}),
                 'predictions':records,'prediction_sha256':content_sha(records)}
            if variant['selection']:rec['selection']=evidence
            result['folds'].append(rec);done+=1;progress(done,total)
    metric=plan['primary_metric'];maximize=metric=='average_precision'
    for result in results:
        vals=[r['metrics'][metric] for r in result['folds']]
        result['mean_metric']=float(np.mean(vals));result['std_metric']=float(np.std(vals))
        result['worst_metric']=min(vals) if maximize else max(vals)
    baseline=results[0]['folds'];full=results[1]['folds']
    direction=1 if maximize else -1
    for result in results:
        delta=[direction*(r['metrics'][metric]-b['metrics'][metric]) for r,b in zip(result['folds'],baseline)]
        result['fold_improvements']=delta;result['mean_improvement']=float(np.mean(delta));result['improved_fold_count']=sum(v>0 for v in delta)
        if result['id'].startswith('ablation_'):
            # Positive loss indicates the removed group improved the full model.
            loss=[direction*(a['metrics'][metric]-r['metrics'][metric]) for a,r in zip(full,result['folds'])]
            result['removal_loss_vs_all']={'per_fold':loss,'mean':float(np.mean(loss))}
    selected_sets=[set(f['features'])-set(req.baseline) for f in results[2]['folds']]
    jaccard=[len(a&b)/len(a|b) if a|b else 1.0 for i,a in enumerate(selected_sets) for b in selected_sets[i+1:]]
    stability={'candidate_selection_frequency':{c:sum(c in a for a in selected_sets)/len(selected_sets) for c in req.candidates},
               'mean_pairwise_jaccard':float(np.mean(jaccard))}
    # Preregistered tie rule favors baseline, then all, then selected/ablation.
    winner=(max if maximize else min)(results,key=lambda r:r['mean_metric'])
    variant=next(v for v in plan['variants'] if v['id']==winner['id'])
    refit_evidence=None
    if variant['selection']:
        # Refit selector ONLY on development partition; freeze exact final X now.
        x,y=_arrays(rows,dev,names,req);cols,refit_evidence=_select(x,y,req)
    else:cols=variant['features']
    return {'engine':ENGINE,'plan_sha256':content_sha(plan),'metric':metric,'variants':results,
            'winner':winner['id'],'frozen_features':cols,'final_refit_selection':refit_evidence,
            **({'frozen_model':variant.get('model',req.model)} if req.compare_forest else {}),
            **({'frozen_preprocessing':variant.get('preprocessing','default')} if req.preprocessing_candidates else {}),
            **({'classification_operating_point':fit_operating_point(winner,req.operating_point)} if req.operating_point is not None else {}),
            'selection_scope':'development_only','selection_stability':stability,'final_test_evaluated':False,
            'notice':'Development validation is used for model/feature selection; it is not final generalization evidence.'}


def _verify_development(plan,development,req,rows,ids,folds):
    """Recheck the actual committed validation predictions before opening test.

    This does not refit candidates. It verifies fold membership and labels,
    recalculates metrics and enforces the preregistered selection/tie rule.
    """
    import numpy as np
    variants=development['variants'];metric=plan['primary_metric']
    if [r['id'] for r in variants]!=[r['id'] for r in plan['variants']]:
        raise FoundationError('Development variant matrix changed')
    for result,variant in zip(variants,plan['variants']):
        if len(result['folds'])!=len(folds):raise FoundationError('Development fold count changed')
        for j,(record,(tr,va,cutoff)) in enumerate(zip(result['folds'],folds)):
            cols=record['features']
            if (record['fold']!=j+1 or record['membership']!=plan['membership']['folds'][j] or not cols or
                    len(set(cols))!=len(cols) or not set(req.baseline)<=set(cols) or not set(cols)<=set(variant['features'])):
                raise FoundationError('Development feature or fold contract changed')
            if req.compare_forest and record.get('model')!=variant.get('model',req.model):
                raise FoundationError('Development model family changed')
            if not variant['selection'] and cols!=variant['features']:
                raise FoundationError('Fixed development feature set changed')
            if variant['selection']:
                tx,ty=_arrays(rows,tr,req.baseline+req.candidates,req)
                expected,evidence=_select(tx,ty,req)
                if cols!=expected or record.get('selection')!=evidence:
                    raise FoundationError('Development training-fold selection evidence changed')
            if variant.get('preprocessing'):
                import hashlib
                tx,_=_arrays(rows,tr,cols,req)
                a=np.asarray(tx,dtype='<f8').copy(order='C');a[np.isnan(a)]=np.nan
                proof=record['cost'].get('preprocessing',{})
                if (proof.get('recipe')!=variant['preprocessing'] or proof.get('fit_scope')!='training_fold_only' or
                        proof.get('input_features')!=cols or proof.get('training_rows')!=len(tr) or
                        proof.get('train_x_sha256')!=hashlib.sha256(a.tobytes()).hexdigest()):
                    raise FoundationError('Development preprocessing evidence mismatch')
            _,actual=_arrays(rows,va,cols,req)
            pred=record['predictions']
            if (content_sha(pred)!=record['prediction_sha256'] or
                    [x['sample_id'] for x in pred]!=[ids[i] for i in va] or
                    [x['actual'] for x in pred]!=actual.tolist()):
                raise FoundationError('Development prediction membership or actual values changed')
            values=np.array([x['prediction'] for x in pred],dtype=float)
            if not np.isfinite(values).all() or _metrics(actual,values,req)!=record['metrics']:
                raise FoundationError('Development prediction metric mismatch')
        vals=[r['metrics'][metric] for r in result['folds']]
        if result['mean_metric']!=float(np.mean(vals)) or result['std_metric']!=float(np.std(vals)):
            raise FoundationError('Development aggregate metric mismatch')
    winner=(max if metric=='average_precision' else min)(variants,key=lambda r:r['mean_metric'])
    if winner['id']!=development['winner']:
        raise FoundationError('Development winner differs from fixed selection rule')
    if req.operating_point is not None:
        if development.get('classification_operating_point')!=fit_operating_point(winner,req.operating_point):raise FoundationError('Frozen development operating point changed')
    elif 'classification_operating_point' in development:raise FoundationError('Unrequested operating-point tuning')


def evaluate_final(service,pid,view_id,plan,development,progress=lambda *a:None):
    import numpy as np
    if development['plan_sha256']!=content_sha(plan) or development['final_test_evaluated'] is not False:
        raise FoundationError('Development receipt does not match frozen plan')
    req,rows,ids,dev,test,folds=_check_plan(service,pid,view_id,plan)
    _verify_development(plan,development,req,rows,ids,folds)
    cols=development['frozen_features'];variant=next((v for v in plan['variants'] if v['id']==development['winner']),None)
    if not variant or not cols or len(set(cols))!=len(cols) or not set(cols)<=set(variant['features']) or not set(req.baseline)<=set(cols):
        raise FoundationError('Frozen winner feature contract mismatch')
    if not variant['selection'] and cols!=variant['features']:raise FoundationError('Frozen fixed feature set changed')
    if variant['selection']:
        tx,ty=_arrays(rows,dev,req.baseline+req.candidates,req)
        expected,evidence=_select(tx,ty,req)
        if cols!=expected or development.get('final_refit_selection')!=evidence:
            raise FoundationError('Frozen development-only feature selection changed')
    if req.preprocessing_candidates and development.get('frozen_preprocessing')!=variant.get('preprocessing','default'):
        raise FoundationError('Frozen preprocessing recipe changed')
    family=variant.get('model',req.model)
    if req.compare_forest and development.get('frozen_model')!=family:
        raise FoundationError('Frozen model family changed')
    final_req=req.model_copy(update={'model':family})
    # No fitting/selection on held-out X/Y, and no alternative candidate scores.
    x,y=_arrays(rows,dev,cols,req);v,actual=_arrays(rows,test,cols,req)
    _require_classes(y,req);_require_classes(actual,req)
    pred,cost=_fit(x,y,v,final_req,cols,time.monotonic()+MAX_SECONDS,preprocessing=variant.get('preprocessing','default'),capture_state=True)
    state=cost.pop('model_state')
    records=[{'sample_id':ids[i],'actual':float(t),'prediction':float(p)} for i,t,p in zip(test,actual,pred)]
    progress(1,1)
    return {'engine':ENGINE,'plan_sha256':content_sha(plan),'development_sha256':content_sha(development),
            'winner':development['winner'],'features':cols,'model':family,**({'preprocessing':variant.get('preprocessing','default')} if req.preprocessing_candidates else {}),'metric':plan['primary_metric'],
            'metrics':_metrics(actual,pred,req),'naive_train_mean_metrics':_metrics(actual,np.full(len(actual),float(y.mean())),req),
            'membership':{k:plan['membership'][k] for k in ('development','final_test','purged_unmatured','cutoff_utc','domain','excluded_domain_time') if k in plan['membership']},
            **({'classification_evidence':binary_evidence(actual,pred),'classification_baseline_evidence':binary_evidence(actual,np.full(len(actual),float(y.mean())))} if req.task_kind=='tabular_classification' else {}),
            **({'classification_operating_point':evaluate_operating_point(actual,pred,development['classification_operating_point'])} if req.operating_point is not None else {}),
            'predictions':records,'predictions_sha256':content_sha(records),'cost':cost,'model_state':state,'model_state_sha256':content_sha(state),
            'notice':'One frozen winner evaluated once. This is an experiment-local holdout, not a guaranteed unseen external dataset.'}


class FeatureStudies:
    """Single-host durable queue. Reuse standardization's project/owner policy.

    Interrupted development can replay twice. An interrupted final evaluation
    fails closed and cannot be requeued, to avoid repeated holdout inspection.
    """
    def __init__(self,service):
        self.service=service;self.catalog=service.catalog
        self.auth=StandardizationJobs(service)
        self.lock=Path(service.root)/'feature-study-worker.lock'
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS df_feature_studies(
                study_id TEXT PRIMARY KEY,project_id TEXT NOT NULL,view_id TEXT NOT NULL,owner_id TEXT NOT NULL,
                cohort_sha256 TEXT NOT NULL,
                status TEXT NOT NULL,plan TEXT NOT NULL,plan_sha256 TEXT NOT NULL,
                development TEXT,development_sha256 TEXT,final TEXT,final_sha256 TEXT,
                attempts INTEGER NOT NULL DEFAULT 0,done INTEGER NOT NULL DEFAULT 0,total INTEGER NOT NULL DEFAULT 0,
                error TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,UNIQUE(project_id,view_id),UNIQUE(project_id,cohort_sha256))''')
            db.execute('''CREATE TABLE IF NOT EXISTS df_feature_study_auto_plans(
                study_id TEXT PRIMARY KEY,receipt TEXT NOT NULL,receipt_sha256 TEXT NOT NULL)''')

    @staticmethod
    def _document(row,key):
        doc=json.loads(row[key])
        if content_sha(doc)!=row[key+'_sha256']:raise FoundationError('Study '+key+' signature mismatch')
        return doc

    def _row(self,pid,view_id,actor):
        with self.catalog._db() as db:
            row=db.execute('SELECT * FROM df_feature_studies WHERE project_id=? AND view_id=?',(pid,view_id)).fetchone()
        if row is None:return None
        if row['owner_id']!=actor:raise KeyError('Study is reserved for its submitting owner')
        return dict(row)

    def _public(self,row):
        if not row:return {'status':'not_created'}
        result={k:row[k] for k in ('study_id','view_id','status','plan_sha256','development_sha256','final_sha256','done','total','attempts','error','created_at','updated_at')}
        for key in ('plan','development','final'):
            if row[key] is not None:result[key]=self._document(row,key)
        if 'development' in result:
            if result['development']['plan_sha256']!=row['plan_sha256']:
                raise FoundationError('Study development/plan signature mismatch')
            # Keep ordinary polling small; full prediction records are available
            # through the bounded evidence endpoint. The digest is of the full receipt.
            for variant in result['development']['variants']:
                for fold in variant['folds']:fold.pop('predictions',None)
            result['development']['prediction_records']='paginated_evidence_endpoint'
        if 'final' in result and (result['final']['plan_sha256']!=row['plan_sha256'] or
                result['final']['development_sha256']!=row['development_sha256']):
            raise FoundationError('Study final/development signature mismatch')
        if 'final' in result and 'model_state' in result['final']:
            result['final'].pop('model_state')  # do not repeatedly send potentially large tree arrays on polling
            result['final']['model_state_access']='verified_frozen_study_preview_endpoint'
        if row['status']=='completed' and 'final' not in result:
            raise FoundationError('Completed study receipt missing')
        return result

    def get(self,pid,view_id):
        actor=self.auth._actor(pid,write=False)
        row=self._row(pid,view_id,actor)
        view=self.service.view(pid,view_id)
        if row:
            plan=self._document(row,'plan')
            if (view['data_sha256']!=plan['source_sha256'] or view['lineage_sha256']!=plan['lineage_sha256'] or
                    plan['cohort_sha256']!=row['cohort_sha256']):
                raise FoundationError('Study source no longer matches')
        result=self._public(row)
        if row:
            with self.catalog._db() as db:
                auto=db.execute('SELECT receipt,receipt_sha256 FROM df_feature_study_auto_plans WHERE study_id=?',(row['study_id'],)).fetchone()
            if auto:
                receipt=json.loads(auto['receipt'])
                if content_sha(receipt)!=auto['receipt_sha256'] or receipt['study_plan_sha256']!=row['plan_sha256']:
                    raise FoundationError('Automatic study receipt checksum mismatch')
                result['automatic_plan']=receipt
        return result

    def evidence(self,pid,view_id,variant_id,fold,offset=0,limit=100):
        if not (0<=offset<=MAX_ROWS and 1<=limit<=200 and 1<=fold<=3):
            raise FoundationError('Evidence offset/limit/fold out of range')
        self.get(pid,view_id)  # authorization and current source signature
        row=self._row(pid,view_id,self.auth._actor(pid,write=False))
        if not row or not row['development']:raise KeyError('Development evidence not available')
        doc=self._document(row,'development')
        variant=next((v for v in doc['variants'] if v['id']==variant_id),None)
        if not variant or fold>len(variant['folds']):raise KeyError('Development fold not found')
        record=variant['folds'][fold-1];pred=record['predictions']
        if content_sha(pred)!=record['prediction_sha256']:
            raise FoundationError('Development prediction signature mismatch')
        return {'view_id':view_id,'variant':variant_id,'fold':fold,'offset':offset,'limit':limit,
                'total':len(pred),'items':pred[offset:offset+limit],
                'prediction_sha256':record['prediction_sha256'],'development_sha256':row['development_sha256'],
                'metrics':record['metrics'],'membership':record['membership'],
                **({'model':record['model']} if 'model' in record else {})}

    def recommend(self,pid,view_id,request):
        self.auth._actor(pid)
        if self._row(pid,view_id,self.auth._actor(pid)) is not None:
            raise FoundationError('Existing frozen study cannot be tuned using new advice')
        return recommend_preprocessing(self.service,pid,view_id,request)

    def preview(self,pid,view_id,request):
        self.auth._actor(pid)
        return make_plan(self.service,pid,view_id,request)

    def submit(self,pid,view_id,submission,*,auto_receipt=None):
        actor=self.auth._actor(pid)
        if not submission.confirm or not submission.confirm_test_not_used:
            raise FoundationError('Explicit study and prior test non-use confirmation required')
        preview=make_plan(self.service,pid,view_id,submission.request)
        if preview['plan_sha256']!=submission.plan_sha256:raise FoundationError('Study preview signature changed')
        if auto_receipt is not None and auto_receipt['study_plan_sha256']!=submission.plan_sha256:
            raise FoundationError('Automatic receipt does not bind the study plan')
        now=utcnow()
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            existing=db.execute('SELECT * FROM df_feature_studies WHERE project_id=? AND view_id=?',(pid,view_id)).fetchone()
            if existing:
                if existing['owner_id']!=actor:raise KeyError('Study is reserved for its submitting owner')
                if existing['plan_sha256']!=submission.plan_sha256:raise FoundationError('This TaskView already has a frozen study; use a genuinely new unseen holdout')
                if auto_receipt is not None:
                    stored=db.execute('SELECT receipt,receipt_sha256 FROM df_feature_study_auto_plans WHERE study_id=?',(existing['study_id'],)).fetchone()
                    if not stored or stored['receipt_sha256']!=content_sha(auto_receipt) or content_sha(json.loads(stored['receipt']))!=stored['receipt_sha256']:raise FoundationError('Existing study has a different automatic plan')
                result=self._public(dict(existing))
                if auto_receipt is not None:result['automatic_plan']=auto_receipt
                return result
            # Any already queued/executed ordinary run on these exact bytes can
            # have consumed the prospective holdout. Both this guard and the
            # ordinary submit guard run inside BEGIN IMMEDIATE.
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='model_task_runs'").fetchone():
                if db.execute('SELECT 1 FROM model_task_runs WHERE project_id=? AND source_sha256=? LIMIT 1',
                    (pid,preview['plan']['source_sha256'])).fetchone():
                    raise FoundationError('Existing ordinary model run used this signed source; reserve a genuinely unseen holdout')
            same_cohort=db.execute('SELECT 1 FROM df_feature_studies WHERE project_id=? AND cohort_sha256=?',(pid,preview['plan']['cohort_sha256'])).fetchone()
            if same_cohort:raise FoundationError('This target/sample cohort already has a frozen study; recompiling X does not create an unseen test')
            active=db.execute("SELECT COUNT(*) FROM df_feature_studies WHERE project_id=? AND status IN ('queued','running','final_queued','final_running')",(pid,)).fetchone()[0]
            if active>=MAX_ACTIVE_PROJECT:raise FoundationError('Project feature study queue is full')
            study_id=uuid4().hex
            db.execute('''INSERT INTO df_feature_studies(study_id,project_id,view_id,owner_id,cohort_sha256,status,plan,plan_sha256,total,created_at,updated_at)
                VALUES(?,?,?,?,?,'queued',?,?,?,?,?)''',(study_id,pid,view_id,actor,preview['plan']['cohort_sha256'],json_text(preview['plan']),preview['plan_sha256'],len(preview['plan']['variants'])*submission.request.folds,now,now))
            if auto_receipt is not None:
                db.execute('INSERT INTO df_feature_study_auto_plans VALUES(?,?,?)',(study_id,json_text(auto_receipt),content_sha(auto_receipt)))
        return self.get(pid,view_id)

    def confirm_final(self,pid,view_id,confirmation):
        actor=self.auth._actor(pid)
        row=self._row(pid,view_id,actor)
        if not row:raise KeyError('Study not found')
        if not confirmation.confirm or not row['development'] or confirmation.development_sha256!=row['development_sha256']:
            raise FoundationError('Confirm the exact completed development result')
        self._document(row,'development');self._document(row,'plan')
        if row['status'] in ('final_queued','final_running','completed'):return self.get(pid,view_id)
        if row['status']!='development_ready':raise FoundationError('Final evaluation cannot be repeated or restarted')
        with self.catalog._db() as db:
            db.execute("UPDATE df_feature_studies SET status='final_queued',done=0,total=1,updated_at=? WHERE study_id=? AND status='development_ready'",(utcnow(),row['study_id']))
        return self.get(pid,view_id)

    def work_once(self):
        try:
            with catalog_startup_lock(self.lock,timeout_seconds=0):return self._work_locked()
        except TimeoutError:return False

    def _work_locked(self):
        with self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE df_feature_studies SET status='failed',error='Interrupted final evaluation cannot be repeated',updated_at=? WHERE status='final_running'",(utcnow(),))
            db.execute("UPDATE df_feature_studies SET status='failed',error='Development retry limit reached',updated_at=? WHERE status='running' AND attempts>=?",(utcnow(),MAX_ATTEMPTS))
            row=db.execute("SELECT * FROM df_feature_studies WHERE status IN ('queued','running','final_queued') ORDER BY created_at LIMIT 1").fetchone()
            if row is None:return False
            row=dict(row);sid=row['study_id'];final=row['status']=='final_queued'
            db.execute('UPDATE df_feature_studies SET status=?,attempts=attempts+?,done=0,updated_at=? WHERE study_id=?',('final_running' if final else 'running',0 if final else 1,utcnow(),sid))
        def progress(done,total):
            with self.catalog._db() as db:db.execute('UPDATE df_feature_studies SET done=?,total=?,updated_at=? WHERE study_id=?',(done,total,utcnow(),sid))
        try:
            with self.auth._owner(row['project_id'],row['owner_id']):
                self.catalog.writable(row['project_id'])
                plan=self._document(row,'plan')
                if final:
                    key='final';status='completed';result=evaluate_final(self.service,row['project_id'],row['view_id'],plan,self._document(row,'development'),progress)
                else:
                    key='development';status='development_ready';result=develop(self.service,row['project_id'],row['view_id'],plan,progress)
                self.catalog.writable(row['project_id'])
            with self.catalog._db() as db:
                db.execute(f'UPDATE df_feature_studies SET status=?,{key}=?,{key}_sha256=?,error=NULL,updated_at=? WHERE study_id=?',
                    (status,json_text(result),content_sha(result),utcnow(),sid))
        except Exception as exc:
            LOG.exception('Feature study failed: %s',sid)
            error=str(exc)[:400] if isinstance(exc,FoundationError) else 'Study calculation failed; inspect system logs'
            with self.catalog._db() as db:db.execute("UPDATE df_feature_studies SET status='failed',error=?,updated_at=? WHERE study_id=?",(error,utcnow(),sid))
        return True
