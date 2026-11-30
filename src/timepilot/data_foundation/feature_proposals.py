"""Read-only, contract-driven feature proposals for the supervised workspace.

No data-dependent search, target scoring, fitting, approval or publication.
Candidates are executable FeatureRule documents checked by the same compiler.
"""
from __future__ import annotations

from typing import Literal
from pydantic import Field, model_validator

from .contracts import Strict, FeatureRule, TaskViewInput, FoundationError, content_sha, CalendarHorizon
from .task_views import compile_task_view
from .temporal import evidence_columns
from timepilot.statistical_features import WINDOW_STATISTICS, minimum_points

NUMERIC = frozenset({'number', 'float', 'integer', 'decimal'})
MEASURES = frozenset({'measurement', 'currency', 'percentage'})
HISTORY_STATS = ('history_last', 'history_mean', 'history_std', 'history_median', 'history_range', 'history_min', 'history_max', 'history_sum')


class FeatureProposalInput(Strict):
    bundle_id: str = Field(pattern=r'^[a-f0-9]{24}$')
    anchor_alias: str = Field(pattern=r'^[a-z][a-z0-9_]{0,39}$')
    anchor_kind: Literal['temporal', 'row_independent'] = 'temporal'
    anchor_id: str | None = Field(default=None, max_length=256)
    decision_at: str | None = Field(default=None, max_length=256)
    target_at: str | None = Field(default=None, max_length=256)
    forecast_horizon_seconds: int | None = Field(default=None, ge=1, le=31536000)
    calendar_horizon: CalendarHorizon | None = None
    target_column: str = Field(min_length=1, max_length=256)
    lookback_seconds: int = Field(default=86400, ge=1, le=31536000)
    include_transforms: bool = False
    include_statistical_windows: bool = False
    max_candidates: int = Field(default=48, ge=1, le=48)

    @model_validator(mode='after')
    def check_horizon(self):
        if self.calendar_horizon and (self.forecast_horizon_seconds or self.target_at or self.anchor_kind != 'temporal'):
            raise ValueError('Calendar forecast needs a temporal task and an exclusive horizon')
        return self


