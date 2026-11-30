"""Deterministic v1 task-view compiler: anchor-preserving, PIT-safe multi-table features.

No arbitrary SQL or expressions. Only reviewed, bounded graph/interval
operators may be used; unsupported variants fail closed. Source rows and image/media references are never fabricated.
"""
from __future__ import annotations

import csv
from collections import defaultdict
from bisect import bisect_left
import math
import statistics
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .contracts import FoundationError, TaskViewInput, RelationRule, content_sha, HISTORY_OPERATIONS, HISTORY_VALUE_OPERATIONS, DIRECT_OPERATIONS, TRANSFORM_OPERATIONS
from .feature_transforms import validate_transform, transform_value, output_unit
from timepilot.statistical_features import WINDOW_STATISTICS, minimum_points, evaluate_window
from .temporal import parse_time, available_at, feature_clock, publication_clock, evidence_columns
from .advanced_features import (ADVANCED_OPERATIONS, EVENT_OPERATIONS,
                                validate_advanced_feature, evaluate_advanced_feature)

COMPILER_VERSION = 'tp-task-compiler-1.10'
MAX_SOURCE_SCAN = 300_000
MAX_WINDOW_SCAN = 4096
MAX_CANDIDATE_PAIRS = 1_000_000
MAX_INDEXED_WINDOW_SCANS = 2_000_000
MAX_INDEXED_HISTORY_LINKS = 250_000


def read_verified_csv(path: Path, *, expected_columns: list[str], max_rows: int = MAX_SOURCE_SCAN):
    with path.open('r',newline='',encoding='utf-8-sig') as file:
        reader=csv.DictReader(file)
        if reader.fieldnames!=expected_columns:
            raise FoundationError('Source columns differ from signed asset manifest')
        rows=[]
        for i, row in enumerate(reader,1):
            if i > min(max_rows, MAX_SOURCE_SCAN):
                if max_rows < MAX_SOURCE_SCAN:
                    raise FoundationError(
                        f'Anchor source exceeds TaskView max_rows={max_rows}; '
                        'reduce the reviewed sample population or use a supported partition')
                raise FoundationError('Large cross-source views require bounded DuckDB execution; v1 limit exceeded')
            if None in row or any(v is None for v in row.values()):
                raise FoundationError('Malformed CSV row with missing or excess fields')
            rows.append((i,row))
        return rows


