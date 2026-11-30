"""Model capabilities and bounded numerical adapters. No implicit model fallback.

Time and identity are verified by the owning data compiler before these numerical
adapters are called. Tabular tasks keep their existing approved worker contract.
"""
from __future__ import annotations
import importlib.util
from typing import Literal
import numpy as np

SequenceModel = Literal['last_value','seasonal_naive','damped_holt','multioutput_ridge','ets_additive','sarima','croston_sba']
LEGACY_SEQUENCE_MODELS = ('last_value','seasonal_naive','damped_holt','multioutput_ridge')
MODELS = {
    'last_value': dict(title='Last observation', training='none', future_x=False, min_context=3),
    'seasonal_naive': dict(title='Seasonal naive', training='none', future_x=False, min_context=3, seasonal=True),
    'croston_sba': dict(title='Croston SBA intermittent demand', training='per entity context; fixed smoothing', future_x=False, min_context=3, configuration={'alpha':0.1,'domain':'nonnegative demand','zero_history':'zero','initialization':'first positive size and elapsed periods from context start'}),
    'damped_holt': dict(title='Damped Holt trend (statsmodels)', training='per entity context', future_x=False, min_context=8),
    'multioutput_ridge': dict(title='Shared direct multi-output Ridge', training='pooled past windows; one output per horizon', future_x=True, min_context=3, historical_x=True, state_format='ridge-standard-scaler-json-v1'),
    'ets_additive': dict(title='Additive seasonal ETS (statsmodels)', training='per entity context', future_x=False, min_context=12, seasonal=True, min_cycles=3, configuration={'error':'add','trend':'add','seasonal':'add','damped_trend':False}),
    'sarima': dict(title='Seasonal ARIMA (statsmodels)', training='per entity context', future_x=False, min_context=12, seasonal=True, min_cycles=3, configuration={'order':[1,1,0],'seasonal_order':[1,0,0,'period'],'enforce_stationarity':True,'enforce_invertibility':True}),
}
TABLE_MODELS = (
    {'id':'tabular_ridge','title':'Ridge','task_kind':'tabular_regression','legacy_variant':'linear'},
    {'id':'tabular_logistic','title':'Logistic regression','task_kind':'tabular_classification','legacy_variant':'linear'},
    {'id':'tabular_random_forest','title':'Random forest','task_kind':'tabular_regression_or_classification','legacy_variant':'forest'},
)
FOUNDATION_MODELS = {
    'chronos2': {'title':'Chronos-2','repo':'amazon/chronos-2','package':'chronos-forecasting','module':'chronos','output':'quantile_median','license_reference':'Apache-2.0 (review exact snapshot)'},
    'tirex2': {'title':'TiRex-2','repo':'NX-AI/TiRex-2','package':'tirex-2','module':'tirex2','output':'quantile_median','license_reference':'Apache-2.0 (review exact snapshot)'},
}


def catalog():
    """Static capability contract, separate from runtime availability."""
    return ([{'id':k,**v,'input_schema':'reviewed_regular_sequence' if k!='multioutput_ridge' else 'reviewed_pooled_sequence_windows','task_kind':'sequence_forecast','execution_path':'sequence_forecast','supports_fit':k not in ('last_value','seasonal_naive'),'supports_frozen_inference':k=='multioutput_ridge','output_kind':'point','status':'implemented'} for k,v in MODELS.items()]
        +[{**v,'input_schema':'approved_tabular_task','execution_path':'model_task_worker','numerical_adapter':'timepilot.model_adapters.tabular.fit_predict_tabular','status':'legacy_worker_with_shared_adapter','supports_fit':True,'supports_frozen_inference':False,'output_kind':'numeric_or_binary_probability'} for v in TABLE_MODELS]
        +[{'id':k,**v,'input_schema':'regular_univariate_context','task_kind':'sequence_forecast','execution_path':'local_weight_acceptance_only','supports_fit':False,'supports_frozen_inference':False,'status':'pending_real_checkpoint_acceptance','output_kind':'quantile','historical_x':False,'future_x':False} for k,v in FOUNDATION_MODELS.items()])


def capabilities():
    result=[]
    for item in catalog():
        v=dict(item); key=v['id']
        if key in FOUNDATION_MODELS:
            installed=importlib.util.find_spec(v['module']) is not None
            v.update(available=False,package_present=installed,reason='Local weights/runtime acceptance and audited sequence integration pending; use offline acceptance script')
        else:
            needed='sklearn' if key=='multioutput_ridge' or key.startswith('tabular_') else 'statsmodels' if key in ('ets_additive','sarima','damped_holt') else 'numpy'
            installed=importlib.util.find_spec(needed) is not None
            v.update(available=installed,reason=None if installed else 'Missing dependency: '+needed)
        result.append(v)
    return result


def validate_sequence(model, context_steps, horizons, seasonal_period=None):
    if model not in MODELS:raise ValueError('Unknown or unavailable sequence model')
    spec=MODELS[model]
    if not 3<=context_steps<=48 or context_steps<spec['min_context']:raise ValueError(f'{model} requires at least {spec["min_context"]} context points (maximum 48)')
    if not horizons or len(set(horizons))!=len(horizons) or any(not isinstance(h,int) or not 1<=h<=12 for h in horizons):raise ValueError('Distinct horizons 1-12 required')
    if spec.get('seasonal') and (seasonal_period is None or not 2<=seasonal_period<=context_steps or context_steps<spec.get('min_cycles',1)*seasonal_period):
        raise ValueError(f'{model} requires seasonal period and at least {spec.get("min_cycles",1)} complete cycles in context')


