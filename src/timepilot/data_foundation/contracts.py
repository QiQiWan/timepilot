"""Strict v1 data semantics: reviewed meanings, immutable source identity.

Schema is deliberately narrower than arbitrary user SQL, Python expressions,
or dynamic graph traversal. Physical CSV/Parquet choices do not determine a
business role. Only the server issues content signatures.
"""
from __future__ import annotations

import hashlib
import json
from typing import Literal
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, model_validator


class FoundationError(ValueError):
    """Validation/identity failure; fail closed before training."""


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', validate_assignment=True, allow_inf_nan=False)


def content_sha(document) -> str:
    if isinstance(document, BaseModel):
        document = document.model_dump(mode='json', exclude_none=False)
    return hashlib.sha256(json.dumps(document, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=False, allow_nan=False).encode('utf-8')).hexdigest()


class FieldRule(Strict):
    source_column: str = Field(min_length=1, max_length=256)
    semantic_type: Literal['identifier', 'measurement', 'category', 'time', 'status',
                           'event', 'label', 'currency', 'percentage', 'text', 'boolean',
                           'geospatial', 'vector', 'unknown'] = 'unknown'
    physical_type: Literal['boolean','number','datetime','text','unknown','integer',
                           'float','decimal','string','date','duration','binary','list','struct'] = 'unknown'
    status: Literal['proposed','confirmed','rejected'] = 'proposed'
    unit: str | None = Field(default=None, max_length=60)
    nullable: bool = True
    # Unspecified preserves legacy tp-data-1.0. Explicit SCDC roles are fail-closed.
    availability_role: Literal['unspecified','static','observed','future_known','postfact'] = 'unspecified'
    available_at_column: str | None = Field(default=None, max_length=256)
    enterprise_field_id: str | None = Field(default=None, max_length=160)
    review_note: str = Field(default='', max_length=300)


