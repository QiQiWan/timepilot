"""Shared Welch diagnostics and causal features over declared regular grids.

Frequencies are cycles per sample step, including natural-month grids. These
features do not estimate physical Hz for calendar sampling. No gap imputation.
"""
from __future__ import annotations
import numpy as np
from scipy import signal

SPECTRAL_FEATURES = {
    'welch_spectral_entropy': {'title':'Welch 归一化谱熵','unit':'1','minimum':16,'formula':'-sum(p*log(p))/log(number of positive-frequency bins)'},
    'welch_low_frequency_fraction': {'title':'Welch 低频能量占比','unit':'1','minimum':16,'formula':'sum(p[f<=0.125 cycles/step])'},
}


def welch_spectrum(values):
    x=np.asarray(values,dtype=float)
    if x.ndim!=1 or len(x)<16 or not np.isfinite(x).all():
        raise ValueError('Welch requires at least 16 finite regular samples')
    scale=float(np.max(np.abs(x))) or 1.
    z=x/scale
    if len(np.unique(z))!=len(np.unique(x)):
        raise ValueError('Welch normalization merges distinct values')
    segment=min(32,len(z));overlap=segment//2
    f,p=signal.welch(z,fs=1.,window='hann',nperseg=segment,noverlap=overlap,detrend='linear',scaling='density')
    f,p=f[1:],p[1:];total=float(p.sum())
    if total<=1e-24 or not np.isfinite(total):raise ValueError('No resolvable detrended positive-frequency energy')
    mass=p/total;positive=mass[mass>0]
    entropy=float(np.clip(-np.sum(positive*np.log(positive))/np.log(len(mass)),0,1))
    return {'frequency_cycles_per_step':f.tolist(),'relative_power':mass.tolist(),
            'spectral_entropy':entropy,'low_frequency_fraction':float(np.clip(mass[f<=.125].sum(),0,1)),
            'low_frequency_cutoff_cycles_per_step':.125,'nperseg':segment,'noverlap':overlap,
            'window':'hann','detrend':'linear','frequency_resolution':1/segment}


def causal_spectral_features(values):
    s=welch_spectrum(values)
    return [s['spectral_entropy'],s['low_frequency_fraction']]