def _finite(a, ndim):
    arr=np.asarray(a,dtype=float)
    if arr.ndim!=ndim or not arr.size or not np.isfinite(arr).all() or np.any(np.abs(arr)>1e100):raise ValueError('Invalid numeric input shape or magnitude')
    return arr


def predict_context(model, values, horizons, seasonal_period=None):
    """Only history, no evaluation labels. Explicitly select requested horizons."""
    vals=_finite(values,1);hs=list(horizons)
    validate_sequence(model,len(vals),hs,seasonal_period)
    if model=='last_value':return np.repeat(vals[-1],len(hs))
    if model=='seasonal_naive':return np.asarray([vals[-seasonal_period+(h-1)%seasonal_period] for h in hs])
    if model=='croston_sba':
        # One observation per regular period, including explicit zeros. This
        # estimates demand per period, not a forecast of the next event date.
        if np.any(vals<0):raise ValueError('Croston SBA requires nonnegative demand')
        events=np.flatnonzero(vals>0)
        if not len(events):return np.zeros(len(hs),dtype=float)
        alpha=0.1
        first=int(events[0]);size=float(vals[first]);interval=float(first+1);previous=first
        for index in events[1:]:
            index=int(index)
            size+=(float(vals[index])-size)*alpha
            interval+=(index-previous-interval)*alpha
            previous=index
        return np.repeat((1-alpha/2)*size/interval,len(hs))
    if model=='multioutput_ridge':raise ValueError('Ridge requires fitted window state')
    if np.ptp(vals)==0 and model in ('ets_additive','sarima'):raise ValueError('Degenerate constant sequence; choose an explicit baseline')
    try:
        if model=='damped_holt':
            from statsmodels.tsa.holtwinters import Holt
            fitted=Holt(vals,damped_trend=True,initialization_method='estimated').fit(optimized=True)
            converged=bool(fitted.mle_retvals.success)
        elif model=='ets_additive':
            from statsmodels.tsa.exponential_smoothing.ets import ETSModel
            fitted=ETSModel(vals,error='add',trend='add',seasonal='add',seasonal_periods=seasonal_period,initialization_method='estimated').fit(maxiter=300,disp=False)
            converged=bool(fitted.mle_retvals.get('converged',False))
        else:
            from statsmodels.tsa.statespace.sarimax import SARIMAX
            fitted=SARIMAX(vals,order=(1,1,0),seasonal_order=(1,0,0,seasonal_period),enforce_stationarity=True,enforce_invertibility=True).fit(maxiter=150,disp=False)
            converged=bool(fitted.mle_retvals.get('converged',False))
        if not converged:raise ValueError('optimizer did not converge')
        seq=_finite(fitted.forecast(max(hs)),1)
        if seq.shape!=(max(hs),):raise ValueError('Unexpected forecast shape')
        return seq[np.asarray(hs)-1]
    except (ValueError,RuntimeError,ArithmeticError,AttributeError,np.linalg.LinAlgError) as exc:
        title='Damped Holt' if model=='damped_holt' else model
        raise ValueError(f'{title} failed: {exc}') from exc


def fit_ridge(X,Y):
    from sklearn.linear_model import Ridge
    from sklearn.preprocessing import StandardScaler
    X=_finite(X,2);Y=_finite(Y,2)
    if len(X)!=len(Y):raise ValueError('Ridge training members mismatch')
    scaler=StandardScaler();xx=scaler.fit_transform(X);ridge=Ridge(alpha=1.0).fit(xx,Y)
    return ridge,scaler


def save_ridge_state(ridge,scaler):
    return {'format':'ridge-standard-scaler-json-v1','mean':scaler.mean_.tolist(),'scale':scaler.scale_.tolist(),'coef':ridge.coef_.tolist(),'intercept':ridge.intercept_.tolist()}


def predict_ridge(values,horizons,*,fitted=None,frozen=None):
    v=_finite(values,1)
    if (fitted is None)==(frozen is None):raise ValueError('Exactly one Ridge state is required')
    if frozen is None:
        ridge,scaler=fitted
        result=ridge.predict(scaler.transform([v]))[0]
    else:
        if frozen.get('format')!='ridge-standard-scaler-json-v1':raise ValueError('Invalid frozen Ridge format')
        mean=_finite(frozen['mean'],1);scale=_finite(frozen['scale'],1);coef=_finite(frozen['coef'],2);intercept=_finite(frozen['intercept'],1)
        if mean.shape!=v.shape or scale.shape!=mean.shape or coef.shape!=(len(horizons),len(v)) or intercept.shape!=(len(horizons),) or np.any(scale<=0):raise ValueError('Invalid frozen Ridge dimensions or parameters')
        result=coef@((v-mean)/scale)+intercept
    result=_finite(result,1)
    if result.shape!=(len(horizons),):raise ValueError('Ridge output shape mismatch')
    return result