class AssetSemantic(Strict):
    schema_version: Literal['tp-data-1.0'] = 'tp-data-1.0'
    asset_id: str = Field(min_length=1, max_length=150)
    version_id: str = Field(min_length=1, max_length=150)
    shapes: list[Literal['table','entity','series','panel','event','edge','hierarchy',
                         'external','label','media_ref']] = Field(min_length=1, max_length=6)
    grain: str = Field(min_length=1, max_length=120)
    fields: list[FieldRule] = Field(min_length=1, max_length=512)
    primary_key: list[str] = Field(default_factory=list, max_length=4)
    entity_key: str | None = None
    entity_namespace: str | None = Field(default=None, max_length=80)
    edge_source: str | None = None
    edge_target: str | None = None
    edge_relation: str | None = None
    hierarchy_parent: str | None = None
    hierarchy_child: str | None = None
    media_uri: str | None = None
    record_mode: Literal['unknown','observed','actual','forecast','planned','scenario'] = 'unknown'
    event_time: str | None = None
    known_at: str | None = None
    consumer_received_at: str | None = None
    revision_known_at: str | None = None
    issued_at: str | None = None
    availability_clock: Literal['source_published','consumer_visible'] = 'source_published'
    enterprise_contract_sha256: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    valid_from: str | None = None
    valid_to: str | None = None
    label_mature_at: str | None = None
    time_zone: str | None = None
    availability: Literal['unknown','known_time','reviewed_static'] = 'unknown'
    confirmed: bool = False
    review_note: str = Field(default='', max_length=800)

    @model_validator(mode='after')
    def logical_consistency(self):
        names = [x.source_column for x in self.fields]
        if len(names) != len(set(names)):
            raise ValueError('Semantic fields must be unique source columns')
        if len(self.shapes) != len(set(self.shapes)):
            raise ValueError('Duplicate data shapes')
        for key in (*self.primary_key, self.entity_key, self.event_time, self.known_at,
                    self.consumer_received_at, self.revision_known_at, self.issued_at,
                    self.valid_from, self.valid_to, self.label_mature_at,
                    self.edge_source, self.edge_target, self.edge_relation,
                    self.hierarchy_parent, self.hierarchy_child, self.media_uri):
            if key and key not in names:
                raise ValueError(f'Semantic column not present in fields: {key}')
        for field in self.fields:
            if field.available_at_column and field.available_at_column not in names:
                raise ValueError(f'Field availability column is absent: {field.available_at_column}')
        if len(self.primary_key) != len(set(self.primary_key)):
            raise ValueError('Repeated primary-key fields')
        if self.entity_key and not self.entity_namespace:
            raise ValueError('Entity key needs an explicit namespace')
        if self.availability_clock == 'consumer_visible' and (self.availability != 'known_time' or not self.consumer_received_at):
            raise ValueError('Consumer-visible availability requires known_at and consumer_received_at')
        if (self.revision_known_at or self.issued_at or self.consumer_received_at) and self.availability != 'known_time':
            raise ValueError('Additional availability clocks require known_time policy')
        if self.availability == 'known_time' and not self.known_at:
            raise ValueError('known_time availability needs known_at')
        if self.availability == 'reviewed_static' and not self.review_note.strip():
            raise ValueError('Static availability requires a documented human review')
        if self.known_at and self.availability != 'known_time':
            raise ValueError('known_at requires known_time availability policy')
        if (self.valid_from is None) != (self.valid_to is None):
            raise ValueError('Validity interval requires both valid_from and valid_to')
        if self.time_zone:
            try:
                ZoneInfo(self.time_zone)
            except (ZoneInfoNotFoundError, ValueError) as exc:
                raise ValueError('Unknown IANA time zone') from exc
        elif any([self.event_time, self.known_at, self.consumer_received_at, self.revision_known_at,
                  self.issued_at, self.valid_from, self.label_mature_at]):
            raise ValueError('Timestamp contract requires an explicit IANA time zone')
        if self.confirmed:
            if len(self.review_note.strip())<4:
                raise ValueError('Confirmed semantics need a review note')
            if any(f.status != 'confirmed' for f in self.fields):
                raise ValueError('Every field must be reviewed before confirming the asset')
            for field in self.fields:
                if field.availability_role == 'observed' and not self.event_time:
                    raise ValueError('Observed enterprise fields require a business event clock')
                if field.availability_role == 'future_known' and not self.issued_at:
                    raise ValueError('Future-known enterprise fields require an issuance clock')
            if self.availability == 'unknown':
                raise ValueError('A confirmed asset needs an explicit availability policy')
            if ('panel' in self.shapes or 'series' in self.shapes) and not self.event_time:
                raise ValueError('Series/panel needs event_time')
            if 'panel' in self.shapes and not self.entity_key:
                raise ValueError('Panel needs entity_key with namespace')
            if 'event' in self.shapes and (not self.event_time or not self.known_at):
                raise ValueError('Events require event_time and known_at')
            if 'label' in self.shapes and not self.label_mature_at:
                raise ValueError('Labels require maturity time')
            if 'edge' in self.shapes:
                if not self.primary_key or not self.edge_source or not self.edge_target or not self.edge_relation:
                    raise ValueError('Graph edges need edge_id, source, destination and relation type')
                if self.edge_source == self.edge_target or not self.entity_namespace:
                    raise ValueError('Graph endpoints must be distinct columns in a reviewed namespace')
                if self.availability != 'known_time':
                    raise ValueError('Graph snapshots need a known_at publication clock')
            if 'hierarchy' in self.shapes and (not self.hierarchy_parent or not self.hierarchy_child or
                                                not self.entity_namespace):
                raise ValueError('Hierarchy requires parent, child and entity namespace')
            if 'external' in self.shapes:
                if self.record_mode == 'unknown':
                    raise ValueError('External source requires actual/forecast/planned/scenario kind')
                if not self.known_at or not self.event_time:
                    raise ValueError('External variable needs validity and publication clocks')
            if 'media_ref' in self.shapes and not self.media_uri:
                raise ValueError('Media references need an immutable URI column')
        return self


class AssetBinding(Strict):
    alias: str = Field(pattern=r'^[a-z][a-z0-9_]{0,39}$')
    asset_id: str = Field(min_length=1, max_length=150)
    version_id: str = Field(min_length=1, max_length=150)
    semantic_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')


