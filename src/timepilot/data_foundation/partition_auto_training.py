"""Bounded, deterministic auto regression on immutable temporal partitions.

Only training rows enter diagnostics, imputation, feature ranking and fitting.
All candidate scores use the same validation membership. Final evaluation uses
only the frozen winner and baseline. No executable serialization or remote data.
"""
from __future__ import annotations

import math
import numpy as np
from .contracts import FoundationError
from .partition_training import Moments, Scores, batches

METHOD = 'streamed_auto_regression_v1'
SAMPLE_LIMIT = 50_000
SEED = 42
MAX_CANDIDATES = 11  # baseline + up to 4 full + 4 reduced + SGD + tree


def _impute(x, mean):
    return np.where(np.isnan(x), mean, x)


def _standardize(x, mean, scale):
    z = (_impute(x, mean) - mean) / scale
    if not np.all(np.isfinite(z)):
        raise FoundationError('Non-finite standardized predictor')
    return z


def _tree_input(z):
    # sklearn trees predict using float32 inputs. Saturate finite extreme
    # shifted values before conversion; all learned thresholds are inside
    # the standardized training range.
    limit = np.finfo(np.float32).max
    return np.clip(z, -limit, limit).astype(np.float32)


def predict_model(model, x, mean, scale):
    """Replay numeric JSON only. Tree structure comes from a signed receipt."""
    kind = model['kind']
    if kind == 'mean':
        return np.full(len(x), model['intercept'], dtype=float)
    z = _standardize(x, mean, scale)[:, model['indices']]
    if kind in ('ridge', 'sgd'):
        return z @ np.asarray(model['coef_z']) + model['intercept']
    if kind != 'tree':
        raise FoundationError('Unknown frozen auto regression model')
    tree = model['tree']; z = _tree_input(z)
    left = np.asarray(tree['left'], dtype=int); right = np.asarray(tree['right'], dtype=int)
    feature = np.asarray(tree['feature'], dtype=int); threshold = np.asarray(tree['threshold'], dtype=float)
    value = np.asarray(tree['value'], dtype=float)
    node = np.zeros(len(x), dtype=int)
    for _ in range(model['max_depth'] + 1):
        active = np.flatnonzero(left[node] >= 0)
        if not len(active):
            return value[node]
        n = node[active]
        node[active] = np.where(z[active, feature[n]] <= threshold[n], left[n], right[n])
    if np.any(left[node] >= 0):
        raise FoundationError('Frozen tree exceeds its declared depth')
    return value[node]


def _feature_report(features, count, n, mean, cov, observed_sample, usable):
    rows = []
    target_var = max(float(cov[-1, -1]), 0.)
    for j, name in enumerate(features):
        var = max(float(cov[j,j]),0.)
        corr = float(np.clip(cov[j,-1]/(math.sqrt(var)*math.sqrt(target_var)), -1, 1)) if var>0 and target_var>0 else None
        v = observed_sample[:,j]; v = v[np.isfinite(v)]
        quantiles = skew = tail = None
        if len(v):
            q = np.quantile(v, [0.01,0.25,0.5,0.75,0.99]); quantiles = dict(zip(('p01','q25','median','q75','p99'), map(float,q)))
            iqr = q[3]-q[1]
            tail = float((q[4]-q[0])/iqr) if iqr>0 else None
            sd = v.std()
            if sd>0:skew=float(np.mean(((v-v.mean())/sd)**3))
        rows.append({'feature':name,'observed_rows':int(count[j]),'missing_rows':int(n-count[j]),'missing_rate':float(1-count[j]/n),
                     'observed_mean':float(mean[j]) if count[j] else None,'observed_std':math.sqrt(var*n/int(count[j])) if count[j] else None,
                     'imputed_pearson_with_target':corr,'quantile_sample_observed_rows':len(v),'sample_quantiles':quantiles,
                     'sample_skewness':skew,'sample_tail_to_iqr':tail,'eligible':j in usable,
                     'exclusion_reason':None if j in usable else ('all_missing' if count[j]==0 else 'constant_after_imputation')})
    return rows


