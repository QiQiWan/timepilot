"""Bounded, reviewed temporal event / graph / published external features.

Each operation preserves the anchor row. All contributing source rows have a
verified publication clock; the caller records those exact rows in lineage.
No graph traversal, arbitrary SQL, or future actuals are evaluated here.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from .contracts import FoundationError
from .temporal import available_at, parse_time, evidence_columns

ADVANCED_OPERATIONS = frozenset({
    'event_active_count', 'event_interval_seconds', 'graph_out_degree',
    'graph_in_degree', 'external_value',
})
EVENT_OPERATIONS = frozenset({'event_count', 'event_active_count', 'event_interval_seconds'})
GRAPH_OPERATIONS = frozenset({'graph_in_degree', 'graph_out_degree'})


def validate_advanced_feature(feature, relation, anchor_sem, source_sem, source_columns, spec):
    """Apply operator-specific data contracts before reading any joined rows."""
    operation = feature.operation
    if operation in EVENT_OPERATIONS:
        if (relation.cardinality != 'one_to_many_event_count'
                or relation.temporal_join != 'lookback_event_count'
                or not {'event'} & set(source_sem.shapes)
                or not source_sem.event_time or not source_sem.known_at):
            raise FoundationError('Event feature requires a reviewed event source and temporal aggregate relation')
        if feature.event_type_column and feature.event_type_column not in source_columns:
            raise FoundationError('Event filter column is absent from the reviewed source')
        if operation in ('event_active_count', 'event_interval_seconds') and (
                not source_sem.valid_from or not source_sem.valid_to):
            raise FoundationError('Interval event feature requires reviewed start/end validity columns')
    elif operation in GRAPH_OPERATIONS:
        if (relation.cardinality != 'one_to_many_graph'
                or relation.temporal_join != 'graph_snapshot'
                or 'edge' not in source_sem.shapes or not source_sem.known_at):
            raise FoundationError('Graph feature needs a time-aware, reviewed edge snapshot relation')
        if relation.left_key != anchor_sem.entity_key:
            raise FoundationError('Graph aggregation must use the reviewed anchor entity key')
        endpoint = source_sem.edge_source if operation == 'graph_out_degree' else source_sem.edge_target
        if relation.right_key != endpoint:
            raise FoundationError('Graph degree direction does not match the reviewed relation endpoint')
    elif operation == 'external_value':
        if (relation.cardinality != 'one_to_many_external'
                or relation.temporal_join != 'asof_external'
                or 'external' not in source_sem.shapes
                or not source_sem.known_at or not source_sem.event_time):
            raise FoundationError('External forecast feature needs a reviewed publication/validity relation')
        if feature.column not in source_columns:
            raise FoundationError('External forecast value column is missing')
        if feature.column in evidence_columns(source_sem):
            raise FoundationError('External value cannot be a technical identity or clock')
        declared = next((field for field in source_sem.fields if field.source_column == feature.column), None)
        if not declared or declared.status != 'confirmed' or declared.availability_role == 'postfact' or declared.semantic_type not in ('measurement','currency','percentage'):
            raise FoundationError('External value must be a reviewed measure, currency or percentage')
        if declared.physical_type not in ('number', 'integer', 'float', 'decimal'):
            raise FoundationError('External value must be a reviewed numeric predictor')
        if not (spec.target_at or spec.forecast_horizon_seconds or spec.calendar_horizon):
            raise FoundationError('Future external inputs require an explicit target_at anchor column')
        if source_sem.record_mode in ('scenario', 'unknown', 'observed'):
            raise FoundationError('Unapproved or hypothetical external values cannot enter historical model X')
    else:
        raise FoundationError(f'Unsupported advanced feature: {operation}')


def _published(source, semantic, decision, alias, source_row, issues, category):
    if not available_at(source, semantic=semantic, decision=decision, row_id=f'{alias}:{source_row}'):
        issues[category] += 1
        return None
    return parse_time(source[semantic.known_at], semantic.time_zone, name='known_at')


def _interval(source, semantic, *, allow_open=False):
    from .temporal import parse_validity_interval
    return parse_validity_interval(source,semantic,allow_open=allow_open)


def evaluate_advanced_feature(*, feature, relation, sem, matches, decision,
                              target_at, alias, issues):
    """Return (number or None, contributing (position,row) pairs, publication instants)."""
    operation = feature.operation
    used = []
    publications = []

    if operation in ('event_active_count', 'event_interval_seconds'):
        lower = decision - timedelta(seconds=feature.lookback_seconds or 0)
        total = 0
        for pos, row in matches:
            start, end = _interval(row, sem)
            if operation == 'event_active_count':
                if not start <= decision < end:
                    continue
            elif not (start < decision and end > lower):
                continue
            if feature.event_type_column and row.get(feature.event_type_column) != feature.event_type_value:
                continue
            published = _published(row, sem, decision, alias, pos, issues, 'future_event_excluded')
            if published is None:
                continue
            # The end of an actual (unplanned) interval may only be consumed
            # after it is known, otherwise a finished-record snapshot leaks
            # the eventual future event duration into past decisions.
            if sem.record_mode != 'planned' and published < end:
                raise FoundationError('Actual event end predates its publication clock; a completed interval requires a later as-of revision')
            if end > decision and sem.record_mode != 'planned':
                raise FoundationError('Unfinished actual event interval has no as-of revision; use a reviewed planned interval or historical end')
            if operation == 'event_active_count':
                total += 1
            else:
                total += (min(end, decision) - max(start, lower)).total_seconds()
            used.append((pos, row))
            publications.append(published)
        return total, used, publications

    if operation in GRAPH_OPERATIONS:
        neighbors = set()
        for pos, row in matches:
            if feature.relation_type_value is not None and row.get(sem.edge_relation) != feature.relation_type_value:
                continue
            if sem.valid_from:
                start, end = _interval(row, sem, allow_open=True)
                if not start <= decision < end:
                    continue
            published = _published(row, sem, decision, alias, pos, issues, 'future_graph_excluded')
            if published is None:
                continue
            neighbor = row.get(sem.edge_target if operation == 'graph_out_degree' else sem.edge_source)
            if neighbor is None or not str(neighbor).strip():
                raise FoundationError('Graph snapshot contains an empty reviewed endpoint')
            neighbors.add(str(neighbor))
            used.append((pos, row))
            publications.append(published)
        return len(neighbors), used, publications

    if operation == 'external_value':
        if target_at is None:
            raise FoundationError('External feature needs a future target time')
        admissible = []
        for pos, row in matches:
            if sem.valid_from:
                start, end = _interval(row, sem, allow_open=True)
                if not start <= target_at < end:
                    continue
            elif parse_time(row[sem.event_time], sem.time_zone, name='external valid_at') != target_at:
                continue
            published = _published(row, sem, decision, alias, pos, issues, 'future_external_excluded')
            if published is None:
                continue
            if sem.record_mode == 'actual' and target_at > decision:
                raise FoundationError('Post-hoc actual external value cannot be used for a future prediction')
            admissible.append((published, pos, row))
        if not admissible:
            issues['unmatched_external'] += 1
            return None, [], []
        admissible.sort(key=lambda item: (item[0], item[1]), reverse=True)
        if len(admissible) > 1 and admissible[0][0] == admissible[1][0]:
            raise FoundationError('External forecast has ambiguous revisions at the latest publication time')
        pub, pos, row = admissible[0]
        value = row.get(feature.column)
        return value if value not in (None, '') else None, [(pos, row)], [pub]

    raise FoundationError('Unsupported advanced feature')