class RelationRule(Strict):
    name: str = Field(pattern=r'^[a-z][a-z0-9_]{0,39}$')
    left_alias: str = Field(pattern=r'^[a-z][a-z0-9_]{0,39}$')
    right_alias: str = Field(pattern=r'^[a-z][a-z0-9_]{0,39}$')
    left_key: str = Field(min_length=1, max_length=256)
    right_key: str = Field(min_length=1, max_length=256)
    cardinality: Literal['many_to_one','one_to_one','one_to_many_event_count',
                         'one_to_many_graph','one_to_many_external']
    temporal_join: Literal['current','asof_valid','lookback_event_count',
                           'graph_snapshot','asof_external']
    crosswalk_id: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    @model_validator(mode='after')
    def valid(self):
        if self.crosswalk_id and (self.cardinality != 'many_to_one' or self.temporal_join not in ('current','asof_valid')):
            raise ValueError('Crosswalk supports reviewed many-to-one dimension joins only')
        if self.left_alias == self.right_alias:
            raise ValueError('Self joins are not supported by v1 task compiler')
        if self.cardinality == 'one_to_many_event_count' and self.temporal_join != 'lookback_event_count':
            raise ValueError('One-to-many requires a documented aggregate')
        if self.cardinality != 'one_to_many_event_count' and self.temporal_join == 'lookback_event_count':
            raise ValueError('Event aggregation requires one-to-many cardinality')
        for cardinality, temporal in (('one_to_many_graph','graph_snapshot'),
                                      ('one_to_many_external','asof_external')):
            if (self.cardinality == cardinality) != (self.temporal_join == temporal):
                raise ValueError(f'{temporal} requires its matching reviewed one-to-many cardinality')
        return self


class DatasetBundleInput(Strict):
    schema_version: Literal['tp-bundle-1.0'] = 'tp-bundle-1.0'
    name: str = Field(min_length=1, max_length=120)
    assets: list[AssetBinding] = Field(min_length=1, max_length=12)
    relations: list[RelationRule] = Field(default_factory=list, max_length=24)
    confirm: bool = False
    @model_validator(mode='after')
    def valid(self):
        aliases = {a.alias for a in self.assets}
        if len(aliases) != len(self.assets):
            raise ValueError('Repeated asset aliases')
        if len({r.name for r in self.relations}) != len(self.relations):
            raise ValueError('Repeated relation names')
        for relation in self.relations:
            if relation.left_alias not in aliases or relation.right_alias not in aliases:
                raise ValueError('Relation references an unknown asset alias')
        return self


HISTORY_VALUE_OPERATIONS = frozenset({'history_mean','history_last','history_min','history_max','history_sum','history_std','history_median','history_range','history_p90','history_mad','history_zero_fraction','history_skew','history_excess_kurtosis','history_diff','history_cv'})
HISTORY_OPERATIONS = HISTORY_VALUE_OPERATIONS | {'history_count'}
TRANSFORM_OPERATIONS = frozenset({'direct_zero_indicator','direct_abs','direct_log1p','direct_sqrt'})
DIRECT_OPERATIONS = TRANSFORM_OPERATIONS | {'direct','category_onehot'}