def develop_auto(service,pid,aid,req,progress,*,entity_holdout=None,entity_validation_mode='heldout'):
    from functools import partial
    read=batches if entity_holdout is None else partial(batches,entity_holdout=entity_holdout,entity_validation_mode=entity_validation_mode)
    advanced=req.feature_strategy=='multi_strategy'
    budget=22 if advanced else MAX_CANDIDATES
    from sklearn.linear_model import SGDRegressor
    from sklearn.tree import DecisionTreeRegressor
    p = len(req.features); count=np.zeros(p,dtype=np.int64); total=np.zeros(p); train_meta=None
    # Pass 1: exact missing counts and observed means. No validation/final values.
    for x,y,meta in read(service,pid,aid,req,'train',lambda _,n,t:progress('train_profile',n,t)):
        if meta:train_meta=meta;continue
        count+=np.isfinite(x).sum(axis=0); total+=np.nansum(x,axis=0)
    counts=train_meta['counts']; n=counts['train']
    if min(counts[k] for k in ('train','validation','final'))<20:
        raise FoundationError('Each temporal split requires at least 20 eligible rows')
    mean=np.divide(total,count,out=np.zeros(p),where=count>0)
    if not np.all(np.isfinite(mean)):raise FoundationError('Non-finite training means')
    # Uniform without-replacement sample of training member ranks, independent
    # of physical partition size. Sample used for quantiles/skew and tree only.
    ranks=np.sort(np.random.default_rng(SEED).choice(n,size=min(n,SAMPLE_LIMIT),replace=False))
    sample_x=[];sample_y=[];mom=Moments();offset=0
    for x,y,meta in read(service,pid,aid,req,'train',lambda _,n,t:progress('train_statistics',n,t)):
        if meta:
            if meta!=train_meta:raise FoundationError('Training membership changed between passes')
            continue
        lo,hi=np.searchsorted(ranks,[offset,offset+len(y)])
        idx=ranks[lo:hi]-offset
        if len(idx):sample_x.append(x[idx].copy());sample_y.append(y[idx].copy())
        mom.add(np.column_stack((_impute(x,mean),y)));offset+=len(y)
    if offset!=n or mom.n!=n:raise FoundationError('Training profile row count mismatch')
    sx=np.concatenate(sample_x);sy=np.concatenate(sample_y)
    if len(sx)!=len(ranks):raise FoundationError('Training sample membership mismatch')
    cov=mom.scatter/n;var=np.maximum(np.diag(cov)[:-1],0.);scale=np.where(var>0,np.sqrt(var),1.)
    # Imputation and the centering vector are separately recorded. Exact
    # constant observed columns (including floating-point sum roundoff) are
    # detected from the observed standard deviation tolerance.
    usable=[j for j in range(p) if count[j]>0 and var[j]>0 and scale[j]>np.finfo(float).eps*abs(mean[j])*8]
    diag=_feature_report(req.features,count,n,mean,cov,sx,usable)
    rank=sorted(usable,key=lambda j:(-abs(diag[j]['imputed_pearson_with_target'] or 0.),req.features[j]))
    reduced=sorted(rank[:max(1,len(rank)//2)])
    subsets=[('all',usable)]+([('selected',reduced)] if reduced and reduced!=usable else [])
    statistical_evidence=None; ranks_by_strategy={'pearson':[req.features[j] for j in rank]}
    if advanced:
        from .partition_statistics import evidence
        statistical_evidence,mi,perm=evidence(sx,sy,req.features,usable,mean,scale)
        for name,values in [('mi',mi),('permutation',perm)]:
            ranked=sorted(usable,key=lambda j:(-values.get(j,-float('inf')),req.features[j]))
            ranks_by_strategy[name]=[req.features[j] for j in ranked]
            selection=sorted(ranked[:max(1,len(ranked)//2)])
            if values and selection and selection!=usable:subsets.append((name,selection))
    ymean=float(mom.mean[-1]);yscale=math.sqrt(max(float(cov[-1,-1]),0.)) or 1.
    models=[{'id':'mean_baseline','kind':'mean','indices':[],'intercept':ymean,'fit_rows':n}];skipped=[]
    for name,indices in subsets:
        if not indices:continue
        ix=np.asarray(indices);sc=scale[ix]
        gram=cov[np.ix_(ix,ix)]/np.outer(sc,sc);xy=cov[ix,-1]/sc
        for alpha in sorted(req.alphas):
            coef=np.linalg.solve(gram+alpha*np.eye(len(ix)),xy)
            # Preserve the center used by the frozen predictor despite tiny
            # imputation-mean/merged-mean floating-point differences.
            intercept=ymean+float(((mean[ix]-mom.mean[ix])/sc)@coef)
            if not np.all(np.isfinite(coef)) or not math.isfinite(intercept):raise FoundationError('Non-finite ridge parameters')
            models.append({'id':f'ridge_{name}_{alpha!r}','kind':'ridge','subset':name,'indices':indices,'alpha':alpha,'coef_z':coef.tolist(),'intercept':intercept,'fit_rows':n})
    if usable:
        # A single deterministic pass over ALL training rows. It is a bounded
        # SGD candidate, not an assertion of convergence. No validation tuning.
        sgd=SGDRegressor(loss='squared_error',penalty='l2',alpha=0.0001,learning_rate='invscaling',eta0=0.01,power_t=0.25,shuffle=False,random_state=SEED)
        sgd_error=None
        for x,y,meta in read(service,pid,aid,req,'train',lambda _,n,t:progress('train_incremental',n,t)):
            if meta:
                if meta!=train_meta:raise FoundationError('Incremental training membership changed')
                continue
            if sgd_error is None:
                try:sgd.partial_fit(_standardize(x,mean,scale)[:,usable],(y-ymean)/yscale)
                except (ValueError,FloatingPointError) as exc:sgd_error=type(exc).__name__
        if sgd_error is None:
            coef=sgd.coef_*yscale;intercept=float(sgd.intercept_[0]*yscale+ymean)
            if np.all(np.isfinite(coef)) and math.isfinite(intercept):
                models.append({'id':'sgd_all','kind':'sgd','indices':usable,'coef_z':coef.tolist(),'intercept':intercept,'fit_rows':n,'epochs':1,'alpha':0.0001})
            else:sgd_error='non_finite_parameters'
        if sgd_error:skipped.append({'id':'sgd_all','reason':sgd_error})
        # Use the same bounded training sample for all tree subsets.
        for subset,indices in (subsets if advanced else [('all',usable)]):
            try:
                tree=DecisionTreeRegressor(max_depth=8,min_samples_leaf=20,random_state=SEED).fit(_tree_input(_standardize(sx,mean,scale)[:,indices]),(sy-ymean)/yscale).tree_
                values=tree.value[:,0,0]*yscale+ymean
                if not np.all(np.isfinite(values)):raise ValueError('non-finite tree values')
                models.append({'id':'tree_'+subset,'kind':'tree',**({'subset':subset} if advanced else {}),'indices':indices,'fit_rows':len(sy),'max_depth':8,'min_samples_leaf':20,'sample_seed':SEED,
                               'tree':{'left':tree.children_left.tolist(),'right':tree.children_right.tolist(),'feature':tree.feature.tolist(),'threshold':tree.threshold.tolist(),'value':values.tolist()}})
            except (ValueError,FloatingPointError) as exc:skipped.append({'id':'tree_'+subset,'reason':type(exc).__name__})
    if len(models)>budget:raise FoundationError('Auto regression candidate budget exceeded')
    scores=[Scores() for _ in models]; valid_meta=None;invalid=set()
    for x,y,meta in read(service,pid,aid,req,'validation',progress):
        if meta:valid_meta=meta;continue
        for i,(m,score) in enumerate(zip(models,scores)):
            if i in invalid:continue
            try:
                pred=predict_model(m,x,mean,scale)
                if not np.all(np.isfinite(pred)):raise FoundationError('Non-finite validation prediction')
                score.add(y,pred)
            except (FloatingPointError,FoundationError):invalid.add(i)
    if valid_meta['counts']!=counts:raise FoundationError('Split membership changed between training and validation')
    candidates=[]
    for i,(model,score) in enumerate(zip(models,scores)):
        try:
            if i in invalid:raise FoundationError('Invalid candidate predictions')
            candidates.append({'model':model,'validation':score.result()})
        except FoundationError:
            if i==0:raise
            skipped.append({'id':model['id'],'reason':'non_finite_validation'})
    baseline=candidates[0]['validation']
    for c in candidates:
        c['validation_mae_gain']=baseline['mae']-c['validation']['mae']
        c['features']=[req.features[j] for j in c['model']['indices']]
    winner=min(candidates,key=lambda c:(c['validation']['mae'],len(c['features']),c['model']['id']))
    feature_comparison=[]
    for alpha in sorted(req.alphas):
        full=next((c for c in candidates if c['model']['id']==f'ridge_all_{alpha!r}'),None)
        sub=next((c for c in candidates if c['model']['id']==f'ridge_selected_{alpha!r}'),None)
        if full and sub:feature_comparison.append({'alpha':alpha,'full_mae':full['validation']['mae'],'selected_mae':sub['validation']['mae'],'selected_minus_full_mae':sub['validation']['mae']-full['validation']['mae']})
    strategy_comparison=[]
    if advanced:
        by_id={c['model']['id']:c for c in candidates}
        for c in candidates:
            m=c['model'];subset=m.get('subset')
            if not subset or subset=='all':continue
            full_id=f"ridge_all_{m['alpha']!r}" if m['kind']=='ridge' else 'tree_all'
            if full_id in by_id:
                full=by_id[full_id]['validation']['mae'];v=c['validation']['mae']
                strategy_comparison.append({'candidate_id':m['id'],'full_candidate_id':full_id,'features':c['features'],'full_mae':full,'subset_mae':v,'subset_minus_full_mae':v-full})
    return {'method':METHOD,'features':req.features,'train_before':req.train_before,'final_from':req.final_from,'membership':counts,
            'train_membership_sha256':train_meta['membership_sha256'],'validation_membership_sha256':valid_meta['membership_sha256'],
            'train_mean_y':ymean,'train_mean_x':mean.tolist(),'train_scale_x':scale.tolist(),'diagnostics':diag,
            'diagnostic_scope':'training mature labels only; Pearson after train-mean imputation; sample quantiles/skew/tail descriptive, not hypothesis tests',
            'diagnostic_sample_rows':len(sx),'diagnostic_sample_seed':SEED,'ranking':[req.features[j] for j in rank],
            'selected_features':[req.features[j] for j in reduced],'feature_comparison':feature_comparison,'candidates':candidates,'skipped_candidates':skipped,
            'candidate_budget':budget,**({'statistical_evidence':statistical_evidence,'rankings_by_strategy':ranks_by_strategy,'strategy_comparison':strategy_comparison} if advanced else {}),'validation_mean_baseline':baseline,'winner':winner,'refit':'none; frozen development winner',
            'final_labels_scored':False,'rows_scanned_per_pass':train_meta['rows_scanned'],'partition_count':train_meta['partition_count'],
            'missing_policy':'blank X only: frozen training mean; all-missing or constant training columns excluded; target must be finite numeric'}


def evaluate_auto(service,pid,aid,req,development,progress,*,sink=None):
    if req.mode!='auto':raise FoundationError('Auto development mode differs')
    mean=np.asarray(development['train_mean_x']);scale=np.asarray(development['train_scale_x']);score=Scores();base=Scores();meta_final=None
    model=development['winner']['model']
    for x,y,meta in batches(service,pid,aid,req,'final',progress,**({'row_callback':sink.capture} if sink is not None else {})):
        if meta:meta_final=meta;continue
        pred=predict_model(model,x,mean,scale);baseline=np.full(len(y),development['train_mean_y']);score.add(y,pred);base.add(y,baseline)
        if sink is not None:sink.add(y,pred,baseline)
    if meta_final['counts']!=development['membership']:raise FoundationError('Frozen split membership changed')
    return {'method':METHOD,'winner_id':model['id'],'final':score.result(),'mean_baseline':base.result(),
            'final_membership_sha256':meta_final['membership_sha256'],'rows_scanned':meta_final['rows_scanned'],
            'production_eligible':False,'scope':'internal chronological holdout; source labels are not externally blinded'}
