"""Descriptive feature drift and time-window monitoring for frozen forecasts.
Histogram counts are full population counts; KS uses a bounded deterministic
sample of observed values. No final holdout scores are reused as alert baseline.
"""
from __future__ import annotations
import math
from contextlib import closing
from datetime import timedelta
from pydantic import Field, model_validator
from .contracts import Strict, FoundationError, content_sha
from .service import utcnow

SAMPLE=4096
EDGES=(-3.,-2.,-1.,0.,1.,2.,3.)
EPS=0.5  # Jeffreys-style additive smoothing per bin, including missing

class Profile:
    def __init__(self,features,mean,scale,seed):
        import numpy as np
        self.features=list(features);self.mean=np.asarray(mean,float);self.scale=np.asarray(scale,float)
        if len(self.features)!=len(self.mean) or len(self.mean)!=len(self.scale) or not np.isfinite(self.mean).all() or not np.isfinite(self.scale).all() or (self.scale<=0).any():raise FoundationError('Invalid frozen profile parameters')
        self.rows=0;self.counts=np.zeros((len(features),len(EDGES)+2),dtype=np.int64)
        self.samples=[np.empty(0) for _ in features];self.keys=[np.empty(0) for _ in features]
        # Independent random streams per feature; partition size does not change sample membership.
        self.rng=[np.random.default_rng(seed+j) for j in range(len(features))]
    def add(self,x):
        import numpy as np
        a=np.asarray(x,float)
        if a.ndim!=2 or a.shape[1]!=len(self.features) or np.isinf(a).any():raise FoundationError('Invalid drift predictor batch')
        self.rows+=len(a)
        for j,rng in enumerate(self.rng):
            v=a[:,j];valid=np.isfinite(v);observed=v[valid];keys=rng.random(len(v))[valid]
            # The original training centering and scale define fixed common bins.
            with np.errstate(over='ignore',invalid='ignore',divide='ignore'):
                z=(observed-self.mean[j])/self.scale[j]
            self.counts[j,:-1]+=np.bincount(np.searchsorted(EDGES,z,side='right'),minlength=len(EDGES)+1)
            self.counts[j,-1]+=len(v)-len(observed)
            if len(keys):
                keys=np.concatenate((self.keys[j],keys));vals=np.concatenate((self.samples[j],observed))
                if len(keys)>SAMPLE:
                    idx=np.argpartition(keys,SAMPLE-1)[:SAMPLE];keys=keys[idx];vals=vals[idx]
                self.keys[j]=keys;self.samples[j]=vals


def compare(reference,current):
    import numpy as np
    if reference.features!=current.features or not np.array_equal(reference.mean,current.mean) or not np.array_equal(reference.scale,current.scale) or min(reference.rows,current.rows)<=0:raise FoundationError('Incompatible or empty drift cohorts')
    items=[]
    for j,name in enumerate(reference.features):
        a=reference.counts[j];b=current.counts[j]
        if int(a.sum())!=reference.rows or int(b.sum())!=current.rows:raise FoundationError('Drift cohort counts mismatch')
        # PSI uses equal proportions with a common smoothing floor rather than
        # interpreting sample size alone as a change in an empty bin.
        p0=a/reference.rows;q0=b/current.rows;floor=EPS/min(reference.rows,current.rows);p=(p0+floor)/(1+floor*len(a));q=(q0+floor)/(1+floor*len(b));psi=float(np.sum((q-p)*np.log(q/p)))
        am=float(a[-1]/reference.rows);bm=float(b[-1]/current.rows)
        av=reference.samples[j];bv=current.samples[j]
        ks=None
        if min(len(av),len(bv))>=20:
            values=np.unique(np.concatenate((av,bv)));a_cdf=np.searchsorted(np.sort(av),values,side='right')/len(av);b_cdf=np.searchsorted(np.sort(bv),values,side='right')/len(bv)
            ks=float(np.max(np.abs(a_cdf-b_cdf)))
        sufficient=min(reference.rows,current.rows)>=100
        flags=[]
        if sufficient:
            if psi>=.25:flags.append('psi')
            if ks is not None and ks>=.2:flags.append('ks')
            if abs(bm-am)>=.1:flags.append('missing_rate')
        items.append({'feature':name,'reference_counts':a.tolist(),'current_counts':b.tolist(),'psi':psi,'ks_d':ks,'ks_reference_sample':len(av),'ks_current_sample':len(bv),'reference_missing_rate':am,'current_missing_rate':bm,'missing_rate_change':bm-am,'sufficient':sufficient,'flags':flags})
    return {'reference_rows':reference.rows,'current_rows':current.rows,'standardized_bin_edges':list(EDGES),'bin_convention':'left closed/right open, outer tails, last bin missing; training centering and scale','psi_smoothing':'common proportion floor 0.5/min(cohort sizes), renormalized','ks_scope':'two-sample D on observed values; deterministic uniform sample up to 4096 per cohort/feature; no p-value','thresholds':{'psi':.25,'ks_d':.2,'absolute_missing_rate_change':.1,'min_rows':100,'min_ks_observed_sample':20},'items':items,'scope':'descriptive heuristics; temporal/entity dependence and seasonality not corrected; no causal or retraining decision'}