class FeatureRule(Strict):
    name: str = Field(pattern=r'^[a-zA-Z][a-zA-Z0-9_]{0,63}$')
    source_alias: str = Field(pattern=r'^[a-z][a-z0-9_]{0,39}$')
    operation: Literal['direct','dimension_lookup','event_count','event_active_count',
                       'event_interval_seconds','graph_out_degree','graph_in_degree',
                       'external_value','history_mean','history_last','history_count','history_min','history_max','history_sum','history_std','history_median','history_range','history_p90','history_mad','history_zero_fraction','history_skew','history_excess_kurtosis','history_diff','history_cv','category_onehot','direct_zero_indicator','direct_abs','direct_log1p','direct_sqrt']
    column: str | None = None
    relation: str | None = None
    lookback_seconds: int | None = Field(default=None, ge=1, le=31536000)
    event_type_column: str | None = None
    event_type_value: str | None = None
    relation_type_value: str | None = Field(default=None, max_length=128)
    min_history_points: int = Field(default=1, ge=1, le=4096)
    categories: list[str] = Field(default_factory=list, max_length=8)
    unknown_policy: Literal['other','error'] = 'other'
    @model_validator(mode='after')
    def validate_operator(self):
        if self.operation in (TRANSFORM_OPERATIONS | {'direct'}) and not self.column:
            raise ValueError('Direct feature needs a column')
        if self.operation == 'dimension_lookup' and (not self.relation or not self.column):
            raise ValueError('Dimension lookup needs a relation and column')
        if self.operation in ('event_count','event_interval_seconds') and (not self.relation or not self.lookback_seconds):
            raise ValueError('Event window needs a relation and lookback_seconds')
        if self.operation in ('event_active_count','graph_out_degree','graph_in_degree','external_value') and not self.relation:
            raise ValueError('Cross-source feature requires a confirmed relation')
        if self.operation == 'external_value' and not self.column:
            raise ValueError('External feature requires a reviewed value column')
        if (self.event_type_column is None) != (self.event_type_value is None):
            raise ValueError('Event filter needs both type column and value')
        if self.event_type_column and self.operation not in ('event_count','event_active_count','event_interval_seconds'):
            raise ValueError('Event filter is only valid for event aggregates')
        if self.relation_type_value and self.operation not in ('graph_in_degree','graph_out_degree'):
            raise ValueError('Relation-type filter is only valid for graph aggregates')
        if self.operation in HISTORY_VALUE_OPERATIONS and (not self.column or not self.lookback_seconds):
            raise ValueError('History statistic requires source column and lookback_seconds')
        if self.operation == 'history_count' and not self.lookback_seconds:
            raise ValueError('History count requires lookback_seconds')
        if self.operation == 'category_onehot':
            if not self.column or not self.categories:
                raise ValueError('Categorical encoding requires a column and reviewed categories')
            if len(self.categories)!=len(set(self.categories)) or any(not x or len(x)>128 for x in self.categories):
                raise ValueError('Reviewed categories must be unique and non-empty')
        if self.operation != 'category_onehot' and self.categories:
            raise ValueError('Only categorical encoding may declare a vocabulary')
        if self.operation not in (HISTORY_OPERATIONS | {'event_count','event_interval_seconds'}) and self.lookback_seconds is not None:
            raise ValueError('Only window-based features may use lookback_seconds')
        return self


class CalendarHorizon(Strict):
    """A natural month forecast in the reviewed source timezone."""
    months: int = Field(ge=1, le=12)
    alignment: Literal['month_start', 'month_end']


