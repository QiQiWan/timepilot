"""Time-axis normalization with no implicit known_at=event_time assumption."""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .contracts import FoundationError


def parse_time(value, tz_name: str | None, *, name: str):
    if value is None or str(value).strip() == '':
        raise FoundationError(f'{name}: missing timestamp; no implicit availability fallback')
    if isinstance(value, datetime):
        dt=value
    else:
        try:
            dt=datetime.fromisoformat(str(value).strip().replace('Z','+00:00'))
        except (ValueError,TypeError) as exc:
            raise FoundationError(f'{name}: ambiguous/unparseable timestamp: {str(value)[:40]}') from exc
    if dt.tzinfo is None:
        if not tz_name:
            raise FoundationError(f'{name}: naive timestamp needs explicit source timezone')
        zone=ZoneInfo(tz_name)
        local=dt.replace(tzinfo=zone)
        # DST overlap and non-existent local times are both unsafe without a source offset.
        if local.replace(fold=1).utcoffset()!=local.replace(fold=0).utcoffset():
            raise FoundationError(f'{name}: ambiguous or nonexistent DST wall time; specify offset')
        if local.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None)!=dt:
            raise FoundationError(f'{name}: nonexistent local wall time; specify offset')
        dt=local
    return dt.astimezone(timezone.utc)


def publication_clock(row: dict, *, semantic, row_id: str):
    """Signed, reviewed maximum of all mandatory source/consumer/revision clocks.

    Legacy assets use known_at alone. Never substitute ingestion for missing
    publication, and never interpret an unknown revision as historical.
    """
    if semantic.availability == 'reviewed_static':
        return None
    if semantic.availability != 'known_time' or not semantic.known_at:
        raise FoundationError(f'{row_id}: availability is unreviewed; fail closed')
    fields=[semantic.known_at]
    if semantic.availability_clock == 'consumer_visible':
        if not semantic.consumer_received_at:
            raise FoundationError(f'{row_id}: consumer receipt clock is not reviewed')
        fields.append(semantic.consumer_received_at)
    if semantic.revision_known_at:
        fields.append(semantic.revision_known_at)
    return max(parse_time(row.get(c),semantic.time_zone,name=f'{row_id}:{c}') for c in fields)


def available_at(row: dict, *, semantic, decision: datetime, row_id: str):
    stamp=publication_clock(row,semantic=semantic,row_id=row_id)
    return stamp is None or stamp <= decision


def evidence_columns(sem):
    """Technical identifiers/clocks are never numeric X, even if misclassified."""
    return {x for x in (*sem.primary_key, sem.entity_key, sem.event_time, sem.known_at,
            sem.consumer_received_at, sem.revision_known_at, sem.issued_at, sem.valid_from,
            sem.valid_to, sem.label_mature_at, sem.edge_source, sem.edge_target,
            sem.edge_relation, sem.hierarchy_parent, sem.hierarchy_child, sem.media_uri,
            *(f.available_at_column for f in sem.fields)) if x}


def inference_outcome_clocks(sem, target_name):
    """Only target-exclusive clocks may be absent on an unlabelled row."""
    target=next((f for f in sem.fields if f.source_column==target_name),None)
    if not target or target.status!='confirmed' or target_name in evidence_columns(sem):
        raise FoundationError('Inference target must be a confirmed nontechnical field')
    shared={sem.event_time,sem.known_at,sem.consumer_received_at,sem.revision_known_at,
            sem.issued_at,sem.valid_from,sem.valid_to,sem.entity_key,*sem.primary_key,
            sem.edge_source,sem.edge_target,sem.edge_relation,sem.hierarchy_parent,sem.hierarchy_child,sem.media_uri}
    shared.update(f.available_at_column for f in sem.fields if f.source_column!=target_name)
    return {v for v in (sem.label_mature_at,target.available_at_column) if v and v not in shared}


def feature_clock(row: dict, *, semantic, column: str | None, decision: datetime,
                  row_id: str, allow_historical_label: bool = False):
    """Return (eligible, reason, latest required clock) for one reviewed X.

    This is the compiler-side enforcement of explicit SCDC field clocks. For
    legacy fields without declared roles it applies existing asset-level PIT.
    """
    base=publication_clock(row,semantic=semantic,row_id=row_id)
    if base is not None and base>decision:
        return False,'LATE_ASSET_PUBLICATION',base
    if not column:
        return True,'VISIBLE',base
    field=next((f for f in semantic.fields if f.source_column==column),None)
    if field is None:
        raise FoundationError(f'{row_id}: unknown feature column {column}')
    if field.status != 'confirmed':
        raise FoundationError(f'{row_id}: unreviewed feature column {column}')
    historical_label = (allow_historical_label and field.semantic_type == 'label' and bool(semantic.label_mature_at))
    if (field.semantic_type == 'label' or field.availability_role == 'postfact') and not historical_label:
        return False,'POSTFACT_OR_LABEL_FEATURE',base
    stamps=[base] if base is not None else []
    # Explicit postfact Y is usable only as a genuinely historical mature label.
    if historical_label and field.availability_role == 'postfact':
        if not semantic.event_time or parse_time(row.get(semantic.event_time),semantic.time_zone,name='historical event_time') >= decision:
            return False,'FUTURE_OBSERVATION',base
        mature=parse_time(row.get(semantic.label_mature_at),semantic.time_zone,name='historical label maturity')
        if mature>decision:
            return False,'IMMATURE_HISTORICAL_LABEL',mature
        stamps.append(mature)
    if field.available_at_column:
        stamps.append(parse_time(row.get(field.available_at_column),semantic.time_zone,
                                 name=f'{row_id}:{column}:available_at'))
    if field.availability_role == 'observed':
        if not semantic.event_time:
            return False,'UNKNOWN_EVENT_TIME',base
        observed=parse_time(row.get(semantic.event_time),semantic.time_zone,
                            name=f'{row_id}:{column}:event_time')
        if observed>decision:
            return False,'FUTURE_OBSERVATION',observed
    if field.availability_role == 'future_known':
        if not semantic.issued_at:
            return False,'UNKNOWN_ISSUANCE',base
        stamps.append(parse_time(row.get(semantic.issued_at),semantic.time_zone,
                                 name=f'{row_id}:{column}:issued_at'))
    latest=max(stamps) if stamps else None
    if latest is not None and latest>decision:
        return False,'LATE_FIELD_PUBLICATION',latest
    return True,'VISIBLE',latest


def parse_validity_interval(row, semantic, *, allow_open=True):
    """Open end is permitted only for a reviewed nullable endpoint column."""
    start=parse_time(row.get(semantic.valid_from),semantic.time_zone,name='valid_from')
    col=semantic.valid_to
    field=next((f for f in semantic.fields if f.source_column==col),None)
    if col in row and row[col] in (None,'') and allow_open and field and field.nullable and field.status=='confirmed':
        end=datetime.max.replace(tzinfo=timezone.utc)
    else:
        end=parse_time(row.get(col),semantic.time_zone,name='valid_to')
    if end<=start:raise FoundationError('Invalid effective interval')
    return start,end
