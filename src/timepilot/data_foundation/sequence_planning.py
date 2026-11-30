"""Pre-origin diagnostics -> bounded executable development comparisons."""
from __future__ import annotations
from collections import Counter
from statistics import fmean
from pydantic import Field
from .contracts import Strict, FoundationError, content_sha
from .temporal import parse_time
from .temporal_analysis import TemporalAnalysisRequest, analyze
from .sequence_forecast import SequenceRequest, run, _advance

ENGINE='sequence-planning-2'

class SequencePlanRequest(Strict):
    template: SequenceRequest
    calibration_as_of: str=Field(min_length=10,max_length=80)

class SequenceComparisonRequest(Strict):
    plan: SequencePlanRequest
    expected_plan_sha256: str=Field(pattern=r'^[a-f0-9]{64}$')


def plan(service,pid,aid,vid,req:SequencePlanRequest):
    q=req.template
    if q.mode!='development_backtest' or not q.confirm_development_only:
        raise FoundationError('Planning requires development backtest, not final test or inference')
    if len(q.entities)>2 or len(q.origins)>3:
        raise FoundationError('Automatic comparison supports at most two entities and three origins')
    sem,source,_=service.semantic(pid,aid,vid,q.semantic_sha256)
    external_identity=None
    if q.future:
        binding=q.future
        _,ext_source,_=service.semantic(pid,binding.asset_id,binding.version_id,binding.semantic_sha256)
        external_identity={'asset_id':binding.asset_id,'version_id':binding.version_id,'semantic_sha256':binding.semantic_sha256,'source_sha256':ext_source['version']['data_sha256']}
    origin_times=[parse_time(t,sem.time_zone,name='origin') for t in q.origins]
    if origin_times!=sorted(set(origin_times)):raise FoundationError('Origins must be unique and increasing')
    first=origin_times[0];cutoff=parse_time(req.calibration_as_of,sem.time_zone,name='calibration cutoff')
    start=parse_time(q.history_start_at,sem.time_zone,name='history start')
    if not start<cutoff<first:raise FoundationError('Calibration cutoff must strictly precede first origin and follow history start')
    grid=[start]
    while grid[-1]<first:
        if len(grid)>=600:raise FoundationError('Calibration grid exceeds limit')
        grid.append(_advance(grid[-1],sem,q))
    if grid[-1]!=first:raise FoundationError('First origin not on reviewed grid')
    diagnostics=[];periods=Counter();lags=Counter();all_spectral=True
    for entity in q.entities or [None]:
        r=analyze(service,pid,aid,vid,TemporalAnalysisRequest(semantic_sha256=q.semantic_sha256,column=q.target,
             entity_value=entity,as_of=req.calibration_as_of,start_at=q.history_start_at,cadence=q.cadence,
             step_seconds=q.step_seconds,methods=['acf','pacf','periodogram','welch'],max_lag=min(24,max(1,(len(grid)-1)//3))),target_maturity=True)
        if parse_time(r['first_event_at'],sem.time_zone,name='first event')!=start:
            raise FoundationError('Calibration data does not begin at the reviewed grid start')
        by={m['method']:m for m in r['results']};acf=by['acf'];pacf=by['pacf'];spec=by['periodogram']
        # The decision rule has an explicit 10-decimal numerical resolution.
        # A raw floating-point report may differ by a few ULPs across BLAS runs.
        ac=[round(v,10) for v in acf.get('values',[])];pc=[round(v,10) for v in pacf.get('values',[])]
        lag_candidates=sorted(set(k for v in (ac,pc) for k in range(1,len(v)) if abs(v[k])>=.3),key=lambda k:(-max(abs(ac[k]) if k<len(ac) else 0,abs(pc[k]) if k<len(pc) else 0),k))[:4]
        seasonal=[]
        for peak in spec.get('peaks',[]):
            p=round(peak['period_steps'])
            if 2<=p<=min(24,len(ac)-1,r['rows_used']//3) and abs(peak['period_steps']-p)<=.20*p and round(peak['relative_power'],10)>=.10 and ac[p]>=.25:
                seasonal.append(p)
        seasonal=list(dict.fromkeys(seasonal))[:3];periods.update(seasonal);lags.update(lag_candidates)
        all_spectral=all_spectral and by['welch']['status']=='computed'
        diagnostics.append({'entity':entity,'analysis_sha256':r['analysis_sha256'],'series_sha256':r['series_sha256'],'source_sha256':r['source_sha256'],'rows_used':r['rows_used'],'last_event_at':r['last_event_at'],'max_available_at':max(row['available_at'] for row in r['source_rows']),
            'lag_candidates':lag_candidates,'seasonal_candidates':seasonal,'periodogram_peaks':spec.get('peaks',[]),'welch_status':by['welch']['status']})
    n=len(diagnostics);shared_periods=sorted(p for p,c in periods.items() if c==n);shared_lags=sorted(k for k,c in lags.items() if c==n)
    drafts=[]
    def add(id,reason,**updates):
        data=q.model_dump(mode='json');data.update(updates);candidate=SequenceRequest.model_validate(data)
        drafts.append({'id':id,'reason':reason,'request':candidate.model_dump(mode='json')})
    add('baseline','Recent-value baseline',models=['last_value'],historical_columns=[],future=None,spectral_features=False,seasonal_period=None)
    add('ridge_base','User-declared context and covariates',models=['multioutput_ridge'],spectral_features=False,seasonal_period=None)
    p=shared_periods[0] if shared_periods else None
    if p:
        add('seasonal','Period supported by all chosen calibration series',models=['seasonal_naive'],context_steps=max(q.context_steps,p),seasonal_period=p,historical_columns=[],future=None,spectral_features=False)
    # Conservative minimum per-entity fit budget; actual missing/late data
    # may still invalidate a candidate and are never filled.
    room=len(grid)-max(q.horizons)
    cap=min(48,(room+1)//2,room-19)
    chosen=max(q.context_steps,min(cap,max(16,q.context_steps,2*p if p else 0,2*max(shared_lags,default=0))))
    if chosen!=q.context_steps:
        add('ridge_window','Context candidate from calibration lags/periods; fit membership may differ',models=['multioutput_ridge'],context_steps=chosen,spectral_features=False,seasonal_period=None)
    if all_spectral and chosen>=16:
        add('ridge_spectral','Causal Welch features; compare with raw Ridge at same context',models=['multioutput_ridge'],context_steps=chosen,spectral_features=True,seasonal_period=None)
    result={'engine':ENGINE,'asset_id':aid,'version_id':vid,'request':req.model_dump(mode='json'),'diagnostics':diagnostics,
        'shared_seasonal_candidates':shared_periods,'shared_lag_candidates':shared_lags,'candidates':drafts,
        'feature_window_suggestions':[{'lag_steps':k,'lookback_seconds':k*q.step_seconds if q.step_seconds and k*q.step_seconds<=31536000 else None,'operators':['history_mean','history_median','history_mad'],'notice':'Window length suggestion, not exact k-step lag; natural-month windows use sequence context.'} for k in shared_lags],
        'scope':'development_only','external_identity':external_identity,'notice':'Pre-origin calibration; heuristic thresholds, no significance or prediction gain claim. Equal scoring rows; different context lengths can change training membership; undefined spectra fail the enhanced candidate. No automatic final test.'}
    # Separate the immutable execution contract from exact floating report bytes.
    # Full diagnostics remain auditable via analysis_sha256 and receipt_sha256.
    identity={'engine':ENGINE,'asset_id':aid,'version_id':vid,'source_sha256':source['version']['data_sha256'],
        'request':result['request'],'external_identity':external_identity,
        'calibration_members':[{'entity':d['entity'],'series_sha256':d['series_sha256'],'source_sha256':d['source_sha256'],
            'rows_used':d['rows_used'],'lag_candidates':d['lag_candidates'],'seasonal_candidates':d['seasonal_candidates'],
            'welch_status':d['welch_status']} for d in diagnostics],
        'shared_seasonal_candidates':shared_periods,'shared_lag_candidates':shared_lags,'candidates':drafts,
        'feature_window_suggestions':result['feature_window_suggestions']}
    result['plan_identity']=identity
    result['plan_sha256']=content_sha(identity)
    result['receipt_sha256']=content_sha(result)
    return result


def compare(service,pid,aid,vid,req:SequenceComparisonRequest,*,execution=None):
    if execution is not None:execution.check(True)
    p=plan(service,pid,aid,vid,req.plan)
    if p['plan_sha256']!=req.expected_plan_sha256:raise FoundationError('Plan changed; preview and confirm again')
    runs=[];reference=None;external_reference=None
    for c in p['candidates']:
        try:r=run(service,pid,aid,vid,SequenceRequest.model_validate(c['request']),**({'execution':execution} if execution is not None else {}))
        except (FoundationError,ValueError) as exc:
            runs.append({'id':c['id'],'status':'failed','reason':str(exc)[:500]});continue
        keys=sorted((x['entity'],x['origin_at'],x['target_at'],x['horizon'],x['actual_source_row'],x['actual']) for x in r['forecasts'])
        if reference is None:reference=keys
        if keys!=reference:raise FoundationError('Unequal evaluation rows; comparison blocked')
        if r['source_sha256']!=p['diagnostics'][0]['source_sha256']:raise FoundationError('Source changed between calibration and comparison')
        if r['future_source'] is not None:
            current=(r['future_source']['asset_id'],r['future_source']['version_id'],r['future_source']['source_sha256'],r['future_source']['semantic_sha256'])
            expected=p['external_identity']
            if expected is None or current!=(expected['asset_id'],expected['version_id'],expected['source_sha256'],expected['semantic_sha256']):
                raise FoundationError('External source changed since plan confirmation')
            if external_reference is None:external_reference=current
            if current!=external_reference:raise FoundationError('External source changed between candidate runs')
        runs.append({'id':c['id'],'status':'computed','result':r})
    computed={r['id']:r['result'] for r in runs if r['status']=='computed'}
    augmented=computed.get('ridge_spectral')
    parity=None
    if augmented:
        raw=computed.get('ridge_window',computed.get('ridge_base'))
        if raw and raw['request']['context_steps']==augmented['request']['context_steps']:
            parity=[f['training_evidence_sha256'] for f in raw['fits']]==[f['training_evidence_sha256'] for f in augmented['fits']]
            if not parity:raise FoundationError('Spectral ablation changed training membership')
    complete=all(r['status']=='computed' for r in runs)
    # Equal weight per predeclared horizon, common entities/origins and units.
    # This is a development ranking only; no deployable or final-tested winner.
    ranking=[]
    if complete:
        ranking=sorted(({'id':r['id'],'mean_horizon_mae':fmean(m['mae'] for m in r['result']['metrics'])} for r in runs),key=lambda r:(r['mean_horizon_mae'],r['id']))
    result={'engine':ENGINE,'plan':p,'runs':runs,'complete':complete,'development_ranking':ranking,'spectral_training_membership_equal':parity,'common_evaluation_sha256':content_sha(reference) if reference is not None else None,
        'notice':'Development comparison only. Equal-horizon mean MAE ranks only complete comparisons; no final or deployable winner. Failed candidates stay visible; training sample counts may differ. Independent final evaluation required.'}
    result['comparison_sha256']=content_sha(result);return result