class TaskViewInput(Strict):
    schema_version: Literal['tp-task-view-1.0'] = 'tp-task-view-1.0'
    compile_backend: Literal['python','duckdb'] = 'python'
    bundle_id: str = Field(pattern=r'^[a-f0-9]{24}$')
    anchor_alias: str = Field(pattern=r'^[a-z][a-z0-9_]{0,39}$')
    anchor_kind: Literal['temporal', 'row_independent'] = 'temporal'
    anchor_id: str | None = Field(default=None, min_length=1, max_length=256)
    decision_at: str | None = Field(default=None, min_length=1, max_length=256)
    # Static independent rows cannot claim a historical PIT audit. Require a
    # review note confirming that candidate X fields existed before the outcome.
    availability_review: str | None = Field(default=None, max_length=500)
    target_at: str | None = Field(default=None, min_length=1, max_length=256)
    # Optional fixed elapsed horizon from decision time; one horizon per signed view.
    forecast_horizon_seconds: int | None = Field(default=None, ge=1, le=31536000)
    calendar_horizon: CalendarHorizon | None = None
    target_column: str | None = None
    training_cutoff: str | None = None
    features: list[FeatureRule] = Field(min_length=1, max_length=48)
    max_rows: int = Field(default=20000, ge=1, le=20000)
    confirm: bool = False
    @model_validator(mode='after')
    def validate_features(self):
        if self.calendar_horizon and self.forecast_horizon_seconds is not None:
            raise ValueError('Choose elapsed seconds or calendar horizon, not both')
        if (self.forecast_horizon_seconds is not None or self.calendar_horizon) and (self.anchor_kind != 'temporal' or self.target_at or not self.target_column or self.compile_backend != 'python'):
            raise ValueError('Fixed-horizon forecast requires temporal Python compilation, Y, and no target_at column')
        if self.anchor_kind == 'temporal':
            if not self.anchor_id or not self.decision_at:
                raise ValueError('Temporal samples require an anchor ID and a decision clock')
            if self.availability_review:
                raise ValueError('Static review cannot substitute for temporal PIT evidence')
        else:
            if self.decision_at or self.target_at or self.training_cutoff:
                raise ValueError('Independent rows cannot invent a prediction clock or training cutoff')
            if not self.target_column:
                raise ValueError('Independent supervised rows require an observed target')
            if not self.availability_review or len(self.availability_review.strip()) < 12:
                raise ValueError('Independent rows need a documented pre-outcome X review')
            if any(f.operation not in (DIRECT_OPERATIONS | {'dimension_lookup'}) for f in self.features):
                raise ValueError('Independent rows cannot use temporal, event or graph features')
            if self.compile_backend != 'python':
                raise ValueError('Independent-row compilation currently uses verified Python joins')
        names=[f.name for f in self.features]
        if len(set(names)) != len(names):
            raise ValueError('Duplicated output feature names')
        outputs=[]
        for feature in self.features:
            if feature.operation=='category_onehot':
                outputs += [f'{feature.name}__v{i+1}' for i in range(len(feature.categories))]
                outputs += [f'{feature.name}__other',f'{feature.name}__missing']
            else:
                outputs.append(feature.name)
        if len(outputs)!=len(set(outputs)) or len(outputs)>64:
            raise ValueError('Generated feature names collide or exceed the 64-column TaskView limit')
        if self.target_column and any(x.column == self.target_column and x.source_alias == self.anchor_alias
                                      and x.operation not in HISTORY_VALUE_OPERATIONS
                                      for x in self.features):
            raise ValueError('Target column cannot appear in contemporaneous X')
        if self.training_cutoff:
            try: cutoff=datetime.fromisoformat(self.training_cutoff.replace('Z','+00:00'))
            except ValueError as exc: raise ValueError('Invalid training cutoff') from exc
            if cutoff.tzinfo is None: raise ValueError('Training cutoff requires an explicit UTC offset')
        return self


class ViewModelRequest(Strict):
    """Explicit handoff from a signed TaskView to the existing supervised runner."""
    name: str = Field(min_length=2, max_length=120)
    task_kind: Literal['tabular_regression', 'tabular_classification'] = 'tabular_regression'
    features: list[str] = Field(min_length=1, max_length=32)
    validation_kind: Literal['temporal_holdout', 'rolling_origin', 'leave_month_out', 'leave_device_out',
                             'kfold', 'stratified_kfold', 'group_kfold'] = 'temporal_holdout'
    folds: int = Field(default=3, ge=2, le=8)
    positive_values: list[str] = Field(default_factory=list, max_length=16)
    negative_values: list[str] = Field(default_factory=list, max_length=16)
    confirm_target: bool = False
    confirm_availability: bool = False
    confirm_split: bool = False
    queue_after_approval: bool = False

    @model_validator(mode='after')
    def validate_request(self):
        if len(set(self.features)) != len(self.features):
            raise ValueError('Duplicate model feature names')
        if self.task_kind == 'tabular_regression' and (self.positive_values or self.negative_values):
            raise ValueError('Regression has numeric Y and cannot carry binary label mapping')
        if self.task_kind == 'tabular_classification' and (
            not self.positive_values or not self.negative_values or
            bool(set(self.positive_values) & set(self.negative_values))
        ):
            raise ValueError('Binary classification needs disjoint positive/negative labels')
        if self.queue_after_approval and not all((self.confirm_target,
                self.confirm_availability,self.confirm_split)):
            raise ValueError('Starting training requires three independent confirmations')
        return self


class RelationProposalInput(Strict):
    assets: list[AssetBinding] = Field(min_length=2, max_length=12)
    anchor_alias: str = Field(pattern=r'^[a-z][a-z0-9_]{0,39}$')


class DraftReviewedAsset(Strict):
    binding: AssetBinding
    label: str = Field(default='', max_length=120)


class DraftRelation(RelationRule):
    selected: bool = False