def compile_independent_view(*, specification: TaskViewInput, bundle: dict,
                             assets: dict[str,dict], rows: dict[str,list[tuple[int,dict]]],
                             inference_rows: frozenset[int] | None = None):
    """A signed row-level task without a manufactured temporal axis.

    Only confirmed reviewed-static inputs and current unique dimensions are
    accepted. A cross-sectional review is an assumption, never PIT evidence.
    """
    anchor = specification.anchor_alias
    if anchor not in assets or not assets[anchor]['semantic'].confirmed:
        raise FoundationError('Missing confirmed independent-row anchor')
    base = assets[anchor]
    sem = base['semantic']
    names = {f.source_column for f in sem.fields}
    if 'table' not in sem.shapes or sem.availability != 'reviewed_static':
        raise FoundationError('Independent samples require reviewed-static table semantics')
    if specification.target_column not in names:
        raise FoundationError('Independent target is absent from signed source')
    if specification.target_column in evidence_columns(sem):
        raise FoundationError('Target cannot be a technical identity or clock')
    if specification.anchor_id and specification.anchor_id not in names:
        raise FoundationError('Independent sample ID is absent from signed source')
    if specification.anchor_id == specification.target_column:
        raise FoundationError('Sample key cannot be the target')
    all_relations={r['name']:RelationRule.model_validate(r) for r in bundle.get('relations', [])}
    required_relations=set()
    for feat in specification.features:
        if feat.source_alias not in assets:
            raise FoundationError('Independent feature source does not belong to bundle')
        if feat.operation in DIRECT_OPERATIONS:
            if feat.source_alias != anchor or feat.column not in names:
                raise FoundationError('Independent direct feature must belong to anchor')
            if feat.column in evidence_columns(sem) or feat.column in (specification.target_column, specification.anchor_id,
                               sem.entity_key, sem.event_time, sem.known_at, sem.label_mature_at,
                               sem.valid_from, sem.valid_to, *sem.primary_key):
                raise FoundationError('Target/identity/clock is forbidden as independent X')
            declared = next(x for x in sem.fields if x.source_column == feat.column)
            if declared.semantic_type in ('label','identifier','time','event','geospatial','vector','text'):
                raise FoundationError('Independent X has forbidden semantic role')
            if declared.available_at_column or declared.availability_role not in ('unspecified','static'):
                raise FoundationError('Independent X has field-specific temporal obligations; choose temporal TaskView')
            validate_transform(feat,declared)
        else:
            rel=all_relations.get(feat.relation)
            if not rel or rel.left_alias != anchor or rel.right_alias != feat.source_alias:
                raise FoundationError('Independent dimension relation is not confirmed')
            other=assets[rel.right_alias]['semantic']
            other_names={f.source_column for f in other.fields}
            if (rel.temporal_join!='current' or rel.cardinality not in ('one_to_one','many_to_one')
                    or not other.confirmed or other.availability!='reviewed_static'
                    or rel.crosswalk_id or not sem.entity_namespace or sem.entity_namespace != other.entity_namespace):
                raise FoundationError('Independent dimensions must be unique reviewed-static current joins')
            if rel.left_key not in names or rel.right_key not in other_names or feat.column not in other_names:
                raise FoundationError('Independent dimension field/key missing')
            declared=next(f for f in other.fields if f.source_column==feat.column)
            if (feat.column in evidence_columns(other) or feat.column in (other.entity_key, other.known_at, other.label_mature_at,
                                other.event_time, *other.primary_key, rel.right_key)
                    or declared.semantic_type in ('label','identifier','time','event',
                                                   'text','geospatial','vector')):
                raise FoundationError('Independent dimension cannot contribute label/identity/clock X')
            if declared.available_at_column or declared.availability_role not in ('unspecified','static'):
                raise FoundationError('Independent dimension has field-specific clocks; use temporal TaskView')
            required_relations.add(rel.name)
    reserved={'sample_id','source_row','entity_id','decision_at','target_at','target',
              'feature_available_at','label_mature_at'}
    cols=[]
    for feature in specification.features:
        if feature.operation=='category_onehot':
            cols.extend([f'{feature.name}__v{i+1}' for i in range(len(feature.categories))])
            cols += [f'{feature.name}__other',f'{feature.name}__missing']
        else: cols.append(feature.name)
    if len(set(cols))!=len(cols) or set(cols)&reserved:
        raise FoundationError('Independent feature names conflict with reserved evidence fields')
    idx={}
    for rel_name in required_relations:
        rel=all_relations[rel_name]
        lookup={}
        for rpos,r in rows[rel.right_alias]:
            key=r.get(rel.right_key)
            if key is None or not str(key).strip(): continue
            if key in lookup:
                raise FoundationError('Nonunique independent dimension key would duplicate samples')
            lookup[key]=(rpos,r)
        idx[rel_name]=lookup
    outputs=[];lineage=[];seen=set();issues={'row_independent_no_temporal_audit':1}
    for rowno,r in rows[anchor]:
        if inference_rows is not None and rowno not in inference_rows:continue
        if len(outputs)>=specification.max_rows:
            raise FoundationError('Anchor row count exceeds TaskView max_rows')
        identity=r.get(specification.anchor_id) if specification.anchor_id else str(rowno)
        if identity is None or not str(identity).strip() or identity in seen:
            raise FoundationError('Independent sample ID missing or duplicate')
        seen.add(identity)
        if inference_rows is None:
            target=r.get(specification.target_column)
            if target is None or not str(target).strip():
                raise FoundationError('Independent row has no supervised target')
        elif r.get(specification.target_column) not in (None,''):
            raise FoundationError('Inference anchor must not contain an observed target')
        token=content_sha({'source':base['data_sha256'],'row':rowno,'sample':identity,
                           'bundle':bundle['bundle_id'],'anchor_kind':'row_independent'})[:32]
        entity=r.get(sem.entity_key) if sem.entity_key else identity
        if entity is None or not str(entity).strip():
            raise FoundationError('Independent group key is missing')
        output={'sample_id':token,'source_row':rowno,'entity_id':entity,
                'decision_at':''}
        if inference_rows is None:output.update(target=target,label_mature_at='')
        output['feature_available_at']=''
        links=[{'alias':anchor,'source_row':rowno,'source_sha256':base['data_sha256']}]
        for feat in specification.features:
            if feat.operation in DIRECT_OPERATIONS:
                value=r.get(feat.column)
                if feat.operation!='category_onehot': output[feat.name]=transform_value(feat,value)
                else:
                    value='' if value is None else str(value)
                    if value and value not in feat.categories and feat.unknown_policy=='error':
                        raise FoundationError('Independent feature has unreviewed category')
                    for i,c in enumerate(feat.categories,1):output[f'{feat.name}__v{i}']=int(value==c)
                    output[f'{feat.name}__other']=int(bool(value) and value not in feat.categories)
                    output[f'{feat.name}__missing']=int(not bool(value))
                continue
            rel=all_relations[feat.relation]
            key=r.get(rel.left_key)
            hit=idx[rel.name].get(key) if key is not None and str(key).strip() else None
            output[feat.name]=hit[1].get(feat.column) if hit else None
            if hit:
                links.append({'alias':rel.right_alias,'source_row':hit[0],
                    'source_sha256':assets[rel.right_alias]['data_sha256'],'relation':rel.name})
            else: issues['unmatched_dimension']=issues.get('unmatched_dimension',0)+1
        outputs.append(output);lineage.append({'sample_id':token,'source_rows':links})
    encodings={f.name:{'kind':'fixed_reviewed_one_hot','categories':f.categories,
                        'unknown_policy':f.unknown_policy}
               for f in specification.features if f.operation=='category_onehot'}
    transform_contract={f.name:{'source_alias':f.source_alias,'source_column':f.column,
                         'operation':f.operation,'unit':output_unit(f.operation,next(x.unit for x in sem.fields if x.source_column==f.column)),
                         'availability_role':'reviewed_static','source_semantic_sha256':content_sha(sem),
                         'enterprise_contract_sha256':sem.enterprise_contract_sha256}
                        for f in specification.features if f.operation in TRANSFORM_OPERATIONS}
    return {'encoding_contract':encodings,'history_contract':{},'advanced_contract':{},
            'field_visibility_contract':transform_contract,
            'columns':list(outputs[0]) if outputs else [],'rows':outputs,'lineage':lineage,
            'row_count':len(outputs),'issues':issues,
            'group_key_confirmed':bool(sem.entity_key),
            'source_snapshot_sha256':content_sha({a:s['data_sha256'] for a,s in assets.items()})}

