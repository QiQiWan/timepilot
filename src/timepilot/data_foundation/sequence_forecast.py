"""Bounded point-in-time multi-horizon forecasting on reviewed source assets.

Development rolling-origin evaluation and future inference are deliberately
separate from feature-study final holdout. No estimator receives evaluation Y.
"""
from __future__ import annotations
from collections import defaultdict
from datetime import timedelta
from typing import Literal
import math
import numpy as np
from pydantic import Field, model_validator
from .contracts import Strict, FoundationError, CalendarHorizon, content_sha
from .distributions import read_columns
from .forecast_calendar import calendar_target
from .temporal import parse_time, publication_clock, evidence_columns
from .temporal_analysis import _eligible_semantic
from timepilot.spectral_features import SPECTRAL_FEATURES, causal_spectral_features

ENGINE = 'sequence-forecast-2'
from timepilot.model_adapters import (MODELS, SequenceModel as Model, validate_sequence, predict_context, fit_ridge, save_ridge_state, predict_ridge, capabilities as adapter_capabilities, catalog as adapter_catalog)
MAX_GRID=600
MAX_ENTITIES=8
MAX_TRAIN=4800
MAX_SOURCE=100000

class FutureBinding(Strict):
    asset_id: str=Field(min_length=1,max_length=150)
    version_id: str=Field(min_length=1,max_length=150)
    semantic_sha256: str=Field(pattern=r'^[a-f0-9]{64}$')
    columns: list[str]=Field(min_length=1,max_length=2)
    scope: Literal['entity','global']

class SequenceRequest(Strict):
    semantic_sha256: str=Field(pattern=r'^[a-f0-9]{64}$')
    target: str=Field(min_length=1,max_length=256)
    entities: list[str]=Field(default_factory=list,max_length=MAX_ENTITIES)
    historical_columns: list[str]=Field(default_factory=list,max_length=2)
    history_start_at: str=Field(min_length=10,max_length=80)
    origins: list[str]=Field(min_length=1,max_length=5)
    cadence: Literal['fixed_seconds','month_start','month_end']='fixed_seconds'
    step_seconds: int|None=Field(default=None,ge=1,le=31536000)
    decision_delay_seconds: int=Field(default=0,ge=0,le=2678400)
    context_steps: int=Field(default=12,ge=3,le=48)
    horizons: list[int]=Field(default_factory=lambda:[1,3],min_length=1,max_length=12)
    seasonal_period: int|None=Field(default=None,ge=2,le=48)
    models: list[Model]=Field(default_factory=lambda:['last_value','multioutput_ridge'],min_length=1,max_length=6)
    spectral_features: bool=False
    future: FutureBinding|None=None
    mode: Literal['development_backtest','future_inference']='development_backtest'
    evaluation_as_of: str|None=Field(default=None,min_length=10,max_length=80)
    confirm_development_only: bool=False

    @model_validator(mode='after')
    def check(self):
        if (self.cadence=='fixed_seconds')!=(self.step_seconds is not None):raise ValueError('Specify seconds only for fixed cadence')
        if len(set(self.horizons))!=len(self.horizons) or any(not 1<=h<=12 for h in self.horizons):raise ValueError('Distinct horizons 1–12 required')
        if len(set(self.models))!=len(self.models) or len(set(self.entities))!=len(self.entities) or any(not e.strip() or len(e)>512 for e in self.entities):raise ValueError('Duplicate or invalid model/entity')
        for model in self.models:validate_sequence(model,self.context_steps,self.horizons,self.seasonal_period)
        if (len(set(self.historical_columns))!=len(self.historical_columns) or self.target in self.historical_columns
                or self.historical_columns and 'multioutput_ridge' not in self.models):raise ValueError('Distinct historical numeric X require Ridge and must exclude the target')
        if self.spectral_features and ('multioutput_ridge' not in self.models or self.context_steps<16):raise ValueError('Spectral features require Ridge and at least 16 regular historical points')
        if self.future and ('multioutput_ridge' not in self.models or len(set(self.future.columns))!=len(self.future.columns)):raise ValueError('Future variables require Ridge and distinct columns')
        if self.mode=='future_inference':
            if len(self.origins)!=1 or len(self.models)!=1 or self.evaluation_as_of is not None:raise ValueError('Inference requires one origin/model and no evaluation labels')
        elif not self.evaluation_as_of or not self.confirm_development_only:raise ValueError('Backtest requires explicit evaluation cutoff and development-only confirmation')
        return self


