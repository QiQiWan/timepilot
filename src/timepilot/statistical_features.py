"""Shared definitions for *causal history* statistics, not inferential tests.

Caller supplies only already visible same-entity observations. No global fitted
parameters or current/validation labels are ever required by these functions.
"""
from __future__ import annotations
import math
import numpy as np

WINDOW_STATISTICS={
    'history_diff': {'title':'最近两次可用历史观测差值','min_points':2,'unit':'source','formula':'latest visible value minus previous visible value; distinct event times; not a fixed lag'},
    'history_cv': {'title':'历史变异系数','min_points':2,'unit':'1','formula':'population_std/mean; nonnegative dimensionless measurements only; zero mean undefined'},
    'history_p90': {'title':'历史90%分位数','min_points':2,'unit':'source','formula':'linear empirical quantile q=0.90'},
    'history_mad': {'title':'历史中位绝对偏差','min_points':2,'unit':'source','formula':'median(abs(x-median(x))), unscaled'},
    'history_zero_fraction': {'title':'历史零值占比','min_points':1,'unit':'1','formula':'count(x==0)/valid_count'},
    'history_skew': {'title':'历史总体偏度','min_points':8,'unit':'1','formula':'mean(((x-mean)/population_std)^3)'},
    'history_excess_kurtosis': {'title':'历史超额峰度','min_points':20,'unit':'1','formula':'mean(((x-mean)/population_std)^4)-3'},
}


def minimum_points(operation, requested=1):
    return max(requested,WINDOW_STATISTICS.get(operation,{}).get('min_points',2 if operation in ('history_std','history_range') else 1))


def population_shape(values):
    """Moment conventions shared by full-column and causal-window profiles."""
    a=np.asarray(values,dtype=float)
    std=float(a.std(ddof=0))
    if not std>0:return None,None
    z=(a-float(a.mean()))/std
    return (float(np.mean(z**3)) if len(a)>=3 else None,
            float(np.mean(z**4)-3) if len(a)>=4 else None)


def evaluate_window(operation,numbers):
    """Returns None on a degenerate distribution; no zero substitution."""
    if len(numbers)<minimum_points(operation):return None
    a=np.asarray(numbers,dtype=float)
    if not np.isfinite(a).all():raise ValueError('History statistic needs finite inputs')
    if operation=='history_diff':
        v=float(a[0])-float(a[1])  # compiler supplies newest first
        if not math.isfinite(v):raise ValueError('Historical difference exceeds numeric range')
        return v
    if operation=='history_cv':
        if (a<0).any():return None
        scale=float(np.max(a))
        if scale==0:return None
        b=a/scale
        if len(np.unique(b))!=len(np.unique(a)):raise ValueError('History CV normalization merges distinct values')
        return float(np.std(b,ddof=0)/np.mean(b))
    if operation=='history_zero_fraction':return float(np.count_nonzero(a==0)/len(a))
    scale=float(np.max(np.abs(a))) or 1.
    scaled=a/scale
    if len(np.unique(scaled))!=len(np.unique(a)):
        raise ValueError('History statistic normalization merges distinct values')
    if operation=='history_p90':v=float(np.quantile(scaled,.9,method='linear'))*scale
    elif operation=='history_mad':v=float(np.median(np.abs(scaled-np.median(scaled))))*scale
    else:
        if len(np.unique(scaled))<3:return None
        skew,kurt=population_shape(scaled)
        if skew is None:return None
        if operation=='history_skew':v=skew
        elif operation=='history_excess_kurtosis':v=kurt
        else:raise ValueError('Unknown history statistic')
    if not math.isfinite(v):raise ValueError('History statistic exceeds supported range')
    return v
