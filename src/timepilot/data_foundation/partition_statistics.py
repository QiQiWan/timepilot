"""Exploratory numeric evidence from a bounded *training-only* sample.

Nominal p-values assume independent observations. Serial/entity dependence,
quantile-derived bins and repeated observations prevent confirmatory inference.
Holm adjustment controls the reported family under valid marginal p-values;
it does not repair invalid independence assumptions. Never gate features by p.
"""
from __future__ import annotations
import math
import warnings
import numpy as np
from scipy import stats
from sklearn.feature_selection import mutual_info_regression
from sklearn.tree import DecisionTreeRegressor

MAX_MI_ROWS = 5000
MAX_PERMUTATION_ROWS = 5000
SEED = 42


def _finite(v):
    return float(v) if math.isfinite(float(v)) else None


def _test(name, result, effect, null, **extra):
    return {'test':name,'statistic':_finite(result.statistic),'p_nominal':_finite(result.pvalue),
            'effect':_finite(effect),'null':null,'p_holm_nominal':None,**extra}


def _bin(v):
    # Quantile bins constructed on this sample. Duplicate edges collapse;
    # empty categories are removed by unique on the resulting codes.
    edges=np.unique(np.quantile(v,[0.,.25,.5,.75,1.]))
    return np.unique(np.searchsorted(edges[1:-1],v,side='right'),return_inverse=True)[1]


def evidence(x,y,names,usable,mean,scale):
    from .partition_auto_training import _standardize, _tree_input
    n=len(y);rng=np.random.default_rng(SEED)
    pick=np.sort(rng.choice(n,min(n,MAX_MI_ROWS),replace=False))
    z=_standardize(x,mean,scale); mi={}; perm={}; results=[]
    if usable and np.ptp(y)>0:
        # A constant subsample is not evidence of a nonzero MI. KNN MI is
        # descriptive (nats) after train-mean imputation, not a p-value.
        sub=[j for j in usable if np.ptp(z[pick,j])>0]
        if sub and np.ptp(y[pick])>0:
            vals=mutual_info_regression(z[pick][:,sub],y[pick],random_state=SEED,n_neighbors=3)
            mi={j:float(v) for j,v in zip(sub,vals)}
        # Model contribution diagnostic on training-only data. Disjoint
        # deterministic fit/probe samples; not a temporal generalization test.
        order=rng.permutation(n); split=max(1,int(n*.7)); fit=order[:split]; probe=order[split:split+MAX_PERMUTATION_ROWS]
        if len(fit)>=20 and len(probe)>=5:
            zz=_tree_input(z[:,usable]);ym=float(np.mean(y[fit]));ys=float(np.std(y[fit])) or 1.
            tree=DecisionTreeRegressor(max_depth=8,min_samples_leaf=20,random_state=SEED).fit(zz[fit],(y[fit]-ym)/ys)
            base=zz[probe].copy(); actual=y[probe];base_mae=float(np.mean(np.abs(tree.predict(base)*ys+ym-actual)))
            for k,j in enumerate(usable):
                changed=base.copy(); changed[:,k]=changed[rng.permutation(len(probe)),k]
                perm[j]=float(np.mean(np.abs(tree.predict(changed)*ys+ym-actual))-base_mae)
        else:fit=[];probe=[]
    else:fit=[];probe=[]
    for j,name in enumerate(names):
        mask=np.isfinite(x[:,j]); a=x[mask,j];b=y[mask];tests=[];skip=[]
        if len(a)<20 or np.ptp(a)==0 or np.ptp(b)==0:
            skip.append('insufficient_observed_pairs_or_constant')
        else:
            # Normalize to prevent intermediate overflow with large finite inputs.
            aa=(a-a.mean())/(a.std() or 1.);bb=(b-b.mean())/(b.std() or 1.)
            with warnings.catch_warnings():
                warnings.simplefilter('ignore',RuntimeWarning)
                p=stats.pearsonr(aa,bb);tests.append(_test('pearson',p,p.statistic,'zero linear correlation',effect_name='r'))
                s=stats.spearmanr(aa,bb);tests.append(_test('spearman',s,s.statistic,'zero rank correlation',effect_name='rho'))
                lo,hi=np.quantile(bb,[.25,.75]);low=aa[bb<=lo];high=aa[bb>=hi]
                if lo<hi and min(len(low),len(high))>=10:
                    pooled=math.sqrt(((len(low)-1)*low.var(ddof=1)+(len(high)-1)*high.var(ddof=1))/(len(low)+len(high)-2))
                    if low.var(ddof=1)+high.var(ddof=1)>0 and pooled>0:
                        t=stats.ttest_ind(high,low,equal_var=False);tests.append(_test('welch_t',t,(high.mean()-low.mean())/pooled,'equal means in upper/lower Y quartiles',effect_name='cohen_d',group_rows=[len(low),len(high)]))
                    else:skip.append('welch_zero_within_group_variance')
                    k=stats.ks_2samp(high,low,method='asymp');tests.append(_test('ks_2sample',k,k.statistic,'equal distributions in upper/lower Y quartiles',effect_name='D',group_rows=[len(low),len(high)]))
                else:skip.append('target_quartile_groups_not_separated')
                ai,bi=_bin(aa),_bin(bb);table=np.zeros((ai.max()+1,bi.max()+1),dtype=int);np.add.at(table,(ai,bi),1)
                if min(table.shape)>1:
                    chi=stats.chi2_contingency(table,correction=False)
                    if chi.expected_freq.min()>=5:
                        tests.append(_test('chi_square',chi,math.sqrt(chi.statistic/(len(a)*(min(table.shape)-1))),'independence of quantile-binned X and Y',effect_name='cramers_v',table_shape=list(table.shape),min_expected=float(chi.expected_freq.min())))
                    else:skip.append('chi_square_expected_count_below_5')
                else:skip.append('chi_square_degenerate_bins')
        # A non-finite test has no valid reported evidence; retain reason.
        if any(t['p_nominal'] is None or t['statistic'] is None or t['effect'] is None for t in tests):skip.append('non_finite_test')
        tests=[t for t in tests if all(t[k] is not None for k in ('p_nominal','statistic','effect'))]
        results.append({'feature':name,'observed_pairs':int(len(a)),'tests':tests,'skipped':skip,'mutual_information_nats':mi.get(j),'permutation_mae_increase':perm.get(j)})
    family=sorted([t for row in results for t in row['tests']],key=lambda t:t['p_nominal']);prev=0.
    for i,t in enumerate(family):
        prev=max(prev,min(1.,(len(family)-i)*t['p_nominal']));t['p_holm_nominal']=prev
    return {'features':results,'sample_rows':n,'mi_sample_rows':len(pick),'permutation_fit_rows':len(fit),'permutation_probe_rows':len(probe),
            'test_family_size':len(family),'scope':'training-only exploratory observed pairs; imputed X for MI and permutation only; nominal iid p-values, no significance gate; ties, dependence and adaptive bins limit inference',
            'correction':'Holm across all reported tests in this fold','permutation_scope':'single deterministic within-training fit/probe split; not temporal out-of-sample evidence'},mi,perm