def capabilities(service,pid):
    service.catalog.get(pid)
    adapters=adapter_capabilities()
    return {'engine':ENGINE,'models':[v for v in adapters if v['id'] in MODELS], 'optional_models':[v for v in adapters if v['status']=='pending_real_checkpoint_acceptance'], 'spectral_features':[{'id':k,**v} for k,v in SPECTRAL_FEATURES.items()], 'limits':{'grid_steps':MAX_GRID,'entities':MAX_ENTITIES,'origins':5,'horizons':12,'context_steps':48}, 'scope':'development_backtest_or_unlabelled_future_inference'}


def context(service,pid,aid,vid):
    """Review-only selection metadata for the same source semantics as run()."""
    from .statistics import context as semantic_context
    result=semantic_context(service,pid,aid,vid)
    for rev in result['revisions']:
        sem,_,_=service.semantic(pid,aid,vid,rev['semantic_sha256'])
        targets=[];historical=[];future=[]
        for f in sem.fields:
            try:_field(sem,f.source_column)
            except FoundationError:continue
            info={'column':f.source_column,'unit':f.unit}
            if (_eligible_semantic(sem) and f.availability_role not in ('future_known','static')
                    and (f.availability_role!='postfact' and f.semantic_type!='label' or sem.label_mature_at)):
                targets.append(info)
                if f.semantic_type!='label' and f.availability_role in ('unspecified','observed'):historical.append(info)
            if (sem.confirmed and 'external' in sem.shapes and sem.record_mode in ('forecast','planned')
                    and sem.availability=='known_time' and sem.event_time and sem.issued_at
                    and f.availability_role=='future_known' and f.semantic_type!='label'):
                future.append(info)
        from .business_templates import CATALOG, suggestion
        rev.update(target_fields=targets,historical_fields=historical,future_fields=future,entity_namespace=sem.entity_namespace, business_templates=[suggestion(sem,k) for k in CATALOG if k!='equipment_failure'])
    return result


def _number(value):
    try:x=float(value)
    except (ValueError,TypeError,OverflowError):raise FoundationError('Required sequence value missing or invalid; no implicit imputation') from None
    if not math.isfinite(x) or abs(x)>1e100:raise FoundationError('Nonfinite or unsafe numeric magnitude')
    return x


def _field(sem,column):
    f=next((x for x in sem.fields if x.source_column==column),None)
    if not f or f.status!='confirmed' or column in evidence_columns(sem) or f.physical_type not in ('number','float','integer','decimal','duration') or f.semantic_type not in ('measurement','currency','percentage','label'):
        raise FoundationError('Choose reviewed numeric measurement/target, not identity or clock')
    return f


def _advance(t,sem,req):
    if req.cadence=='fixed_seconds':return t+timedelta(seconds=req.step_seconds)
    return calendar_target(t,sem.time_zone,CalendarHorizon(months=1,alignment=req.cadence))


def _read(service,pid,aid,vid,digest,sem,fields):
    columns=list(dict.fromkeys(c for c in [sem.event_time,sem.entity_key,sem.known_at,sem.consumer_received_at if sem.availability_clock=='consumer_visible' else None,sem.revision_known_at,sem.issued_at,sem.label_mature_at,*[f.source_column for f in fields],*[f.available_at_column for f in fields]] if c))
    source,_,_,values,_=read_columns(service,pid,aid,vid,columns,digest,max_rows=MAX_SOURCE,max_cells=1200000,max_bytes=64*1024*1024,resolve_reviewed=True)
    return source['version']['data_sha256'], (dict(zip(columns,r)) for r in zip(*(values[c] for c in columns)))