def compile_task_view(*, specification: TaskViewInput, bundle: dict, assets: dict[str,dict],
                      rows: dict[str,list[tuple[int,dict]]],
                      join_matches: dict | None = None, schema_only: bool = False,
                      inference_rows: frozenset[int] | None = None,
                      source_index=None, relation_index=None) -> dict:
    """Return stable rows, source lineage and an explicit audit. Source identity is server bound."""
    if specification.anchor_kind == 'row_independent':
        return compile_independent_view(specification=specification,bundle=bundle,assets=assets,rows=rows,inference_rows=inference_rows)
    anchor=specification.anchor_alias
    if anchor not in assets:
        raise FoundationError('Anchor source alias is absent from the frozen bundle')
    base=assets[anchor]
    bsem=base['semantic']
    if not bsem.confirmed:
        raise FoundationError('Anchor source semantics are not reviewed')
    colset={f.source_column for f in bsem.fields}
    for c in (specification.anchor_id,specification.decision_at,specification.target_at):
        if c is None:
            continue
        if c not in colset:
            raise FoundationError(f'Anchor field not found: {c}')
    if specification.target_column and specification.target_column not in colset:
        raise FoundationError('Target not found in anchor')
    horizon=specification.forecast_horizon_seconds
    calendar_horizon=specification.calendar_horizon
    shifted=horizon is not None or calendar_horizon is not None
    target_field=next((f for f in bsem.fields if f.source_column==specification.target_column),None)
    observed_measurement_y=bool(shifted and target_field and target_field.availability_role=='observed' and
        target_field.semantic_type in ('measurement','currency','percentage') and bsem.record_mode in ('observed','actual'))
    if specification.target_column:
        if (not bsem.label_mature_at and not observed_measurement_y) or not specification.training_cutoff:
            raise FoundationError('Training view requires label-maturity clock (or explicit observed measurement for fixed-horizon Y) and training_cutoff')
        training_cutoff=parse_time(specification.training_cutoff,'UTC',name='training_cutoff')
    else:
        training_cutoff=None
    if specification.target_column in evidence_columns(bsem) or (specification.target_column and specification.target_column in (specification.anchor_id,specification.decision_at,specification.target_at)):
        raise FoundationError('Target cannot be a technical identity or clock')
    if shifted:
        if (not bsem.entity_key or not bsem.event_time or not bsem.known_at
                or not {'series','panel'}.intersection(bsem.shapes)
                or bsem.record_mode not in ('observed','actual')
                or target_field.physical_type not in ('number','float','integer','decimal')
                or target_field.semantic_type not in ('measurement','currency','percentage','label')
                or target_field.availability_role=='future_known'):
            raise FoundationError('Fixed horizon requires reviewed observed/actual entity series and numeric Y, event/publication/maturity clocks')
    relations={r['name']:RelationRule.model_validate(r) for r in bundle.get('relations',[])}
    from .entity_mappings import MappingIndex
    mapping_sets=bundle.get('mapping_sets',{})
    mapping_indices={name:MappingIndex(doc) for name,doc in mapping_sets.items()}
    sources={alias:{f.source_column for f in item['semantic'].fields} for alias,item in assets.items()}
    if not bsem.time_zone:
        raise FoundationError('Anchor clock needs a confirmed timezone')
    for feature in specification.features:
        if feature.source_alias not in assets:
            raise FoundationError(f'Feature {feature.name}: missing source alias')
        if feature.operation in (HISTORY_OPERATIONS | DIRECT_OPERATIONS):
            if feature.source_alias!=anchor:
                raise FoundationError('Direct feature is only available from anchor source')
            if feature.column and feature.column not in sources[anchor]:
                raise FoundationError('Missing direct field: '+str(feature.column))
            # A target's STRICTLY HISTORICAL values are legitimate lag features.
            # The window executor below excludes the anchor and rejects rows
            # published after decision_at. Contemporaneous Y remains forbidden.
            if feature.column is not None and (feature.column in evidence_columns(bsem) or feature.column in (
                    *((specification.target_column,) if feature.operation not in
                      HISTORY_VALUE_OPERATIONS else ()),bsem.label_mature_at,
                    specification.target_at,specification.decision_at,
                    specification.anchor_id,bsem.entity_key,bsem.known_at,
                    bsem.event_time)):
                raise FoundationError('Target, prediction clock or source identity cannot become an X feature')
            declared=next((field for field in bsem.fields if field.source_column==feature.column),None)
            if declared and declared.semantic_type in ('label','identifier','time','event','geospatial','vector') and not (
                feature.operation in HISTORY_VALUE_OPERATIONS
                and feature.column == specification.target_column
                and declared.semantic_type == 'label'):
                raise FoundationError('Label/identifier/clock or unsupported semantic field cannot become X')
            if declared and declared.availability_role == 'postfact' and not (
                    feature.operation in HISTORY_VALUE_OPERATIONS and feature.column == specification.target_column
                    and declared.semantic_type == 'label' and bsem.label_mature_at):
                raise FoundationError('field-level PIT: postfact feature is not a historical mature target')
            validate_transform(feature,declared)
            if feature.operation in HISTORY_VALUE_OPERATIONS and declared and (
                declared.physical_type not in ('number','float','integer','decimal')):
                raise FoundationError('Historical value operators require a reviewed numeric source field')
            if feature.operation in WINDOW_STATISTICS and (not declared or declared.status!='confirmed' or (
                declared.semantic_type not in ('measurement','currency','percentage') and not (
                    declared.semantic_type=='label' and feature.column==specification.target_column))):
                raise FoundationError('Statistical history requires a confirmed numeric measurement or mature historical target')
            if feature.operation=='history_cv' and (not declared or (declared.unit or '').strip() not in ('1','dimensionless')):
                raise FoundationError('Historical CV requires explicitly dimensionless input (unit 1) and nonnegative values')
            if feature.operation.startswith('history_'):
                if not bsem.entity_key or not bsem.event_time or not bsem.known_at:
                    raise FoundationError('Historical windows require entity, observation time and publication time')
                if feature.column in (bsem.entity_key,bsem.known_at,bsem.event_time):
                    raise FoundationError('History statistics cannot use identifier or clock columns')
            if feature.operation=='category_onehot':
                if feature.column in (bsem.entity_key,bsem.known_at,bsem.event_time,specification.decision_at):
                    raise FoundationError('Categorical encoding cannot use identifier or time evidence')
                if len(feature.categories)+2>32:
                    raise FoundationError('Categorical vocabulary exceeds the bounded model encoding budget')
        else:
            rel=relations.get(feature.relation)
            if rel is None or rel.left_alias!=anchor or rel.right_alias!=feature.source_alias:
                raise FoundationError('Feature relation must connect anchor to source')
            other=assets[rel.right_alias]['semantic']
            if 'label' in other.shapes or other.record_mode == 'scenario':
                raise FoundationError('Post-hoc labels and hypothetical scenarios cannot be joined as X')
            if rel.left_key not in sources[anchor] or rel.right_key not in sources[rel.right_alias]:
                raise FoundationError('Relationship key absent from a source')
            if rel.crosswalk_id:
                mapping=mapping_sets.get(rel.name)
                if (not mapping or mapping['mapping_set_id']!=rel.crosswalk_id or feature.operation!='dimension_lookup'
                    or mapping['source_namespace']!=bsem.entity_namespace or mapping['canonical_namespace']!=other.entity_namespace
                    or rel.left_key!=bsem.entity_key or rel.right_key!=other.entity_key or not bsem.event_time):
                    raise FoundationError('Mapped dimension relation requires a matching frozen entity mapping and reviewed event clock')
            elif bsem.entity_namespace!=other.entity_namespace or not bsem.entity_namespace:
                raise FoundationError('Cross-namespace relationships require an approved mapping asset')
            if feature.operation=='dimension_lookup':
                if rel.cardinality not in ('one_to_one','many_to_one'):
                    raise FoundationError('Unaggregated one-to-many/n:m join would duplicate samples')
                if not feature.column or feature.column not in sources[rel.right_alias]:
                    raise FoundationError('Dimension feature field missing')
                if rel.temporal_join == 'current' and other.availability!='reviewed_static':
                    raise FoundationError('Mutable dimension needs valid-time PIT join')
                if rel.temporal_join == 'asof_valid' and (not other.valid_from or not other.valid_to):
                    raise FoundationError('PIT dimension needs valid_from and valid_to')
                if feature.column in evidence_columns(other) or feature.column == rel.right_key or feature.column in (other.label_mature_at,other.known_at,other.event_time,
                                      other.valid_from,other.valid_to,other.entity_key,
                                      *other.primary_key, other.edge_source, other.edge_target):
                    raise FoundationError('Dimension feature must not expose source identity or time evidence')
                declared = next((item for item in other.fields if item.source_column == feature.column), None)
                if declared is None or declared.semantic_type in (
                        'label', 'identifier', 'time', 'event', 'geospatial', 'vector', 'text'):
                    raise FoundationError('Dimension feature has a forbidden label, identity or non-model semantic type')
                if declared.availability_role == 'postfact':
                    raise FoundationError('field-level PIT: postfact dimension is not eligible')
                if declared.physical_type in ('datetime', 'date', 'duration', 'binary', 'list', 'struct'):
                    raise FoundationError('Dimension feature must not encode a non-model physical type')
            elif feature.operation in EVENT_OPERATIONS or feature.operation in ADVANCED_OPERATIONS:
                validate_advanced_feature(feature,rel,bsem,other,sources[rel.right_alias],specification)
            else:
                raise FoundationError('Unsupported cross-source operation')
    # Generated columns are internal evidence; caller-provided feature names may
    # never shadow identity, timestamps or the supervised label.
    reserved={'sample_id','source_row','entity_id','decision_at','target_at','target',
              'feature_available_at','label_mature_at'}
    expanded=[]
    for f in specification.features:
        expanded.extend([f'{f.name}__v{i+1}' for i in range(len(f.categories))] +
                        [f'{f.name}__other',f'{f.name}__missing'] if f.operation=='category_onehot'
                        else [f.name])
    if len(set(expanded))!=len(expanded) or any(x in reserved for x in expanded):
        raise FoundationError('Generated feature names conflict with reserved evidence columns or another feature')
    if any(f.name in reserved for f in specification.features):
        raise FoundationError('Feature name conflicts with reserved output evidence columns')
    if schema_only:return {}  # Internal contract check, never an API materialization.
    output=[]
    lineage=[]
    issues=defaultdict(int)
    seen_anchors=set()
    candidate_pairs=0
    indexed_window_scans=0
    indexed_history_links=0
    indexed_relation_links=0
    index={}
    for alias,asset_rows in rows.items():
        if alias==anchor:continue
        idx=defaultdict(list)
        for pos,row in asset_rows:
            for rel in relations.values():
                if rel.right_alias==alias:
                    key=row.get(rel.right_key)
                    if key is not None and str(key).strip():
                        idx[rel.name,key].append((pos,row))
        index[alias]=idx

    # All historical features use the anchor entity's *past published* observations.
    # The current row, even when sharing a timestamp with another row, cannot
    # contribute to its own history statistic. No Y/label clock participates.
    history=defaultdict(list)
    history_required=any(f.operation.startswith('history_') for f in specification.features)
    for previous_pos,previous in (rows[anchor] if history_required and source_index is None else []):
        if bsem.entity_key and bsem.event_time:
            moment=parse_time(previous.get(bsem.event_time),bsem.time_zone,name='event_time')
            history[previous.get(bsem.entity_key)].append((moment,previous_pos,previous))
    history_times={}
    for entity,values in history.items():
        values.sort(key=lambda item:(item[0],item[1]))
        history_times[entity]=[item[0] for item in values]
    target_index={}
    if shifted and source_index is None:
        for pos,row in rows[anchor]:
            entity=row.get(bsem.entity_key)
            if entity is None or not str(entity).strip():raise FoundationError('Missing forecast entity')
            observed=parse_time(row.get(bsem.event_time),bsem.time_zone,name='forecast event_time')
            index_key=(entity,observed)
            if index_key in target_index:
                raise FoundationError('Duplicate entity/event time: fixed horizon requires an unambiguous observed target; review revisions first')
            target_index[index_key]=(pos,row)
    for rowno,record in rows[anchor]:
        if inference_rows is not None and rowno not in inference_rows:continue
        if len(output)>=specification.max_rows:
            raise FoundationError('Anchor row count exceeds task-view max_rows; refusing silent truncation')
        key=record.get(specification.anchor_id)
        if key is None or not str(key).strip():
            raise FoundationError('Missing anchor entity/sample key')
        entity=record.get(bsem.entity_key) if bsem.entity_key else key
        if entity is None or not str(entity).strip():
            raise FoundationError('Missing reviewed entity key')
        decision=parse_time(record.get(specification.decision_at),bsem.time_zone,name='decision_at')
        target_at=(parse_time(record.get(specification.target_at),bsem.time_zone,name='target_at')
                   if specification.target_at else None)
        if shifted:
            if calendar_horizon:
                from .forecast_calendar import calendar_target
                target_at=calendar_target(decision,bsem.time_zone,calendar_horizon)
            else:
                target_at=decision+timedelta(seconds=horizon)
        if target_at is not None and target_at < decision:
            raise FoundationError('Target time cannot precede its prediction decision')
        identity=(key,decision)
        if identity in seen_anchors:
            raise FoundationError('Duplicate sample anchor key and decision time')
        seen_anchors.add(identity)
        label_row, label_position=record,rowno
        if inference_rows is not None:
            match=(source_index.target(entity,target_at) if source_index is not None else target_index.get((entity,target_at))) if shifted else (rowno,record)
            if match and match[1].get(specification.target_column) not in (None,''):
                raise FoundationError('Inference position must not contain an observed target')
        elif shifted:
            match=source_index.target(entity,target_at) if source_index is not None else target_index.get((entity,target_at))
            if match is None:
                issues['forecast_target_missing_exact_time']+=1
                continue
            label_position,label_row=match
            if label_row.get(specification.target_column) in (None,''):
                issues['forecast_target_missing_value']+=1
                continue
        if specification.target_column and inference_rows is None:
            if label_row.get(specification.target_column) in (None,''):
                raise FoundationError('Target label is missing from a training sample')
            maturity=(parse_time(label_row.get(bsem.label_mature_at),bsem.time_zone,name='label_mature_at') if bsem.label_mature_at else target_at)
            if shifted:
                if bsem.label_mature_at and maturity < target_at:
                    raise FoundationError('Forecast target maturity precedes its observation time')
                clocks=[maturity, publication_clock(label_row,semantic=bsem,row_id=f'{anchor}:{label_position}:forecast_Y')]
                if target_field.available_at_column:
                    clocks.append(parse_time(label_row.get(target_field.available_at_column),bsem.time_zone,name='forecast Y field available_at'))
                maturity=max(clock for clock in clocks if clock is not None)
                if maturity>training_cutoff:
                    issues['forecast_target_after_training_cutoff']+=1
                    continue
                try:
                    if not math.isfinite(float(label_row[specification.target_column])):raise ValueError()
                except (ValueError,TypeError):raise FoundationError('Forecast target must be finite numeric Y')
            elif maturity>training_cutoff:
                raise FoundationError('Label not mature at the frozen training cutoff')
        identity_doc={'source':base['data_sha256'],'row':rowno,'entity':key,
                           'decision':decision.isoformat(),'bundle':bundle['bundle_id']}
        if horizon is not None:identity_doc['forecast_horizon_seconds']=horizon
        if calendar_horizon:identity_doc['calendar_horizon']=calendar_horizon.model_dump(mode='json')
        token=content_sha(identity_doc)[:32]
        result={'sample_id':token,'source_row':rowno,'entity_id':entity,
                'decision_at':decision.isoformat()}
        if target_at is not None:
            result['target_at']=target_at.isoformat()
        # Preserve the genuine label maturation clock in the compiled view.
        if specification.target_column and inference_rows is None:
            result['target']=label_row.get(specification.target_column)
            result['label_mature_at']=maturity.isoformat()
        # A conservative upper bound for every X's availability. Each contributing
        # source is independently checked before entering this set.
        feature_publications=[]
        # A label may mature AFTER its prediction decision, so we must not
        # reject the entire anchor row on its publication timestamp. However,
        # consuming contemporaneous X from that very row is only legal when
        # the *row's confirmed availability* is no later than the decision.
        # Historical-only lag features retain their independent PIT checks.
        direct_features = any(f.operation in DIRECT_OPERATIONS
                              for f in specification.features)
        if direct_features:
            if not available_at(record, semantic=bsem, decision=decision,
                                row_id=f'{anchor}:{rowno}:direct_X'):
                raise FoundationError(
                    'Anchor X publication is later than decision_at; use a past-only '
                    'feature or a separately versioned predictor with reviewed availability')
            if bsem.event_time and bsem.record_mode in ('observed', 'actual', 'unknown'):
                observed = parse_time(record.get(bsem.event_time), bsem.time_zone,
                                      name='anchor event_time')
                if observed > decision:
                    raise FoundationError(
                        'Anchor direct X observes a future event; only reviewed planned/forecast '
                        'records may describe a future valid time')
            if bsem.known_at:
                feature_publications.append(parse_time(record.get(bsem.known_at),bsem.time_zone,
                                                       name='anchor known_at'))

        links=[{'alias':anchor,'source_row':rowno,'source_sha256':base['data_sha256']}]
        if shifted and inference_rows is None:links.append({'alias':anchor,'source_row':label_position,'source_sha256':base['data_sha256'],'relation':'forecast_target'})
        feature_evidence=[]
        mapping_evidence=[]
        def evidence(feat,status,clock=None,count=0):
            feature_evidence.append({'feature':feat.name,'source_alias':feat.source_alias,
                'operation':feat.operation,'status':status,'contributing_rows':count,
                'effective_known_at':clock.isoformat() if clock is not None else None})
        for feature in specification.features:
            source=assets[feature.source_alias]
            sem=source['semantic']
            if feature.operation in DIRECT_OPERATIONS:
                permitted,reason,observed=feature_clock(record,semantic=bsem,column=feature.column,
                    decision=decision,row_id=f'{anchor}:{rowno}:{feature.name}')
                if not permitted:
                    raise FoundationError(f'{anchor}:{rowno}: field-level PIT violation for {feature.name}: {reason}')
                if observed is not None:feature_publications.append(observed)
                evidence(feature,'VISIBLE',observed,1)
                if feature.operation=='category_onehot':
                    value=record.get(feature.column)
                    value='' if value is None else str(value)
                    if value and value not in feature.categories and feature.unknown_policy=='error':
                        raise FoundationError(f'Unreviewed category at {anchor}:{rowno} for {feature.name}')
                    for i,category in enumerate(feature.categories,1):
                        result[f'{feature.name}__v{i}']=int(value==category)
                    result[f'{feature.name}__other']=int(bool(value) and value not in feature.categories)
                    result[f'{feature.name}__missing']=int(not bool(value))
                else:
                    result[feature.name]=transform_value(feature,record.get(feature.column))
                continue
            if feature.operation.startswith('history_'):
                entity=record.get(bsem.entity_key)
                values=history.get(entity,[])
                upper=bisect_left(history_times.get(entity,[]),decision)
                lower=decision-timedelta(seconds=feature.lookback_seconds)
                chosen=[];scanned=0;exact_values=set()
                prior=(source_index.history(entity,lower,decision) if source_index is not None else
                       (values[i] for i in range(upper-1,-1,-1)))
                for histtime,rpos,hrow in prior:
                    if histtime<lower:break
                    if rpos==rowno:continue  # Never use the anchor record as its own history.
                    scanned+=1
                    if source_index is not None:
                        indexed_window_scans+=1
                        if indexed_window_scans>MAX_INDEXED_WINDOW_SCANS:
                            raise FoundationError('Partition history scan budget exceeded; reduce partition_rows or aggregate history')
                    if scanned>MAX_WINDOW_SCAN:
                        raise FoundationError('History window exceeds 4096 observed records; use an aggregate data source')
                    if inference_rows is not None and feature.column==specification.target_column and feature.operation in HISTORY_VALUE_OPERATIONS and not str(hrow.get(feature.column) or '').strip():
                        continue  # no future outcome or fabricated maturity is needed for missing historical Y
                    permitted,reason,_=feature_clock(hrow,semantic=bsem,column=feature.column,
                        decision=decision,row_id=f'{anchor}:{rpos}:{feature.name}',
                        allow_historical_label=(feature.column==specification.target_column
                            and feature.operation in HISTORY_VALUE_OPERATIONS))
                    if not permitted:
                        issues['future_history_excluded']+=1
                        if reason=='IMMATURE_HISTORICAL_LABEL':issues['immature_history_label_excluded']+=1
                        if reason!='LATE_ASSET_PUBLICATION':
                            issues['field_'+reason.lower()+'_excluded']+=1
                        continue
                    # When a previous TARGET is used as a lag feature, its label
                    # maturity must also precede the prediction decision. Source
                    # ingestion/publication time alone does not prove maturity.
                    prior_maturity=None
                    if feature.column == specification.target_column and feature.operation in HISTORY_VALUE_OPERATIONS:
                        if not bsem.label_mature_at and not observed_measurement_y:
                            raise FoundationError('Historical target feature requires a reviewed label-maturity clock')
                        prior_maturity=(parse_time(hrow.get(bsem.label_mature_at),bsem.time_zone,
                                                  name='historical label_mature_at') if bsem.label_mature_at else histtime)
                        if prior_maturity>decision:
                            issues['immature_history_label_excluded']+=1
                            continue
                    if feature.operation in HISTORY_VALUE_OPERATIONS:
                        raw=hrow.get(feature.column)
                        if feature.operation in WINDOW_STATISTICS:
                            if raw is None or not str(raw).strip():continue
                            try:
                                exact=Decimal(str(raw).strip());val=float(exact)
                                if not exact.is_finite() or not math.isfinite(val) or (exact!=0 and val==0):
                                    raise ValueError('Numeric range')
                            except (ValueError,OverflowError,InvalidOperation) as exc:
                                raise FoundationError('Statistical history input is invalid or outside supported numeric range') from exc
                            exact_values.add(exact)
                        else:
                            try:val=float(raw)
                            except (ValueError,TypeError):continue
                            if not math.isfinite(val):continue
                    else: val=1
                    chosen.append((rpos,hrow,val,prior_maturity))
                    if feature.operation=='history_last' and len(chosen)>=feature.min_history_points:
                        break
                minimum=minimum_points(feature.operation,feature.min_history_points)
                if len(chosen)<minimum:
                    result[feature.name]=None
                    issues['insufficient_history']+=1
                    evidence(feature,'INSUFFICIENT_HISTORY')
                else:
                    numbers=[x[2] for x in chosen]
                    if feature.operation=='history_diff':
                        times=[parse_time(h.get(bsem.event_time),bsem.time_zone,name='history observation time') for _,h,_,_ in chosen]
                        if len(times)!=len(set(times)):
                            raise FoundationError('Historical difference requires unique visible observation times')
                    if feature.operation in WINDOW_STATISTICS and len(exact_values)!=len(set(numbers)):
                        raise FoundationError('Statistical history float precision merges distinct source values')
                    try:
                        operation=feature.operation
                        if operation=='history_last':value=numbers[0]
                        elif operation=='history_mean':value=statistics.fmean(numbers)
                        elif operation=='history_min':value=min(numbers)
                        elif operation=='history_max':value=max(numbers)
                        elif operation=='history_sum':value=math.fsum(numbers)
                        elif operation=='history_std':value=statistics.pstdev(numbers)
                        elif operation=='history_median':value=statistics.median(numbers)
                        elif operation=='history_range':value=max(numbers)-min(numbers)
                        elif operation=='history_count':value=len(numbers)
                        elif operation in WINDOW_STATISTICS:value=evaluate_window(operation,numbers)
                        else:raise FoundationError('Unknown history statistic')
                        if value is not None and not math.isfinite(value):raise FoundationError('History statistic is not finite')
                        if value is None:issues['degenerate_history_distribution']+=1
                    except (OverflowError,statistics.StatisticsError,ValueError) as exc:
                        raise FoundationError('History statistic exceeds numeric range') from exc
                    result[feature.name]=value
                    if source_index is not None:
                        indexed_history_links+=len(chosen)
                        if indexed_history_links>MAX_INDEXED_HISTORY_LINKS:
                            raise FoundationError('Partition history lineage budget exceeded; reduce partition_rows or aggregate history')
                    prior_clocks=[]
                    for rpos,hrow,_,prior_maturity in chosen:
                        _,_,clock=feature_clock(hrow,semantic=bsem,column=feature.column,
                            decision=decision,row_id=f'{anchor}:{rpos}:{feature.name}',
                            allow_historical_label=(feature.column==specification.target_column
                                and feature.operation in HISTORY_VALUE_OPERATIONS))
                        if feature.column == specification.target_column and feature.operation in HISTORY_VALUE_OPERATIONS:
                            # The historic label cannot be used before it matures.
                            # Include this clock in the evidence and sample-level bound.
                            clock = max(clock, prior_maturity) if clock is not None else prior_maturity
                        if clock is not None:
                            feature_publications.append(clock);prior_clocks.append(clock)
                        links.append({'alias':anchor,'source_row':rpos,
                            'source_sha256':base['data_sha256'],'relation':feature.name})
                    evidence(feature,'VISIBLE' if value is not None else 'DEGENERATE_HISTORY_DISTRIBUTION',max(prior_clocks) if prior_clocks else None,len(chosen))
                continue
            rel=relations[feature.relation]
            foreign=record.get(rel.left_key)
            mapping_clock=None
            if rel.crosswalk_id:
                mapping_entry,reason,mapping_clock=mapping_indices[rel.name].resolve(record,bsem,rel,decision,row_id=f'{anchor}:{rowno}:{rel.name}')
                mapping_evidence.append({'feature':feature.name,'relation':rel.name,'mapping_set_id':rel.crosswalk_id,'status':reason,
                    **({'mapping_id':mapping_entry['mapping_id'],'known_at':mapping_entry['known_at'],
                        'effective_known_at':mapping_clock.isoformat()} if mapping_entry else {})})
                if not mapping_entry:
                    result[feature.name]=None;issues[reason.lower()]+=1;evidence(feature,reason);continue
                foreign=mapping_entry['canonical_id']
            matches=([] if foreign is None or not str(foreign).strip() else
                     join_matches.get((feature.name,rowno),[]) if join_matches is not None
                     else relation_index.matches(rel.name,foreign,MAX_CANDIDATE_PAIRS-candidate_pairs) if relation_index is not None
                     else index[rel.right_alias].get((rel.name,foreign),[]))
            candidate_pairs+=len(matches)
            if candidate_pairs>MAX_CANDIDATE_PAIRS:
                raise FoundationError('TaskView exceeds the 1M candidate-pair audit budget; aggregate or partition the source')
            if feature.operation=='dimension_lookup':
                admissible=[]
                for rpos,r in matches:
                    permitted,reason,clock=feature_clock(r,semantic=sem,column=feature.column,
                        decision=decision,row_id=f'{rel.right_alias}:{rpos}:{feature.name}')
                    if not permitted:
                        issues['future_dimension_excluded']+=1
                        if reason=='IMMATURE_HISTORICAL_LABEL':issues['immature_history_label_excluded']+=1
                        if reason!='LATE_ASSET_PUBLICATION':
                            issues['field_'+reason.lower()+'_excluded']+=1
                        continue
                    if rel.crosswalk_id:
                        # The dimension entity key and any effective interval can
                        # have their own later visibility clocks. Do not use them
                        # simply because the feature value was published earlier.
                        keys=[rel.right_key]
                        if rel.temporal_join=='asof_valid':keys.extend((sem.valid_from,sem.valid_to))
                        clocks=[clock] if clock is not None else []
                        for key_col in keys:
                            key_ok,_,key_clock=feature_clock(r,semantic=sem,column=key_col,decision=decision,
                                row_id=f'{rel.right_alias}:{rpos}:{feature.name}:mapping_key')
                            if not key_ok:break
                            if key_clock is not None:clocks.append(key_clock)
                        else:key_ok=True
                        if not key_ok:
                            issues['mapped_dimension_key_not_visible']+=1;continue
                        clock=max(clocks,default=None)
                    if rel.temporal_join=='asof_valid':
                        from .temporal import parse_validity_interval
                        vf,vt=parse_validity_interval(r,sem)
                        if not vf<=decision<vt:continue
                    admissible.append((rpos,r,clock))
                if len(admissible)>1:
                    raise FoundationError(f'Dimension join is non-unique at {decision.isoformat()}: {rel.name}')
                result[feature.name]=admissible[0][1].get(feature.column) if admissible else None
                if admissible:
                    dimension_clock=max((c for c in (admissible[0][2],mapping_clock) if c is not None),default=None)
                    if dimension_clock is not None:feature_publications.append(dimension_clock)
                    evidence(feature,'VISIBLE',dimension_clock,1)
                    links.append({'alias':rel.right_alias,'source_row':admissible[0][0],
                                  'source_sha256':source['data_sha256'],'relation':rel.name})
                else:
                    issues['unmatched_dimension']+=1
                    evidence(feature,'NO_VALID_DIMENSION')
                continue
            if feature.operation=='event_count':
                lower=decision-timedelta(seconds=feature.lookback_seconds)
                hits=0
                event_clocks=[]
                for rpos,r in matches:
                    ev=parse_time(r.get(sem.event_time),sem.time_zone,name='event_time')
                    if not lower<=ev<=decision:continue
                    if feature.event_type_column and r.get(feature.event_type_column)!=feature.event_type_value:
                        continue
                    permitted,reason,clock=feature_clock(r,semantic=sem,
                        column=feature.event_type_column,decision=decision,
                        row_id=f'{rel.right_alias}:{rpos}:{feature.name}')
                    if not permitted:
                        issues['future_event_excluded']+=1
                        if reason=='IMMATURE_HISTORICAL_LABEL':issues['immature_history_label_excluded']+=1
                        if reason!='LATE_ASSET_PUBLICATION':
                            issues['field_'+reason.lower()+'_excluded']+=1
                        continue
                    hits+=1
                    if clock is not None:
                        feature_publications.append(clock)
                        event_clocks.append(clock)
                    links.append({'alias':rel.right_alias,'source_row':rpos,
                                  'source_sha256':source['data_sha256'],'relation':rel.name})
                result[feature.name]=hits
                evidence(feature,'VISIBLE',max(event_clocks) if event_clocks else None,hits)
                continue
            if feature.operation in ADVANCED_OPERATIONS:
                # Advanced operators apply their own dataset-level PIT. Explicit
                # SCDC per-field clocks additionally screen candidate records.
                candidate_col=(feature.column if feature.operation=='external_value'
                    else feature.event_type_column if feature.operation in ('event_active_count','event_interval_seconds')
                    else sem.edge_relation if feature.operation in ('graph_in_degree','graph_out_degree') else None)
                declared=next((f for f in sem.fields if f.source_column==candidate_col),None)
                if declared and (declared.available_at_column or declared.availability_role not in ('unspecified','static')):
                    safe_matches=[]
                    for pos,entry in matches:
                        permitted,reason,_=feature_clock(entry,semantic=sem,column=candidate_col,
                            decision=decision,row_id=f'{rel.right_alias}:{pos}:{feature.name}')
                        if permitted:safe_matches.append((pos,entry))
                        else:issues['field_'+reason.lower()+'_excluded']+=1
                    matches=safe_matches
                value, source_rows, publications = evaluate_advanced_feature(
                    feature=feature,relation=rel,sem=sem,matches=matches,
                    decision=decision,target_at=target_at,alias=rel.right_alias,issues=issues)
                result[feature.name]=value
                # Reconcile source-level clocks with explicit enterprise field
                # clocks after the operator chooses the final contributing rows.
                field_stamps=[]
                for pos,entry in source_rows:
                    permitted,reason,stamp=feature_clock(entry,semantic=sem,column=candidate_col,
                        decision=decision,row_id=f'{rel.right_alias}:{pos}:{feature.name}')
                    if not permitted:raise FoundationError('Advanced feature violates field-level PIT: '+reason)
                    if stamp is not None:field_stamps.append(stamp)
                feature_publications.extend(field_stamps or publications)
                evidence(feature,'VISIBLE' if source_rows or value is not None else 'NO_MATCH',
                         max(field_stamps or publications) if (field_stamps or publications) else None,
                         len(source_rows))
                links.extend({'alias':rel.right_alias,'source_row':pos,
                              'source_sha256':source['data_sha256'],'relation':rel.name}
                             for pos,_ in source_rows)
        # Rows compiled entirely from reviewed-static sources have no observable
        # publication clock.  The decision instant is a conservative eligibility
        # bound and the manifest reports that assumption explicitly.
        result['feature_available_at']=(max(feature_publications).isoformat()
                                         if feature_publications else decision.isoformat())
        output.append(result)
        deduped=[];used=set()
        for item in links:
            dedup_key=(item['alias'],item['source_row'],item.get('relation'))
            if dedup_key not in used:
                deduped.append(item);used.add(dedup_key)
        if relation_index is not None:
            indexed_relation_links+=len(deduped)
            if indexed_relation_links>MAX_INDEXED_HISTORY_LINKS:
                raise FoundationError('Partition relation lineage budget exceeded; reduce partition_rows')
        lineage.append({'sample_id':token,'source_rows':deduped,
                        'feature_evidence':feature_evidence,**({'mapping_evidence':mapping_evidence} if mapping_evidence else {})})
    encodings={f.name:{'kind':'fixed_reviewed_one_hot','categories':f.categories,
                       'unknown_policy':f.unknown_policy,
                       'columns':[f'{f.name}__v{i+1}' for i in range(len(f.categories))]+
                                 [f'{f.name}__other',f'{f.name}__missing']}
               for f in specification.features if f.operation=='category_onehot'}
    history_contract={f.name:{'operation':f.operation,'lookback_seconds':f.lookback_seconds,
                              'min_history_points':minimum_points(f.operation,f.min_history_points),'strict_past':True,
                              'known_at_required':True}
                      for f in specification.features if f.operation.startswith('history_')}
    advanced_contract={f.name:{'operation':f.operation,'relation':f.relation,
                                'lookback_seconds':f.lookback_seconds,
                                'target_clock':(specification.target_at or ('decision_plus_calendar_horizon' if calendar_horizon else 'decision_plus_fixed_horizon' if horizon else None)) if f.operation=='external_value' else None,
                                'asof_publication_required':True,
                                'relation_type_value':f.relation_type_value}
                       for f in specification.features if f.operation in ADVANCED_OPERATIONS}
    field_contract={f.name:{'source_alias':f.source_alias,'source_column':f.column,'operation':f.operation,'relation':f.relation,'lookback_seconds':f.lookback_seconds,
           'unit':output_unit(f.operation,next((x.unit for x in assets[f.source_alias]['semantic'].fields if x.source_column==f.column),None)),
           'availability_role':(next((x.availability_role for x in assets[f.source_alias]['semantic'].fields
                         if x.source_column==f.column),'unspecified') if f.column else 'aggregate'),
           'source_semantic_sha256':content_sha(assets[f.source_alias]['semantic']),
           'enterprise_contract_sha256':assets[f.source_alias]['semantic'].enterprise_contract_sha256}
           for f in specification.features}
    if shifted and not output and source_index is None:
        raise FoundationError('No mature exact-time forecast targets within the reviewed source and cutoff')
    return {'forecast_contract':({'horizon_seconds':horizon,**({'calendar_horizon':calendar_horizon.model_dump(mode='json'),'calendar_timezone':bsem.time_zone} if calendar_horizon else {}),'match':'same_entity_exact_utc_target_time','target_availability':'explicit_maturity_and_publication' if bsem.label_mature_at else 'observed_event_and_publication','eligible_rows':len(output),'target_exclusions':{k:v for k,v in issues.items() if k.startswith('forecast_target_')}} if shifted else None),
            'encoding_contract':encodings,'history_contract':history_contract,
            'advanced_contract':advanced_contract,'field_visibility_contract':field_contract,
            'columns':list(output[0]) if output else [],'rows':output,'lineage':lineage,
            'row_count':len(output),'issues':dict(sorted(issues.items())),
            'group_key_confirmed':bool(bsem.entity_key),
            'source_snapshot_sha256':content_sha({**{a:s['data_sha256'] for a,s in assets.items()},
                **({'__mapping_sets__':{name:doc['mapping_set_id'] for name,doc in mapping_sets.items()}} if mapping_sets else {})})}
