"""Bounded single-series diagnostics, with explicit cadence and inference limits.

No fitted values from this exploratory module enter a TaskView or model. The
caller must verify clocks, regular spacing, identities and numeric precision.
"""
from __future__ import annotations
import math
import warnings
from typing import Literal
import numpy as np
from scipy import signal
from .spectral_features import welch_spectrum

VERSION = 'tp-temporal-analysis-1.1'
MAX_POINTS = 10000
MAX_LAG = 48
METHODS = {
    'acf': {'title':'自相关 ACF','minimum':8,'kind':'descriptive','assumptions':'等间隔序列；趋势与季节性可能造成高相关，非因果或预测收益。'},
    'pacf': {'title':'偏自相关 PACF','minimum':16,'kind':'descriptive','assumptions':'等间隔、近似平稳序列；Yule-Walker MLE，候选滞后不代表模型阶数。'},
    'ljung_box': {'title':'Ljung–Box 序列相关检验','minimum':30,'kind':'inference','null_hypothesis':'指定阶数以内的自相关系数均为零','assumptions':'等间隔、近似平稳序列；原序列诊断，未扣除拟合模型自由度；渐近卡方。'},
    'adf': {'title':'ADF 单位根检验','minimum':40,'kind':'inference','null_hypothesis':'序列存在单位根','assumptions':'指定常数/趋势项；AIC 选择有界差分滞后；结构突变和短样本会影响检验。'},
    'kpss': {'title':'KPSS 平稳性检验','minimum':40,'kind':'inference','null_hypothesis':'序列围绕指定常数或确定性趋势平稳','assumptions':'指定常数/趋势；有界 Newey–West 截断滞后；表格 p 值仅提供区间边界。'},
    'periodogram': {'title':'周期图','minimum':16,'kind':'descriptive','assumptions':'等间隔；线性去趋势；频率单位为每采样步，谱峰仅为候选周期。'},
    'welch': {'title':'Welch 功率谱与谱熵','minimum':16,'kind':'descriptive','assumptions':'等间隔；Hann 窗、线性去趋势、半重叠；相对正频率能量，以采样步解释。'},
    'robust_mad': {'title':'MAD 稳健离群候选','minimum':8,'kind':'descriptive','assumptions':'全区间中位数及未缩放 MAD；稳健 Z 阈值3.5；趋势和工况变化可能触发候选，不自动清洗。'},
    'block_bootstrap_mean': {'title':'循环分块 Bootstrap 均值区间','minimum':32,'kind':'inference','assumptions':'近似平稳、弱依赖序列；预先确定块长；399次固定种子循环块重采样，百分位区间仅供探索。'},
    'cusum': {'title':'CUSUM 均值变化候选','minimum':24,'kind':'descriptive','assumptions':'全区间中心化累计和绝对值的最大内部位置；两端至少8点；仅为变化候选，不提供显著性或因果判断。'},
    'stl': {'title':'STL 趋势季节分解','minimum':24,'kind':'descriptive','assumptions':'明确整数周期且至少三个完整周期；稳健双侧平滑，仅供回顾性分析。'},
}
TemporalMethod = Literal['acf','pacf','ljung_box','adf','kpss','periodogram','stl','welch','robust_mad','block_bootstrap_mean','cusum']


def _float(value):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError('统计结果不可表示为有限数值')
    return value


def _backend():
    try:
        import statsmodels
        from statsmodels.tsa import stattools
        from statsmodels.tsa.seasonal import STL
        from statsmodels.stats.diagnostic import acorr_ljungbox
    except ImportError as exc:
        raise ValueError('时序分析需要安装当前 requirements.txt 中的 statsmodels') from exc
    return statsmodels, stattools, STL, acorr_ljungbox


def backend_version():
    return _backend()[0].__version__


def _series(a):
    return [_float(x) for x in a]