def build_training_reference(service,pid,model,req,dev,progress):
    from .partition_training import batches
    ref=Profile(model['features'],model['train_mean_x'],model['train_scale_x'],43001);meta=None
    for x,_,m in batches(service,pid,model['asset_id'],req,'train',lambda _,n,t:progress('profiling_training',n,t),active=False):
        if m is not None:meta=m
        else:ref.add(x)
    if meta is None or meta['membership_sha256']!=dev['train_membership_sha256'] or ref.rows!=dev['membership']['train']:raise FoundationError('Training drift membership mismatch')
    return ref,meta['membership_sha256']


def freeze_profile(ref,membership,model):
    # Server-private reference, never included in the downloadable model JSON.
    # Sorted samples make serialization deterministic across partition boundaries.
    import numpy as np
    return {'format':'training-drift-reference-v1','job_id':model['job_id'],
            'development_sha256':model['development_sha256'],'feature_manifest_sha256':model['feature_manifest_sha256'],
            'membership_sha256':membership,'features':ref.features,'mean':ref.mean.tolist(),
            'scale':ref.scale.tolist(),'rows':ref.rows,'edges':list(EDGES),'sample_limit':SAMPLE,
            'counts':ref.counts.tolist(),'samples':[np.sort(v).tolist() for v in ref.samples]}


def restore_profile(doc,model,dev):
    import numpy as np
    try:
        if (doc['format']!='training-drift-reference-v1' or doc['job_id']!=model['job_id']
            or doc['development_sha256']!=model['development_sha256'] or doc['feature_manifest_sha256']!=model['feature_manifest_sha256']
            or doc['membership_sha256']!=dev['train_membership_sha256'] or doc['rows']!=dev['membership']['train']
            or doc['features']!=model['features'] or doc['mean']!=model['train_mean_x'] or doc['scale']!=model['train_scale_x']
            or doc['edges']!=list(EDGES) or doc['sample_limit']!=SAMPLE):raise FoundationError('Frozen drift reference identity mismatch')
        ref=Profile(doc['features'],doc['mean'],doc['scale'],43001);ref.rows=doc['rows']
        if type(ref.rows) is not int or not 1<=ref.rows<=1_000_000:raise FoundationError('Invalid reference row count')
        counts=np.asarray(doc['counts']);samples=[np.asarray(v,float) for v in doc['samples']]
        if (counts.shape!=ref.counts.shape or counts.dtype.kind not in 'iu' or (counts<0).any() or (counts>ref.rows).any()
            or not np.all(counts.sum(axis=1)==ref.rows) or len(samples)!=len(ref.features)):
            raise FoundationError('Invalid frozen reference counts')
        for j,v in enumerate(samples):
            if v.ndim!=1 or len(v)!=min(SAMPLE,ref.rows-int(counts[j,-1])) or not np.isfinite(v).all():raise FoundationError('Invalid frozen reference sample')
        ref.counts=counts.astype(np.int64);ref.samples=samples
        return ref,doc['membership_sha256']
    except (KeyError,TypeError,ValueError,OverflowError) as exc:
        if isinstance(exc,FoundationError):raise
        raise FoundationError('Invalid frozen drift reference') from exc


def training_reference(service,pid,model,progress):
    import json
    import hashlib
    from .partition_training import PartitionTraining, PartitionTrainRequest
    from .partition_model_results import _load
    q=PartitionTraining(service);row=q._row(pid,model['job_id'],q._actor(pid,write=False));req=PartitionTrainRequest.model_validate(q._document(row,'request'))
    if row['status']!='completed' or row['request_sha256']!=model['request_sha256'] or row['asset_id']!=model['asset_id'] or req.features!=model['features'] or req.train_before!=model['train_before'] or req.final_from!=model['final_from']:raise FoundationError('Training profile does not match frozen model')
    dev=q._document(row,'development');folder,receipt=_load(service,pid,model['job_id'])
    if 'drift_reference_sha256' in receipt:
        try:
            path=folder/'drift-reference.json'
            if path.stat().st_size>16*1024**2:raise FoundationError('Frozen reference exceeds budget')
            raw=path.read_bytes()
            if hashlib.sha256(raw).hexdigest()!=receipt['drift_reference_sha256']:raise FoundationError('Frozen drift reference checksum mismatch')
            ref,membership=restore_profile(json.loads(raw),model,dev)
        except (OSError,ValueError) as exc:
            if isinstance(exc,FoundationError):raise
            raise FoundationError('Frozen drift reference unreadable') from exc
        progress('loading_training_profile',ref.rows,ref.rows)
        return ref,membership
    # Older completed assets stay immutable; no final cohort reopening.
    return build_training_reference(service,pid,model,req,dev,progress)