def proposals(service, pid, request: FeatureProposalInput):
    bundle = service.bundle(pid, request.bundle_id)
    assets = {}
    for binding in bundle['assets']:
        sem, src, _ = service.semantic(pid, binding['asset_id'], binding['version_id'], binding['semantic_sha256'])
        assets[binding['alias']] = {'semantic': sem, 'data_sha256': src['version']['data_sha256']}
    from .entity_mappings import get as get_mapping
    bundle['mapping_sets'] = {r['name']: get_mapping(service, pid, r['crosswalk_id'])
                              for r in bundle['relations'] if r.get('crosswalk_id')}
    anchor = request.anchor_alias
    if anchor not in assets:
        raise FoundationError('Feature proposal anchor is absent from frozen bundle')
    sem = assets[anchor]['semantic']
    names = {f.source_column for f in sem.fields}
    for col in (request.target_column, request.anchor_id, request.decision_at, request.target_at):
        if col and col not in names:
            raise FoundationError('Feature proposal field is absent from reviewed anchor: '+col)
    static = request.anchor_kind == 'row_independent'
    if static:
        if sem.availability != 'reviewed_static' or 'table' not in sem.shapes or request.decision_at or request.target_at or request.forecast_horizon_seconds or request.calendar_horizon:
            raise FoundationError('Independent feature proposals require a reviewed static table without time axes')
    elif not request.anchor_id or not request.decision_at or not sem.time_zone:
        raise FoundationError('Temporal feature proposals require sample ID, decision clock and timezone')
    if not static and not sem.label_mature_at:
        target=next(f for f in sem.fields if f.source_column==request.target_column)
        if not ((request.forecast_horizon_seconds or request.calendar_horizon) and target.availability_role=='observed' and target.semantic_type in MEASURES and sem.record_mode in ('observed','actual')):
            raise FoundationError('Temporal feature proposals require label maturity or an explicit observed measurement forecast')
    if request.target_column in evidence_columns(sem) or request.target_column in (request.anchor_id, request.decision_at, request.target_at):
        raise FoundationError('Target cannot be a technical identity or clock')
    excluded = []
    direct = []; joined = []; histories = []; transforms = []; statistical = []

    def eligible(field, source, *, extra=(), historical=False):
        col = field.source_column
        if col in evidence_columns(source) or col in extra or field.status != 'confirmed':
            return False
        if field.physical_type not in NUMERIC:
            return False
        if field.semantic_type not in MEASURES and not (historical and field.semantic_type == 'label'):
            return False
        if field.availability_role == 'postfact' and not (historical and field.semantic_type == 'label'):
            return False
        if static and (field.available_at_column or field.availability_role not in ('static','unspecified')):
            return False
        return True

    def add(bucket, alias, op, field=None, *, relation=None, window=False, reason, unit=None):
        rule = dict(source_alias=alias, operation=op)
        if field: rule['column'] = field.source_column
        if relation: rule['relation'] = relation
        if window: rule['lookback_seconds'] = request.lookback_seconds
        if op in WINDOW_STATISTICS or op in ('history_std','history_range'):rule['min_history_points']=minimum_points(op)
        # Stable identity independent of input ordering or display labels.
        rule['name'] = 'f_'+content_sha(rule)[:20]
        feature = FeatureRule.model_validate(rule)
        bucket.append((feature, reason, unit if unit is not None else (field.unit if field else None)))

    technical = (request.anchor_id, request.decision_at, request.target_at, request.target_column)
    for field in sem.fields:
        if eligible(field, sem, extra=technical):
            add(direct, anchor, 'direct', field, reason='Reviewed numeric measurement; row-level availability checked on compilation')
            if request.include_transforms:
                add(transforms,anchor,'direct_zero_indicator',field,reason='Optional zero indicator; missing is preserved',unit='1')
                add(transforms,anchor,'direct_abs',field,reason='Optional magnitude; review physical meaning')
                if (field.unit or '').strip() in ('1','dimensionless'):
                    add(transforms,anchor,'direct_log1p',field,reason='Optional log transform; domain checked at compilation',unit='1')
                    add(transforms,anchor,'direct_sqrt',field,reason='Optional square root; domain checked at compilation',unit='1')
        else:
            excluded.append({'source_alias':anchor,'column':field.source_column,'reason':'Not a confirmed eligible numeric contemporaneous predictor'})
    if not static and sem.entity_key and sem.event_time and sem.known_at:
        historical_fields = [f for f in sem.fields if eligible(f, sem,
            extra=(request.anchor_id,request.decision_at,request.target_at),
            historical=f.source_column == request.target_column)]
        # Round-robin by operator so a wide source does not give one field all slots.
        for op in HISTORY_STATS:
            for field in historical_fields:
                # Summing prices, ratios, temperatures etc. is not a generally meaningful default.
                if op == 'history_sum': continue
                add(histories, anchor, op, field, window=True,
                    reason='Strictly past visible observations of the same entity; label maturity checked for historical Y')
        if request.include_statistical_windows:
            for op,definition in WINDOW_STATISTICS.items():
                for field in historical_fields:
                    if op=='history_cv' and (field.unit or '').strip() not in ('1','dimensionless'):continue
                    # Historical mature numerical labels can be included only
                    # through the same formal historical compiler checks.
                    add(statistical,anchor,op,field,window=True,
                        reason='Optional causal distribution statistic; '+definition['formula']+'; valid past rows and minimum sample checked',
                        unit='1' if definition['unit']=='1' else field.unit)
    for rel in bundle['relations']:
        if rel['left_alias'] != anchor: continue
        alias = rel['right_alias']; other = assets[alias]['semantic']; kind = rel['temporal_join']
        if 'label' in other.shapes or other.record_mode == 'scenario': continue
        if static and (kind != 'current' or rel.get('crosswalk_id')): continue
        if kind in ('current','asof_valid'):
            for field in other.fields:
                if eligible(field, other, extra=(rel['right_key'],)):
                    add(joined, alias, 'dimension_lookup', field, relation=rel['name'], reason='Reviewed unique dimension relation; key and field availability checked')
        elif kind == 'lookback_event_count' and not static:
            add(joined, alias,'event_count',relation=rel['name'],window=True,reason='Published historical event count',unit='count')
        elif kind == 'graph_snapshot' and not static:
            op = 'graph_out_degree' if rel['right_key'] == other.edge_source else 'graph_in_degree'
            add(joined, alias, op,relation=rel['name'],reason='Published distinct graph neighbors',unit='count')
        elif kind == 'asof_external' and (request.target_at or request.forecast_horizon_seconds or request.calendar_horizon) and not static:
            for field in other.fields:
                if eligible(field,other,extra=(rel['right_key'],)):
                    add(joined,alias,'external_value',field,relation=rel['name'],reason='Published external value for explicit target time')
    # Interleave families. All eligibility checks use the exact production
    # compiler with zero rows: actual values, clocks, quality are checked at preview.
    result=[]; checked=0; seen=set(); rejected=[]
    queues=[direct,joined,histories,transforms,statistical]
    from collections import deque
    queues=[deque(q) for q in queues]
    while any(queues) and len(result)<request.max_candidates and checked<request.max_candidates*4:
        for queue in queues:
            if not queue or len(result)>=request.max_candidates: continue
            rule,reason,unit=queue.popleft(); checked+=1
            if rule.name in seen: continue
            seen.add(rule.name)
            try:
                spec=TaskViewInput(bundle_id=request.bundle_id,anchor_alias=anchor,
                    anchor_kind=request.anchor_kind,anchor_id=request.anchor_id,
                    decision_at=request.decision_at,target_at=request.target_at,forecast_horizon_seconds=request.forecast_horizon_seconds,calendar_horizon=request.calendar_horizon,
                    target_column=request.target_column,
                    training_cutoff=None if static else '2100-01-01T00:00:00Z',
                    availability_review='Placeholder for schema-only candidate review; not an approval' if static else None,
                    features=[rule])
                compile_task_view(specification=spec,bundle=bundle,assets=assets,rows={a:[] for a in assets},schema_only=True)
            except (FoundationError,ValueError) as exc:
                rejected.append({'rule':rule.model_dump(mode='json',exclude_none=True),'reason':str(exc)[:300]});continue
            result.append({'rule':rule.model_dump(mode='json',exclude_none=True),'reason':reason,'unit':unit})
    return {'bundle_id':request.bundle_id,'request':request.model_dump(mode='json'),
            'candidates':result,'excluded_anchor_fields':excluded,'rejected':rejected,
            'truncated':any(queues),'scope':'schema_only_not_predictive_value',
            'requires_confirmation':True,'requires_full_preview':True,
            'source_semantic_sha256':{b['alias']:b['semantic_sha256'] for b in bundle['assets']}}