def analyze_series(values, methods, *, max_lag=24, regression='c', seasonal_period=None, alpha=.05, block_length=8):
    """No silent lag clamping; expose the exact effective parameters per method.

    All p-values are exploratory marginal diagnostics, not a jointly corrected
    family. ADF/KPSS have distinct nulls and are not interchangeable votes.
    """
    if not methods or len(set(methods)) != len(methods) or set(methods)-METHODS.keys():
        raise ValueError('选择不同的已注册时序分析方法')
    if not 1 <= max_lag <= MAX_LAG or regression not in ('c','ct') or not 0 < alpha < 1:
        raise ValueError('非法滞后、趋势项或显著性参数')
    if not isinstance(block_length,int) or not 2<=block_length<=256:raise ValueError('Bootstrap block length must be 2–256')
    if seasonal_period is not None and not 2 <= seasonal_period <= 365:
        raise ValueError('STL 周期必须在2–365采样步之间')
    x=np.asarray(values,dtype=np.float64)
    if x.ndim!=1 or len(x)>MAX_POINTS or not np.isfinite(x).all():
        raise ValueError('需要有限的一维序列，最多10000点')
    if len(x)<8:raise ValueError('时序统计分析至少8个有效连续观测')
    # Scaling protects moment/spectral computations while preserving time-series
    # statistics. Fail closed when float precision changes observed distinctions.
    scale=float(np.abs(x).max()) or 1.
    z=x/scale
    if len(np.unique(x))!=len(np.unique(z)):
        raise ValueError('归一化导致原始观测精度合并')
    varying=bool(np.ptp(z)>1e-13)
    sm,tools,STL,lb=_backend()
    results=[]
    for method in methods:
        meta=METHODS[method]
        out={'method':method,**meta,'n':len(x),'status':'not_applicable','p_value':None}
        if len(x)<meta['minimum']:
            out['reason']=f"至少需要 {meta['minimum']} 点";results.append(out);continue
        if not varying:
            out['reason']='常量或近常量序列，统计量不可靠';results.append(out);continue
        try:
            with warnings.catch_warnings(record=True) as seen:
                warnings.simplefilter('always')
                if method=='acf':
                    if max_lag>=len(z):raise ValueError('ACF 滞后必须小于样本数')
                    vals=tools.acf(z,nlags=max_lag,fft=True,adjusted=False,missing='raise')
                    out.update(lag=list(range(len(vals))),values=_series(vals),estimator='biased autocovariance / lag-0 autocovariance',max_lag=max_lag)
                elif method=='pacf':
                    if max_lag>=len(z)//2:raise ValueError('PACF 滞后必须小于样本数的一半')
                    vals=tools.pacf(z,nlags=max_lag,method='ywm')
                    out.update(lag=list(range(len(vals))),values=_series(vals),estimator='yule_walker_mle',max_lag=max_lag)
                elif method=='ljung_box':
                    if max_lag>len(z)//5:raise ValueError('Ljung–Box 需保守限制滞后不超过样本数的1/5')
                    r=lb(z,lags=[max_lag],model_df=0,return_df=True).iloc[0]
                    out.update(statistic=_float(r['lb_stat']),p_value=_float(r['lb_pvalue']),max_lag=max_lag,degrees_of_freedom=max_lag,model_df=0)
                elif method=='adf':
                    if max_lag>min(24,len(z)//2-(2 if regression=='ct' else 1)-1):raise ValueError('ADF 最大滞后需符合样本与趋势项要求且不超过24')
                    stat,p,used,nobs,critical,ic=tools.adfuller(z,maxlag=max_lag,regression=regression,autolag='AIC')
                    out.update(statistic=_float(stat),p_value=_float(p),max_lag=max_lag,used_lag=int(used),effective_n=int(nobs),critical_values={k:_float(v) for k,v in critical.items()},regression=regression,autolag='AIC',information_criterion=_float(ic))
                elif method=='kpss':
                    if max_lag>min(24,len(z)//5):raise ValueError('KPSS 截断滞后不超过24且不超过样本数的1/5')
                    stat,p,used,critical=tools.kpss(z,regression=regression,nlags=max_lag)
                    out.update(statistic=_float(stat),p_value=_float(p),used_lag=int(used),regression=regression,critical_values={k:_float(v) for k,v in critical.items()},p_value_bound='upper' if p==.01 else 'lower' if p==.1 else 'interpolated')
                elif method=='periodogram':
                    freq,power=signal.periodogram(z,fs=1.,detrend='linear',window='boxcar',scaling='spectrum')
                    freq=freq[1:];power=power[1:];total=float(power.sum())
                    # Reject tiny numerical spectra from perfectly linear series.
                    if total<=1e-24:raise ValueError('去趋势后无足够频谱能量')
                    peaks=signal.find_peaks(power)[0].tolist()
                    if len(power)>1:
                        if power[0]>power[1]:peaks.append(0)
                        if power[-1]>power[-2]:peaks.append(len(power)-1)
                    ranked=sorted(set(peaks),key=lambda i:(-power[i],i))[:8]
                    out.update(frequency_cycles_per_step=_series(freq),relative_power=_series(power/total),
                               peaks=[{'frequency_cycles_per_step':_float(freq[i]),'period_steps':_float(1/freq[i]),'relative_power':_float(power[i]/total)} for i in ranked],
                               frequency_resolution=1/len(z),detrend='linear',window='boxcar',note='谱峰不是周期显著性检验；月度周期以自然月步数解释')
                elif method=='welch':
                    out.update(welch_spectrum(x))
                elif method=='robust_mad':
                    median=float(np.median(z));mad=float(np.median(np.abs(z-median)))
                    if mad<=1e-15:raise ValueError('MAD is zero or too small; no valid robust score')
                    scores=.6744897501960817*(z-median)/mad
                    ids=np.flatnonzero(np.abs(scores)>3.5)
                    out.update(median=_float(median*scale),mad=_float(mad*scale),threshold=3.5,
                               candidate_count=int(len(ids)),candidate_indices=ids[:100].tolist(),
                               candidate_scores=_series(scores[ids[:100]]),indices_zero_based=True,retrospective_only=True)
                elif method=='block_bootstrap_mean':
                    if len(z)<4*block_length:raise ValueError('At least four complete blocks required')
                    rng=np.random.default_rng(42710);n=len(z);blocks=(n+block_length-1)//block_length
                    means=[];offsets=np.arange(block_length)
                    for _ in range(399):
                        starts=rng.integers(0,n,size=blocks)
                        indices=((starts[:,None]+offsets)%n).ravel()[:n]
                        means.append(float(np.mean(z[indices])))
                    ci=np.quantile(means,[alpha/2,1-alpha/2])*scale
                    out.update(mean=_float(np.mean(z)*scale),confidence_level=1-alpha,
                               confidence_interval=_series(ci),bootstrap_reps=399,block_length=block_length,
                               method_variant='circular_block_percentile',random_seed=42710,
                               note='Approximate interval conditional on stationarity/weak dependence and declared block length; not a test')
                elif method=='cusum':
                    sums=np.cumsum(z-z.mean());std=float(z.std())
                    candidate=int(8+np.argmax(np.abs(sums[7:len(z)-8])))
                    out.update(split_after_count=candidate,before_mean=_float(np.mean(z[:candidate])*scale),
                               after_mean=_float(np.mean(z[candidate:])*scale),
                               max_abs_standardized_cusum=_float(abs(sums[candidate-1])/(std*np.sqrt(len(z)))),retrospective_only=True)
                elif method=='stl':
                    if seasonal_period is None or len(z)<max(24,3*seasonal_period):raise ValueError('STL 需要显式周期及至少三个完整周期（且至少24点）')
                    if len(z)*seasonal_period>1000000:raise ValueError('STL 点数与周期乘积上限100万；请选择更短区间')
                    # Bounded deterministic robust STL; values returned in source units.
                    fit=STL(z,period=seasonal_period,robust=True).fit()
                    out.update(period_steps=seasonal_period,robust=True,trend=_series(fit.trend*scale),seasonal=_series(fit.seasonal*scale),residual=_series(fit.resid*scale),retrospective_only=True)
                out['warnings']=[str(w.message)[:500] for w in seen][:10]
            if out['p_value'] is not None:
                p=out['p_value'];bound=out.get('p_value_bound')
                out['reject_null']=None if ((bound=='upper' and alpha<p) or (bound=='lower' and alpha>=p)) else bool(p<=alpha)
                out['alpha']=alpha
            out['status']='computed'
        except (ValueError,OverflowError,np.linalg.LinAlgError,FloatingPointError) as exc:
            out={'method':method,**meta,'n':len(x),'status':'not_applicable','p_value':None,'reason':str(exc)[:500]}
        results.append(out)
    return results