class DraftTaskState(Strict):
    anchor_alias: str | None = Field(default=None, max_length=40)
    anchor_id: str | None = Field(default=None, max_length=256)
    decision_at: str | None = Field(default=None, max_length=256)
    anchor_kind: Literal['temporal', 'row_independent'] = 'temporal'
    availability_review: str | None = Field(default=None, max_length=500)
    target_at: str | None = Field(default=None, max_length=256)
    forecast_horizon_seconds: int | None = Field(default=None, ge=1, le=31536000)
    calendar_horizon: CalendarHorizon | None = None
    target_column: str | None = Field(default=None, max_length=256)
    training_cutoff: str | None = Field(default=None, max_length=120)
    confirmed: bool = False
    features: list[str] = Field(default_factory=list, max_length=48)
    candidate_mode: bool = False
    include_transforms: bool = False
    include_statistical_windows: bool = False
    candidate_rules: list[FeatureRule] = Field(default_factory=list, max_length=48)
    selected_candidate_names: list[str] = Field(default_factory=list, max_length=48)
    history_column: str | None = Field(default=None, max_length=256)
    history_hours: int = Field(default=24, ge=1, le=8760)
    history_operation: Literal['history_mean','history_last','history_min','history_max','history_sum','history_std','history_median','history_range','history_p90','history_mad','history_zero_fraction','history_skew','history_excess_kurtosis','history_diff','history_cv'] = 'history_mean'
    history_min_points: int = Field(default=1, ge=1, le=4096)
    category_column: str | None = Field(default=None, max_length=256)
    category_values: str = Field(default='', max_length=1024)


class DraftModelState(Strict):
    """Unapproved choices only: reloading the page never restores approval or queues training."""
    name: str = Field(default='标准化预测任务', max_length=120)
    task_kind: Literal['tabular_regression', 'tabular_classification'] = 'tabular_regression'
    validation_kind: Literal['temporal_holdout', 'rolling_origin', 'leave_month_out', 'leave_device_out',
                             'kfold', 'stratified_kfold', 'group_kfold'] = 'temporal_holdout'
    folds: int = Field(default=3, ge=2, le=8)
    features: list[str] = Field(default_factory=list, max_length=32)
    positive_values: str = Field(default='', max_length=1000)
    negative_values: str = Field(default='', max_length=1000)


class WorkflowDraftInput(Strict):
    """Only reviewed references and bounded UI choices; no source rows or credentials."""
    schema_version: Literal['tp-workflow-draft-1.0'] = 'tp-workflow-draft-1.0'
    expected_revision: int | None = Field(default=None, ge=0)
    reviewed: list[DraftReviewedAsset] = Field(default_factory=list, max_length=12)
    relations: list[DraftRelation] = Field(default_factory=list, max_length=24)
    bundle_id: str | None = Field(default=None, pattern=r'^[a-f0-9]{24}$')
    view_id: str | None = Field(default=None, pattern=r'^[a-f0-9]{24}$')
    task: DraftTaskState | None = None
    stage: Literal[1, 2, 3] = 1
    model: DraftModelState | None = None
    @model_validator(mode='after')
    def valid_draft(self):
        aliases=[x.binding.alias for x in self.reviewed]
        if len(aliases)!=len(set(aliases)):
            raise ValueError('Repeated reviewed aliases in workflow draft')
        if len(self.relations)!=len({x.name for x in self.relations}):
            raise ValueError('Repeated relation names in draft')
        if any(r.left_alias not in aliases or r.right_alias not in aliases for r in self.relations):
            raise ValueError('Draft relation points outside reviewed assets')
        if self.task and self.task.anchor_alias and self.task.anchor_alias not in aliases:
            raise ValueError('Draft anchor does not belong to reviewed assets')
        if self.view_id and not self.bundle_id:
            raise ValueError('Saved task view needs its frozen bundle')
        if self.model and not self.view_id:
            raise ValueError('Saved model choices need a signed TaskView')
        if self.stage == 3 and not self.view_id:
            raise ValueError('Model stage needs a signed TaskView')
        if self.stage == 2 and not self.bundle_id:
            raise ValueError('Task stage needs a frozen DatasetBundle')
        return self
