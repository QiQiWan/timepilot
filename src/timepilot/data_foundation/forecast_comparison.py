"""Read-only comparison of two frozen forecasts on the same reviewed cohort.

Only identical business members with identical registered actual evidence are
scored. This is monitoring evidence, not a new training holdout or promotion.
"""
from __future__ import annotations

import hashlib
from contextlib import closing
from itertools import zip_longest
from pydantic import Field, model_validator
from .contracts import Strict, FoundationError, content_sha
from .service import utcnow, json_text
from .partition_forecasts import PartitionForecasts, _clock
from .forecast_workbench import Metrics, _contract


class ForecastComparisonRequest(Strict):
    reference_job_id: str = Field(pattern=r'^[a-f0-9]{64}$')
    reference_manifest_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    candidate_job_id: str = Field(pattern=r'^[a-f0-9]{64}$')
    candidate_manifest_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    evaluation_as_of: str = Field(max_length=80)
    min_matched: int = Field(default=30,ge=20,le=1_000_000)
    min_coverage: float = Field(default=.8,gt=0,le=1)

    @model_validator(mode='after')
    def distinct(self):
        if self.reference_job_id==self.candidate_job_id:
            raise ValueError('Select two different frozen forecast jobs')
        _clock(self.evaluation_as_of)
        return self


def _sources(identity):
    # Review records can be independently issued for different frozen recipes;
    # the physical data versions and confirmed semantic identities must agree.
    return {a:{k:r[k] for k in ('asset_id','version_id','source_sha256','contract_identity','inference_target','rows')}
            for a,r in identity['source_refs'].items()}


def _actuals(cat,jid,rows,cutoff):
    from .actual_revisions import as_of
    return {sid:(r['actual'],_clock(r['available_at']).isoformat(),r['source_reference'],_clock(r['first_available_at']).isoformat()) for sid,r in as_of(cat,jid,rows,cutoff).items()}



def _chunks(cursor,n=500):
    while rows:=cursor.fetchmany(n):
        yield rows


def compare_forecasts(service,pid,q):
    queue=PartitionForecasts(service)
    left,ld=queue._asset(pid,q.reference_job_id)
    right,rd=queue._asset(pid,q.candidate_job_id)
    if (ld['manifest_sha256'],rd['manifest_sha256'])!=(q.reference_manifest_sha256,q.candidate_manifest_sha256):
        raise FoundationError('Forecast manifest changed; refresh selection')
    cutoff=_clock(q.evaluation_as_of)
    if cutoff>_clock(utcnow()):raise FoundationError('Comparison cutoff in future')
    if any(_clock(d['published_at'])>cutoff for d in (ld,rd)):
        raise FoundationError('Both forecasts must have been published by comparison cutoff')
    li,ri=ld['identity'],rd['identity'];lr,rr=li['request'],ri['request']
    if li['model_sha256']==ri['model_sha256']:
        raise FoundationError('Choose distinct frozen model versions')
    if _contract(service,pid,lr['model_job_id'],li['model_sha256'])!=_contract(service,pid,rr['model_job_id'],ri['model_sha256']):
        raise FoundationError('Forecast target, unit or time contract differs')
    if (_sources(li)!=_sources(ri) or ld['rows']!=rd['rows'] or
        any(_clock(lr[k])!=_clock(rr[k]) for k in ('decision_from','decision_before','as_of'))):
        raise FoundationError('Comparison requires identical source snapshots, decision window and data cutoff')
    metrics=[Metrics(),Metrics()];membership=hashlib.sha256();evidence=hashlib.sha256()
    wins=ties=losses=only_left=only_right=prospective=seen=0
    latest_published=max(_clock(ld['published_at']),_clock(rd['published_at']))
    # Both immutable indexes are checksum-verified; the actuals query uses a
    # single catalog read transaction, so concurrent backfill cannot split cohorts.
    with closing(queue._index(left,ld)) as a,closing(queue._index(right,rd)) as b,queue.catalog._db() as cat:
        cat.execute('BEGIN')
        sql='SELECT sample_id,source_row,business_key,entity_id,decision_at,target_at,prediction FROM predictions ORDER BY source_row'
        for xs,ys in zip_longest(_chunks(a.execute(sql)),_chunks(b.execute(sql))):
            if xs is None or ys is None or len(xs)!=len(ys):raise FoundationError('Forecast member count differs')
            aa=_actuals(cat,q.reference_job_id,xs,cutoff);bb=_actuals(cat,q.candidate_job_id,ys,cutoff)
            for x,y in zip(xs,ys):
                k=lambda r:(r['source_row'],r['business_key'],r['entity_id'],r['decision_at'],r['target_at'])
                key=k(x)
                if key!=k(y) or not all(key[1:]):raise FoundationError('Forecast business membership or target clock differs')
                seen+=1;membership.update((json_text(key)+'\n').encode())
                al=aa.get(x['sample_id']);ar=bb.get(y['sample_id']);actual=None
                if al is not None and ar is not None:
                    if al!=ar:raise FoundationError('Conflicting actual evidence on the same business member')
                    actual=al[0];evidence.update((json_text([key,al[:3] if al[3]==al[1] else al])+'\n').encode())
                    if _clock(al[3])>latest_published:prospective+=1
                    e1,e2=abs(x['prediction']-actual),abs(y['prediction']-actual)
                    wins+=int(e2<e1);ties+=int(e2==e1);losses+=int(e2>e1)
                elif al is not None:only_left+=1
                elif ar is not None:only_right+=1
                metrics[0].add(x['prediction'],actual);metrics[1].add(y['prediction'],actual)
    if seen!=ld['rows']:raise FoundationError('Comparison index row count mismatch')
    ref,candidate=[m.result() for m in metrics];matched=ref['matched'];coverage=matched/seen
    sufficient=matched>=q.min_matched and coverage>=q.min_coverage
    delta=candidate['mae']-ref['mae'] if matched else None
    if not sufficient:recommendation='insufficient_paired_actuals'
    elif prospective!=matched:recommendation='review_retrospective_evidence'
    elif delta<0:recommendation='review_candidate'
    else:recommendation='retain_reference_pending_review'
    doc={'format':'paired-forecast-comparison-v1','request':q.model_dump(mode='json'),'reference_model_sha256':li['model_sha256'],
         'candidate_model_sha256':ri['model_sha256'],'rows':seen,'matched':matched,'coverage':coverage,'reference_only_actuals':only_left,
         'candidate_only_actuals':only_right,'prospective_evidence_rows':prospective,'reference':ref,'candidate':candidate,'candidate_minus_reference_mae':delta,
         'candidate_wins':wins,'ties':ties,'candidate_losses':losses,'membership_sha256':membership.hexdigest(),'actual_evidence_sha256':evidence.hexdigest(),
         'sufficient':sufficient,'recommendation':recommendation,'production_eligible':False,
         'scope':'same reviewed sources and exact members; common registered actual evidence; publication after outcome availability is retrospective; read-only monitoring, no holdout reopening or automatic promotion'}
    doc['comparison_sha256']=content_sha(doc)
    return doc