def _clock(row,sem,f,i,actual,*,use_label_maturity=True):
    event=parse_time(row[sem.event_time],sem.time_zone,name=f'row {i} event')
    stamps=[publication_clock(row,semantic=sem,row_id=f'row {i}')]
    if f.available_at_column:stamps.append(parse_time(row[f.available_at_column],sem.time_zone,name='field available'))
    if actual:
        stamps.append(event)
        if use_label_maturity and sem.label_mature_at:
            mature=parse_time(row[sem.label_mature_at],sem.time_zone,name='label mature')
            if mature<event:raise FoundationError('Label maturity precedes observation')
            stamps.append(mature)
    else:stamps.append(parse_time(row[sem.issued_at],sem.time_zone,name='forecast issued'))
    return event,max(stamps)


def panel_totals(forecasts, entities):
    """Complete entity cohorts, one model/origin/horizon/target at a time.

    Arithmetic sums only; caller must confirm the target is an additive
    quantity. They are not a hierarchy reconciliation or a global total.
    """
    groups=defaultdict(list)
    for r in forecasts:
        key=(r['model'],r['origin_at'],r['decision_at'],r['horizon'],r['target_at'])
        groups[key].append(r)
    result=[]
    expected=set(entities)
    for (model,origin,decision,horizon,target),rows in sorted(groups.items()):
        members=[r['entity'] for r in rows]
        if len(members)!=len(expected) or set(members)!=expected:
            raise FoundationError('Incomplete or duplicate panel total membership')
        paired=[r for r in rows if r.get('actual') is not None]
        pred=math.fsum(r['prediction'] for r in rows)
        actual=math.fsum(r['actual'] for r in paired) if paired else None
        pp=math.fsum(r['prediction'] for r in paired) if paired else None
        result.append({'model':model,'origin_at':origin,'decision_at':decision,'horizon':horizon,'target_at':target,
                       'entity_count':len(rows),'matched':len(paired),'prediction_sum':pred,
                       'paired_prediction_sum':pp,'actual_sum':actual,'net_error':pp-actual if paired else None})
    return result


def _safe_wape(errors, denominator):
    if not denominator:return None
    ratio=float(np.abs(errors).sum())/denominator
    return ratio if math.isfinite(ratio) else None