class MonitorWindow(Strict):
    evaluation_as_of: str=Field(max_length=80)
    target_before: str=Field(max_length=80)
    window_seconds: int=Field(ge=60,le=366*86400)
    min_matched: int=Field(default=30,ge=20,le=100000)
    min_coverage: float=Field(default=.8,gt=0,le=1)
    mae_ratio: float=Field(default=1.25,gt=1,le=10)
    @model_validator(mode='after')
    def clocks(self):
        from .partition_forecasts import _clock
        end=_clock(self.target_before)
        if end>_clock(self.evaluation_as_of):raise ValueError('Monitoring window must end before evaluation cutoff')
        try:end-timedelta(seconds=2*self.window_seconds)
        except OverflowError:raise ValueError('Monitoring range exceeds supported calendar') from None
        return self

class MonitorRequest(MonitorWindow):
    manifest_sha256: str=Field(pattern=r'^[a-f0-9]{64}$')

class CycleMonitorRequest(MonitorWindow):
    slot_from: str=Field(max_length=80)
    slot_through: str=Field(max_length=80)


def _report(queue,pid,assets,q,*,model_sha,cycle_slots=None):
    from .partition_forecasts import _clock
    from .forecast_workbench import Metrics
    import hashlib
    from .audit_index import audit_indices
    cutoff=_clock(q.evaluation_as_of);end=_clock(q.target_before);mid=end-timedelta(seconds=q.window_seconds);start=mid-timedelta(seconds=q.window_seconds)
    if cutoff>_clock(utcnow()):raise FoundationError('Monitoring cutoff cannot be in the future')
    if sum(d['rows'] for _,_,d in assets)>1_000_000:raise FoundationError('Monitoring asset row budget exceeded; choose fewer execution slots')
    groups={};overall=[Metrics(),Metrics()];evidence=hashlib.sha256();asset_refs=[];drifts=[];missing_clock_rows=0
    with queue.catalog._db() as cat,audit_indices(sum(d['rows'] for _,_,d in assets)) as indices:
        seen=indices('monitor-entity-target') if cycle_slots is not None else None
        cat.execute('BEGIN')
        for jid,folder,d in assets:
            if _clock(d['published_at'])>cutoff:raise FoundationError('Prediction asset was not published by monitoring cutoff')
            if d['identity']['model_sha256']!=model_sha:raise FoundationError('Monitoring model digest mismatch')
            asset_refs.append({'job_id':jid,'manifest_sha256':d['manifest_sha256'],'rows':d['rows']})
            if d.get('feature_drift'):drifts.append({'job_id':jid,'feature_drift':d['feature_drift']})
            with closing(queue._index(folder,d)) as db:
                missing_clock_rows+=db.execute("SELECT count(*) FROM predictions WHERE target_at IS NULL OR target_at=''").fetchone()[0]
                cur=db.execute('SELECT sample_id,entity_id,target_at,prediction FROM predictions WHERE target_at>=? AND target_at<? ORDER BY source_row',(start.isoformat(),end.isoformat()))
                while rows:=cur.fetchmany(500):
                    from .actual_revisions import as_of
                    actuals={sid:{k:r[k] for k in ('sample_id','actual','available_at','created_at','source_reference','actor')} for sid,r in as_of(cat,jid,rows,cutoff).items()}
                    for r in rows:
                        idx=int(_clock(r['target_at'])>=mid);key=r['entity_id'];record=actuals.get(r['sample_id']);a=record['actual'] if record else None
                        if cycle_slots is not None:
                            identity=(key,_clock(r['target_at']).isoformat())
                            if not seen.add_if_new(identity):raise FoundationError('Cycle monitoring would double count entity/target; narrow execution scope')
                        if record:evidence.update((content_sha({'job_id':jid,'actual':record})+'\n').encode())
                        if key not in groups:
                            if len(groups)>=2000:raise FoundationError('Monitoring group limit exceeded; use a smaller prediction scope')
                            groups[key]=[Metrics(),Metrics()]
                        overall[idx].add(r['prediction'],a);groups[key][idx].add(r['prediction'],a)
    def assess(metrics):
        old,new=(m.result() for m in metrics)
        for v in (old,new):v['coverage']=v['matched']/v['rows'] if v['rows'] else None
        ready=all(v['matched']>=q.min_matched and v['coverage']>=q.min_coverage for v in (old,new))
        ratio=None
        if ready and old['mae']>0:
            r=new['mae']/old['mae'];ratio=r if math.isfinite(r) else None
        deteriorated=bool(ready and new['mae']>old['mae'] and (old['mae']==0 or ratio is None or ratio>=q.mae_ratio))
        return {'previous':old,'recent':new,'mae_ratio':ratio,'zero_previous_mae':bool(ready and old['mae']==0),'sufficient':ready,'deteriorated':deteriorated}
    agg=assess(overall);by_entity=[{'entity_id':k,**assess(v)} for k,v in sorted(groups.items())]
    flagged=sorted({x['feature'] for d in drifts for x in d['feature_drift']['items'] if x['flags']})
    degraded=[g['entity_id'] for g in by_entity if g['deteriorated']]
    complete=cycle_slots is None or all(s['status']=='published' for s in cycle_slots)
    recommendation='insufficient_cycle_slots' if not complete else 'review_retraining' if agg['deteriorated'] or degraded else 'review_data_drift' if flagged else 'monitor' if agg['sufficient'] else 'insufficient_actuals'
    report={'model_sha256':model_sha,'assets':asset_refs,'evaluation_as_of':cutoff.isoformat(),'windows':{'previous_from':start.isoformat(),'recent_from':mid.isoformat(),'target_before':end.isoformat()},'criteria':{'min_matched':q.min_matched,'min_coverage':q.min_coverage,'mae_ratio':q.mae_ratio},'overall':agg,'entities':by_entity,'missing_target_clock_rows':missing_clock_rows,'actual_evidence_sha256':evidence.hexdigest(),'flagged_features':flagged,'degraded_entities':degraded,'recommendation':recommendation,'scope':'equal target-time windows; actuals registered and available by cutoff; descriptive drift for whole asset(s), not window-specific; review only, no automatic retraining or deployment'}
    if cycle_slots is None:
        report['manifest_sha256']=assets[0][2]['manifest_sha256'];report['feature_drift']=drifts[0]['feature_drift'] if drifts else None
    else:report.update(cycle_slots=cycle_slots,all_slots_published=complete,feature_drift=None,asset_drift=drifts)
    return {**report,'monitor_sha256':content_sha(report)}


