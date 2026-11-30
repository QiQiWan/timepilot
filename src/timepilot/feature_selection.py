"""Leakage-safe selection; all thresholds, correlations and ranks are fit on outer training rows.

The raw-only comparator is intentionally unchanged. Selection applies only to
newly engineered candidates and cannot discard required process baseline fields.
"""
from __future__ import annotations
import math
import numpy as np

# These are *ranking scores*, never IID significance tests on temporal folds.
RANK_METHODS={
    'univariate':{'title':'Pearson 绝对相关','scope':'training_fold_only','score':'absolute correlation','p_values':False},
    'quality_only':{'title':'仅质量筛选','scope':'training_fold_only','score':'none','p_values':False},
    'spearman':{'title':'Spearman 绝对秩相关','scope':'training_fold_only','score':'absolute rank correlation','p_values':False},
    'mutual_information':{'title':'互信息','scope':'training_fold_only','score':'nats; kNN or discrete estimator','p_values':False},
    'f_score':{'title':'F 统计量排序','scope':'training_fold_only','score':'univariate regression/ANOVA F','p_values':False},
    'chi_square_binary':{'title':'二值特征卡方关联分数','scope':'training_fold_only','score':'2x2 Pearson chi-square; binary X and Y only','p_values':False},
}


def _association(a,b,method,task_type,minimum):
    """Fit solely on pairwise-valid training points. Return score and evidence.

    Serial dependence invalidates IID p-values, so none are computed or used as
    selection thresholds. Estimation quality still requires outer validation.
    """
    good=np.isfinite(a)&np.isfinite(b);x=a[good];y=b[good];count=len(x)
    if count<minimum:return None,{'reason':'insufficient_paired_observations','n':count}
    if method=='quality_only':return 0.,{'n':count,'score_kind':'quality_only'}
    # Scale before scoring to avoid overflow and retain pairwise order.
    if method=='univariate':
        score=_abs_corr(x,y,minimum)
        return score,{'n':count,'score_kind':method,'score':score}
    classification=task_type=='binary_classification'
    if classification and (not np.isin(y,[0.,1.]).all() or min(np.bincount(y.astype(int),minlength=2))<3):
        return None,{'reason':'insufficient_binary_classes','n':count}
    original_distinct=(len(np.unique(x)),len(np.unique(y)))
    x=x/(float(np.abs(x).max()) or 1.);y=y/(float(np.abs(y).max()) or 1.)
    if min(original_distinct)<2:return None,{'reason':'constant_paired_values','n':count}
    if original_distinct!=(len(np.unique(x)),len(np.unique(y))):return None,{'reason':'normalization_precision_loss','n':count}
    if method=='spearman':
        from scipy.stats import rankdata
        score=_abs_corr(rankdata(x),rankdata(y),minimum)
    elif method=='mutual_information':
        from sklearn.feature_selection import mutual_info_classif,mutual_info_regression
        support,counts=np.unique(x,return_counts=True);distinct=len(support)
        if distinct==2 and min(counts)<4:
            return None,{'reason':'rare_binary_support','n':count}
        # Exact binary support is discrete; other heavily tied values need an
        # explicit discrete recipe instead of artificial kNN jitter.
        if distinct>2 and distinct<max(4,count//10):
            return None,{'reason':'heavily_tied_nonbinary_feature','n':count}
        if not classification and len(np.unique(y))<max(4,count//10):
            return None,{'reason':'heavily_tied_regression_target','n':count}
        func=mutual_info_classif if classification else mutual_info_regression
        try:score=float(func(x[:,None],y,discrete_features=[distinct==2],n_neighbors=3,random_state=42)[0])
        except ValueError:return None,{'reason':'mutual_information_not_estimable','n':count}
    elif method=='f_score':
        if classification:
            groups=[x[y==i] for i in (0,1)]
            total=float(sum(len(g)*(float(g.mean())-float(x.mean()))**2 for g in groups))
            within=float(sum(np.sum((g-g.mean())**2) for g in groups))
            score=total/(within/(count-2)) if within>0 else math.inf if total>0 else None
        else:
            corr=_abs_corr(x,y,minimum)
            score=(corr*corr)*(count-2)/(1-corr*corr) if corr is not None and corr<1 else math.inf if corr is not None else None
    elif method=='chi_square_binary':
        # No heuristic binning of signed/continuous measurements. Use an exact
        # 2x2 table including both absence and presence, not sklearn chi2's
        # weighted sums over arbitrary nonnegative physical measurements.
        if not classification or not np.isin(a[good],[0.,1.]).all():
            return None,{'reason':'requires_exact_binary_feature_and_label','n':count}
        observed=np.array([[np.sum((x==i)&(y==j)) for j in (0.,1.)] for i in (0.,1.)],dtype=float)
        expected=np.outer(observed.sum(1),observed.sum(0))/count
        if (expected<5).any():return None,{'reason':'sparse_expected_cells','n':count}
        score=float(np.sum((observed-expected)**2/expected))
    else:raise ValueError('未注册的特征排序方法')
    if score is None or math.isnan(score):return None,{'reason':'association_not_estimable','n':count}
    if math.isinf(score):return score,{'n':count,'score_kind':method,'score':None,'score_limit':'positive_infinity'}
    return score,{'n':count,'score_kind':method,'score':float(score)}


def _arr(data):
    a=np.asarray(data,dtype=np.float64)
    if a.ndim!=2:raise ValueError('特征矩阵必须为二维')
    return np.where(np.isfinite(a),a,np.nan)


def _abs_corr(a,b,minimum=16):
    good=np.isfinite(a)&np.isfinite(b)
    if int(good.sum())<minimum:return None
    x=a[good];y=b[good]
    if x.std()<1e-12 or y.std()<1e-12:return None
    v=float(np.corrcoef(x,y)[0,1])
    return abs(v) if math.isfinite(v) else None


def select_training_features(train, y, raw_names, candidate_names, policy, *, task_type):
    """Select derived features with training rows only; return absolute column indices.

    Raw columns are not ranked by target and are retained as the fixed baseline.
    Candidates with insufficient finite coverage / variance are removed, then
    training-only target association is used for deterministic ordering.
    """
    matrix=_arr(train)
    names=list(raw_names)+list(candidate_names)
    if len(names)!=matrix.shape[1] or len(names)!=len(set(names)):
        raise ValueError('候选矩阵与字段名称不匹配或存在重复')
    if matrix.shape[1]>1024 or matrix.size>12_000_000:
        raise ValueError('特征选择超过 1024 列或 1200 万单元资源限额')
    if len(matrix)<16:raise ValueError('训练折样本不足，无法稳定筛选特征')
    y=np.asarray(y,dtype=float)
    if len(y)!=len(matrix) or not np.isfinite(y).all():
        raise ValueError('筛选必须仅使用已确认且完整的训练标签')
    base_count=len(raw_names)
    if policy.rank_method=='mutual_information' and (len(matrix)>50000 or len(candidate_names)>128 or len(matrix)*len(candidate_names)>2000000):
        raise ValueError('互信息筛选预算为5万行、128候选、200万候选单元；请缩小训练区间或候选集合')
    if policy.rank_method=='chi_square_binary' and task_type!='binary_classification':
        raise ValueError('二值特征卡方关联仅适用于二分类任务')
    rejected=[];ranked=[]
    for j in range(base_count,len(names)):
        col=matrix[:,j];valid=np.isfinite(col)
        finite=int(valid.sum());miss=1-finite/len(col)
        if finite<policy.min_pair_observations or miss>policy.max_missing_fraction:
            rejected.append({'feature':names[j],'reason':'insufficient_coverage','missing_fraction':round(miss,6)});continue
        spread=float(col[valid].std())
        if not math.isfinite(spread) or spread<=policy.min_std:
            rejected.append({'feature':names[j],'reason':'constant_or_invalid','std':spread if math.isfinite(spread) else None});continue
        relevance,evidence=_association(col,y,policy.rank_method,task_type,policy.min_pair_observations)
        # Preserve the historical Pearson/quality behavior on degenerate pairs.
        # Opt-in statistical methods explicitly report ineligible candidates.
        if relevance is None and policy.rank_method not in ('univariate','quality_only'):
            rejected.append({'feature':names[j],**evidence,'missing_fraction':round(miss,6)});continue
        ranked.append((j,relevance or 0.0,miss,evidence))
    ranked.sort(key=lambda t:(-t[1],t[2],names[t[0]]))
    selected=[];scores=[]
    # Protect scientifically meaningful raw columns against duplicated derived outputs.
    raw_comparisons=[matrix[:,j] for j in range(base_count)]
    for j,association,miss,evidence in ranked:
        if len(selected)>=policy.max_selected:
            rejected.append({'feature':names[j],'reason':'budget_cap'});continue
        blocked=None
        for k,ref in enumerate([*raw_comparisons,*[matrix[:,idx] for idx in selected]]):
            corr=_abs_corr(matrix[:,j],ref,policy.min_pair_observations)
            if corr is not None and corr>=policy.max_abs_correlation:
                blocked={'feature':names[j], 'reason':'redundant',
                         'kept_field':names[k if k<base_count else selected[k-base_count]],
                         'abs_correlation':round(corr,6)}
                break
        if blocked:
            rejected.append(blocked);continue
        selected.append(j)
        scores.append({'feature':names[j],'rank':len(scores)+1,
                       'train_target_abs_corr':round(association,6) if policy.rank_method=='univariate' else None,
                       'association_evidence':evidence,
                       'missing_fraction':round(miss,6)})
    return {'scope':'outer_training_fold_only', 'training_rows':len(matrix),
        'raw_field_count':base_count,'candidate_count':len(candidate_names),
        'selected_indices':selected,'selected_features':[names[j] for j in selected],
        'ranks':scores,'rejected':rejected,'policy':policy.model_dump(),
        'rank_warning':'单变量关联分数仅用于训练折排序；不计算或使用独立样本显著性，不代表因果或最终预测贡献'}


def train_fold_diagnostics(train,columns,*,redundancy_abs_corr=.98,max_columns=100):
    """Legacy diagnostic-only API used by existing scripts and tests."""
    matrix=_arr(train)
    if matrix.shape[1]!=len(columns):raise ValueError('训练列数组与特征名称不匹配')
    if matrix.shape[1]>max_columns:raise ValueError('当前特征筛选列数超过资源预算')
    if len(matrix)<3:raise ValueError('特征筛选训练样本不足')
    if len(set(columns))!=len(columns):raise ValueError('重复特征名称')
    invalid=[];redundant=[];kept=[]
    for idx,name in enumerate(columns):
        good=matrix[:,idx][np.isfinite(matrix[:,idx])]
        if len(good)<3 or good.std()<1e-12:
            invalid.append(str(name));continue
        match=next(((columns[k],_abs_corr(matrix[:,idx],matrix[:,k],3))
                    for k in kept if (_abs_corr(matrix[:,idx],matrix[:,k],3) or 0)>=redundancy_abs_corr),None)
        if match:redundant.append({'field':str(name),'kept_field':str(match[0]),'correlation':match[1]})
        else:kept.append(idx)
    return {'scope':'training_fold_only','rows_scanned':len(matrix),
            'kept_fields':[str(columns[i]) for i in kept],
            'constant_or_invalid':invalid,'redundant':redundant,
            'threshold':redundancy_abs_corr,'selection_applied_to_model':False}