def run(service,pid,aid,vid,req:SequenceRequest,*,capture_fit=None,frozen=None,preflight=False,execution=None,frozen_evaluation=False):
    import sklearn, statsmodels
    if execution is not None:execution.check(True)
    service.catalog.get(pid)
    # Internal callers may use Pydantic model_copy; revalidate before execution.
    try:req=SequenceRequest.model_validate(req.model_dump(mode='json'))
    except ValueError as exc:raise FoundationError(str(exc)) from exc
    if frozen_evaluation and (frozen is None or capture_fit is not None or req.mode!='development_backtest'):
        raise FoundationError('Frozen evaluation requires explicit internal evaluation and frozen weights')
    if (capture_fit is not None or frozen is not None) and ((req.mode!='future_inference' and not frozen_evaluation) or req.models!=['multioutput_ridge']):
        raise FoundationError('Persistent Ridge requires a single future-inference origin/model')
    if preflight and (capture_fit is not None or frozen is not None):raise FoundationError('Preflight cannot persist or reuse weights')
    if capture_fit is not None and frozen is not None:raise FoundationError('Cannot fit and reuse weights together')
    sem,_,review=service.semantic(pid,aid,vid,req.semantic_sha256)
    if review.get('audit',{}).get('inference_target') is not None:
        raise FoundationError('Inference-only semantic review belongs to frozen tabular prediction, not sequence fitting')
    if not _eligible_semantic(sem):raise FoundationError('Require reviewed actual series/panel with explicit availability clock')
    field=_field(sem,req.target)
    if field.availability_role in ('future_known','static') or (field.availability_role=='postfact' or field.semantic_type=='label') and not sem.label_mature_at:
        raise FoundationError('Target must be an actual numeric observation or a mature observed label')
    history_fields=[_field(sem,c) for c in req.historical_columns]
    if any(f.semantic_type=='label' or f.availability_role not in ('observed','unspecified') for f in history_fields):
        raise FoundationError('Historical X must be reviewed nonlabel actual numeric measurements')
    if bool(sem.entity_key)!=bool(req.entities):raise FoundationError('Explicitly choose entities for panel, none for single series')
    entities=req.entities or ['']
    origins=[parse_time(x,sem.time_zone,name='origin') for x in req.origins]
    if origins!=sorted(set(origins)):raise FoundationError('Origins must be strictly increasing and unique')
    start=parse_time(req.history_start_at,sem.time_zone,name='history start')
    grid=[start];last=origins[-1]
    if start>origins[0]:raise FoundationError('History start follows origin')
    while grid[-1]<last:
        if len(grid)>=MAX_GRID:raise FoundationError('Forecast grid exceeds 600 history steps')
        grid.append(_advance(grid[-1],sem,req))
    if any(t not in grid for t in origins):raise FoundationError('Origin not on reviewed cadence grid')
    hs=sorted(req.horizons);maxh=max(hs)
    for _ in range(maxh):grid.append(_advance(grid[-1],sem,req))
    pos={t:i for i,t in enumerate(grid)}
    def decision(j):return grid[j]+timedelta(seconds=req.decision_delay_seconds)
    if any(decision(j)>=grid[j+min(hs)] for j in range(len(grid)-maxh)):raise FoundationError('Forecast target must be strictly after decision; shorten decision delay')
    cutoff=parse_time(req.evaluation_as_of,sem.time_zone,name='evaluation cutoff') if req.evaluation_as_of else None
    if cutoff and cutoff<grid[pos[last]+maxh]:raise FoundationError('Evaluation cutoff precedes requested targets')
    end=grid[-1] if cutoff else last
    sha,raw=_read(service,pid,aid,vid,req.semantic_sha256,sem,[field,*history_fields]);actual={};historical={}
    for i,row in enumerate(raw,1):
        if execution is not None and i%256==0:execution.check()
        e=row[sem.entity_key] if sem.entity_key else ''
        if e not in entities:continue
        t=parse_time(row[sem.event_time],sem.time_zone,name='event')
        if t<start or t>end:continue
        if t not in pos:raise FoundationError('Off-grid actual observation; no automatic resampling')
        _,a=_clock(row,sem,field,i,True);key=(e,pos[t])
        if key in actual:raise FoundationError('Duplicate actual entity/time; supply reviewed historical observations')
        actual[key]=(row[req.target],a,i)
        for f in history_fields:
            _,clock=_clock(row,sem,f,i,True,use_label_maturity=False)
            historical[e,pos[t],f.source_column]=(row[f.source_column],clock,i)
    ext=defaultdict(list);ext_meta=None
    if req.future:
        b=req.future;es,_,_=service.semantic(pid,b.asset_id,b.version_id,b.semantic_sha256)
        if not es.confirmed or 'external' not in es.shapes or es.record_mode not in ('forecast','planned') or es.availability!='known_time' or not es.event_time or not es.issued_at:
            raise FoundationError('Future X needs reviewed issued forecast/plan, not actual/scenario data')
        if b.scope=='entity' and (not sem.entity_key or not es.entity_key or es.entity_namespace!=sem.entity_namespace) or b.scope=='global' and es.entity_key:
            raise FoundationError('Future X scope/namespace mismatch; no implicit entity mapping')
        ef=[_field(es,c) for c in b.columns]
        if any(f.availability_role!='future_known' or f.semantic_type=='label' for f in ef):raise FoundationError('Future X fields must explicitly be future_known and not labels')
        esha,raw=_read(service,pid,b.asset_id,b.version_id,b.semantic_sha256,es,ef)
        ext_meta={'asset_id':b.asset_id,'version_id':b.version_id,'semantic_sha256':b.semantic_sha256,'source_sha256':esha,'units':{f.source_column:f.unit for f in ef}}
        for i,row in enumerate(raw,1):
            if execution is not None and i%256==0:execution.check()
            e=row[es.entity_key] if es.entity_key else ''
            if b.scope=='entity' and e not in entities:continue
            t=parse_time(row[es.event_time],es.time_zone,name='external target')
            if t not in pos:continue
            issued=parse_time(row[es.issued_at],es.time_zone,name='issued')
            for f in ef:
                _,a=_clock(row,es,f,i,False)
                versions=ext[e,pos[t],f.source_column]
                if len(versions)>=128:raise FoundationError('At most 128 forecast vintages per entity/target/field')
                versions.append((issued,a,i,row[f.source_column]))
    def get_actual(e,j,when):
        r=actual.get((e,j))
        return r if r and r[1]<=when else None
    def context(e,j):
        if j+1<req.context_steps:return None
        records=[get_actual(e,k,decision(j)) for k in range(j-req.context_steps+1,j+1)]
        if any(r is None for r in records):return None
        if field.semantic_type=='label' and field.availability_role=='postfact' and grid[j]>=decision(j):return None
        return records
    def past_x(e,j):
        records=[historical.get((e,k,col)) for k in range(j-req.context_steps+1,j+1) for col in req.historical_columns]
        return records if all(r is not None and r[1]<=decision(j) for r in records) else None
    def future(e,j):
        if not req.future:return []
        records=[];b=req.future
        for h in hs:
            for col in b.columns:
                visible=[r for r in ext[e if b.scope=='entity' else '',j+h,col] if r[0]<=decision(j) and r[1]<=decision(j)]
                if not visible:return None
                latest=max((r[0],r[1]) for r in visible);matches=[r for r in visible if r[:2]==latest]
                if len(matches)!=1:raise FoundationError('Ambiguous visible forecast revisions at same issuance/availability')
                records.append(matches[0])
        return records
    def vector(ctx,past,ex):
        hist=[_number(r[0]) for r in ctx]
        spectral=causal_spectral_features(hist) if req.spectral_features else []
        return hist+[_number(r[0]) for r in past]+[_number(r[3]) for r in ex]+spectral
    def past_evidence(past,j):return [{'column':col,'event_at':grid[k].isoformat(),'source_row':r[2],'available_at':r[1].isoformat()} for (k,col),r in zip([(k,c) for k in range(j-req.context_steps+1,j+1) for c in req.historical_columns],past)]
    def ctx_evidence(ctx):return [{'source_row':r[2],'available_at':r[1].isoformat()} for r in ctx]
    def ext_evidence(ex):return [{'horizon':h,'column':col,'source_row':r[2],'issued_at':r[0].isoformat(),'available_at':r[1].isoformat()} for (h,col),r in zip([(h,c) for h in hs for c in (req.future.columns if req.future else [])],ex)]
    forecasts=[];fits=[]
    for origin in origins:
        j=pos[origin];when=decision(j);ridge=None;scaler=None;fit_receipt=None;isolated_state=None
        if execution is not None:execution.check(True)
        if 'multioutput_ridge' in req.models and frozen is None:
            X=[];Y=[];train_evidence=[];excluded={'missing_context':0,'missing_historical_x':0,'missing_future_x':0,'unavailable_target':0}
            for k in range(req.context_steps-1,j):
                if execution is not None:execution.check()
                for e in entities:
                    if k+maxh>j:excluded['unavailable_target']+=1;continue
                    labels=[get_actual(e,k+h,when) for h in hs]
                    if any(r is None for r in labels):excluded['unavailable_target']+=1;continue
                    ctx=context(e,k)
                    if ctx is None:excluded['missing_context']+=1;continue
                    past=past_x(e,k)
                    if past is None:excluded['missing_historical_x']+=1;continue
                    ex=future(e,k)
                    if ex is None:excluded['missing_future_x']+=1;continue
                    try:vec=vector(ctx,past,ex)
                    except ValueError as exc:
                        # Preserve the raw-model training membership: if a spectral
                        # feature is undefined, fail the augmented candidate instead
                        # of silently selecting a different set of training windows.
                        raise FoundationError('Invalid causal spectral/sequence feature in training window: '+str(exc)) from exc
                    X.append(vec);Y.append([_number(r[0]) for r in labels])
                    train_evidence.append({'entity':e,'origin':grid[k].isoformat(),'decision_at':decision(k).isoformat(),'context':ctx_evidence(ctx),'historical':past_evidence(past,k),'future':ext_evidence(ex),'labels':ctx_evidence(labels)})
            if len(X)<max(20,req.context_steps) or len(X)>MAX_TRAIN:raise FoundationError('Ridge requires 20/context_steps to 4800 complete historical windows with mature targets')
            if not preflight:
                if execution is None:ridge,scaler=fit_ridge(X,Y)
                else:isolated_state=execution.ridge(X,Y)
            fit_receipt={'origin_at':origin.isoformat(),'decision_at':when.isoformat(),'model':'multioutput_ridge','train_windows':len(X),'excluded':excluded,'training_evidence_sha256':content_sha(train_evidence),'max_label_available_at':max(r['available_at'] for v in train_evidence for r in v['labels']),'input_width':len(X[0]),'output_width':len(hs),'alpha':1.0,'spectral_features':list(SPECTRAL_FEATURES) if req.spectral_features else []}
            fits.append(fit_receipt)
            if capture_fit is not None:
                capture_fit.append({**(isolated_state if isolated_state is not None else save_ridge_state(ridge,scaler)),'fit':fit_receipt,'training_matrix_sha256':content_sha({'X':X,'Y':Y})})
        for e in entities:
            ctx=context(e,j)
            if ctx is None:raise FoundationError(f'Incomplete or late context at forecast origin for entity {e!r}')
            vals=np.asarray([_number(r[0]) for r in ctx]);past=past_x(e,j) if 'multioutput_ridge' in req.models else [];ex=future(e,j) if 'multioutput_ridge' in req.models else []
            if past is None:raise FoundationError(f'Missing or late historical X at forecast origin for entity {e!r}')
            if ex is None:raise FoundationError(f'Missing issued future X at forecast origin for entity {e!r}')
            for model in req.models:
                if preflight:
                    # Exactly the same context and training members; never invoke a numerical estimator.
                    if model=='multioutput_ridge':
                        try:vector(ctx,past,ex)
                        except ValueError as exc:raise FoundationError(str(exc)) from exc
                    elif model in ('ets_additive','sarima') and np.ptp(vals)==0:
                        raise FoundationError('Degenerate constant sequence; choose an explicit baseline')
                    for h in hs:
                        target=grid[j+h]
                        if cutoff:
                            label=get_actual(e,j+h,cutoff)
                            if label is None:raise FoundationError('Incomplete/missing/late backtest target at evaluation cutoff; no selective scoring')
                            _number(label[0])
                        forecasts.append(dict(entity=e,model=model,origin_at=origin.isoformat(),decision_at=when.isoformat(),horizon=h,target_at=target.isoformat()))
                    continue
                try:
                    if model=='multioutput_ridge':
                        vec=vector(ctx,past,ex)
                        state=frozen if frozen is not None else isolated_state
                        pred=predict_ridge(vec,hs,fitted=(ridge,scaler) if state is None else None,frozen=state)
                    else:pred=execution.context(model,vals,hs,req.seasonal_period) if execution is not None else predict_context(model,vals,hs,req.seasonal_period)
                except (ValueError,ImportError) as exc:raise FoundationError(str(exc)) from exc
                for h,p in zip(hs,pred):
                    p=_number(p)
                    out={'entity':e,'model':model,'origin_at':origin.isoformat(),'decision_at':when.isoformat(),'horizon':h,'target_at':grid[j+h].isoformat(),'prediction':p,'context':ctx_evidence(ctx),'historical_x':past_evidence(past,j) if model=='multioutput_ridge' else [],'future_x':ext_evidence(ex) if model=='multioutput_ridge' else [],'spectral_features':dict(zip(SPECTRAL_FEATURES,vec[-2:])) if model=='multioutput_ridge' and req.spectral_features else {}}
                    forecasts.append(out)
    selected_adapters=[v for v in adapter_catalog() if v['id'] in req.models]
    adapter_contract={'schema_version':'model-adapters-v1','models':selected_adapters}
    adapter_contract['sha256']=content_sha(adapter_contract)
    if preflight:
        receipt={'engine':ENGINE,'adapter_contract':adapter_contract,'status':'ready_to_fit','request':req.model_dump(mode='json'),'asset_id':aid,'version_id':vid,'source_sha256':sha,'semantic_sha256':req.semantic_sha256,'future_source':ext_meta,'unit':field.unit,'training_windows':fits,'prediction_members':forecasts,'prediction_count':len(forecasts),'notice':'Input and clock validation only; no estimator fitted, no forecast or metric, convergence and resource gates remain.'}
        receipt['preflight_sha256']=content_sha(receipt)
        return receipt
    # Evaluation targets are accessed only after all predictions are computed.
    # Later rolling origins may legitimately train on previously matured labels.
    metrics=[]
    if cutoff:
        for r in forecasts:
            y=get_actual(r['entity'],pos[parse_time(r['target_at'],sem.time_zone,name='target')],cutoff)
            if y is None:raise FoundationError('Incomplete/missing/late backtest target at evaluation cutoff; no selective scoring')
            r.update(actual=_number(y[0]),actual_source_row=y[2],actual_available_at=y[1].isoformat())
        for model in req.models:
            for h in hs:
                subset=[r for r in forecasts if r['model']==model and r['horizon']==h]
                errors=np.array([r['prediction']-r['actual'] for r in subset]);denom=sum(abs(r['actual']) for r in subset)
                by_entity=[]
                for entity in entities:
                    rows=[r for r in subset if r['entity']==entity]
                    errs=np.array([r['prediction']-r['actual'] for r in rows]);d=sum(abs(r['actual']) for r in rows)
                    by_entity.append({'entity':entity,'n':len(rows),'mae':float(np.mean(np.abs(errs))),'rmse':float(np.sqrt(np.mean(errs**2))),'bias':float(np.mean(errs)),'wape':_safe_wape(errs,d)})
                metrics.append({'model':model,'horizon':h,'n':len(errors),'mae':float(np.mean(np.abs(errors))),'rmse':float(np.sqrt(np.mean(errors**2))),
                    'bias':float(np.mean(errors)),'wape':_safe_wape(errors,denom),'wape_reason':None if _safe_wape(errors,denom) is not None else 'zero_actual_denominator' if not denom else 'nonfinite_ratio',
                    'entity_macro_mae':float(np.mean([v['mae'] for v in by_entity])),'entities':by_entity})
    result={'engine':ENGINE,'adapter_contract':adapter_contract,'mode':req.mode,'request':req.model_dump(mode='json'),'asset_id':aid,'version_id':vid,'source_sha256':sha,'semantic_sha256':req.semantic_sha256,'future_source':ext_meta,'unit':field.unit,'historical_units':{f.source_column:f.unit for f in history_fields},'backend':{'numpy':np.__version__,'sklearn':sklearn.__version__,'statsmodels':statsmodels.__version__},'fits':fits,'forecasts':forecasts,'metrics':metrics,'panel_totals':panel_totals(forecasts,entities),'panel_totals_scope':'arithmetic sums of selected entity cohort only; use only for additive targets; never sum across forecast origins or horizons','notice':'Development rolling origins only; not a final holdout. Inference refits from eligible history, no persistent deployment artifact. No uncertainty intervals or automatic model selection.'}
    if frozen is not None:
        result['model_execution']='frozen_weights_no_refit'
        result['notice']='Frozen Ridge weights; no model fitting or evaluation labels. Model reuse is not independent test evidence.'
        if frozen_evaluation:
            result['evaluation_scope']='frozen_internal_validation'
            result['notice']='Frozen weights, later internal evaluation labels only after prediction. Not an external blind test.'
    if execution is not None:execution.check(True)
    result['result_sha256']=content_sha(result)
    return result