def monitor(service,pid,jid,q):
    from .partition_forecasts import PartitionForecasts
    queue=PartitionForecasts(service);folder,d=queue._asset(pid,jid)
    if q.manifest_sha256!=d['manifest_sha256']:raise FoundationError('Forecast manifest changed')
    return _report(queue,pid,[(jid,folder,d)],q,model_sha=d['identity']['model_sha256'])


def cycle_monitor(service,pid,cid,q):
    from .forecast_cycles import ForecastCycles, CycleRequest
    from .partition_forecasts import _clock
    cycles=ForecastCycles(service);r=cycles._row(pid,cid,cycles._actor(pid,write=False));cfg=CycleRequest.model_validate(cycles._document(r,'request'));first=_clock(cfg.first_run_at)
    a,b,cutoff=map(_clock,(q.slot_from,q.slot_through,q.evaluation_as_of));step=timedelta(seconds=cfg.interval_seconds)
    if not first<=a<=b<=cutoff or (a-first)%step or (b-first)%step or (b-a)//step>=100:raise FoundationError('Select up to 100 aligned scheduled slots at or before evaluation cutoff')
    with cycles.catalog._db() as db:rows={x['due_at']:dict(x) for x in db.execute('SELECT * FROM df_cycle_slots WHERE cycle_id=? AND due_at>=? AND due_at<=?',(cid,a.isoformat(),b.isoformat()))}
    assets=[];slots=[];due=a
    while due<=b:
        key=due.isoformat();slot=rows.get(key);status='not_dispatched';job=None
        if slot and _clock(slot['updated_at'])<=cutoff:
            status=slot['status'];job=slot['job_id']
            if status=='dispatched':
                state=cycles.queue.get(pid,job);status=state['status']
                if state['request']!=cycles._document(slot,'request'):raise FoundationError('Cycle forecast request mismatch')
                if _clock(state['updated_at'])>cutoff:status='not_published_by_cutoff'
                elif status=='succeeded':
                    folder,d=cycles.queue._asset(pid,job)
                    if _clock(d['published_at'])<=cutoff:assets.append((job,folder,d));status='published'
                    else:status='not_published_by_cutoff'
        slots.append({'due_at':key,'status':status,'job_id':job});due+=step
    return _report(cycles.queue,pid,assets,q,model_sha=cfg.model_sha256,cycle_slots=slots)
