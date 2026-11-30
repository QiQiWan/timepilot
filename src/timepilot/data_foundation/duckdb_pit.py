"""Optional DuckDB candidate relation kernel for bounded, reviewed TaskViews.

DuckDB handles only equal-key candidate pairs. Python is the single normative
implementation of publication, interval, revision, graph and lineage audits.
This deliberate superset avoids dropping late/future records before the audit
can count them; SQL and Python paths must yield identical signed TaskViews.

This implementation still materializes the verified CSV rows in memory and is
NOT a million-row, out-of-core, or streaming graph implementation.
"""
from __future__ import annotations

from .contracts import FoundationError

MAX_JOIN_MATCHES = 1_000_000
JOIN_OPERATIONS = frozenset({
    'dimension_lookup','event_count','event_active_count','event_interval_seconds',
    'graph_out_degree','graph_in_degree','external_value',
})


def select_join_rows(*, specification, bundle, assets, rows):
    try:
        import duckdb
        import pandas as pd
    except ImportError as exc:
        raise FoundationError('DuckDB PIT backend requires installed duckdb and pandas; select Python backend or prepare native dependencies') from exc

    anchor = specification.anchor_alias
    relations = {relation['name']: relation for relation in bundle['relations']}
    answer = {}
    by_pos = {alias: {pos: row for pos, row in data} for alias, data in rows.items()}
    connection = duckdb.connect(database=':memory:')
    try:
        for feature in specification.features:
            if feature.operation not in JOIN_OPERATIONS:
                continue
            relation = relations.get(feature.relation)
            if not relation or relation['left_alias'] != anchor or relation['right_alias'] != feature.source_alias:
                raise FoundationError('DuckDB relation must belong to the frozen anchor bundle')
            other = relation['right_alias']
            if relation.get("crosswalk_id"):
                from .entity_mappings import MappingIndex
                from .contracts import RelationRule
                from .temporal import parse_time
                rel=RelationRule.model_validate(relation)
                mapping=bundle.get("mapping_sets",{}).get(rel.name)
                if not mapping or mapping["mapping_set_id"]!=rel.crosswalk_id:
                    raise FoundationError("Missing signed mapping set for DuckDB candidate join")
                if specification.anchor_kind!="temporal":raise FoundationError("Mapped join requires temporal TaskView")
                idx=MappingIndex(mapping);sem=assets[anchor]["semantic"];left_data=[]
                for pos,row in rows[anchor]:
                    decision=parse_time(row.get(specification.decision_at),sem.time_zone,name="decision_at")
                    hit,_,_=idx.resolve(row,sem,rel,decision,row_id=f"{anchor}:{pos}:{rel.name}")
                    if hit:left_data.append({"row_number":pos,"join_key":hit["canonical_id"]})
            else:
                left_data = [
                    {'row_number': pos, 'join_key': row[relation['left_key']]}
                    for pos, row in rows[anchor]
                    if row.get(relation['left_key']) is not None and str(row[relation['left_key']]).strip()
                ]
            right_data = [
                {'row_number': pos, 'join_key': row[relation['right_key']]}
                for pos, row in rows[other]
                if row.get(relation['right_key']) is not None and str(row[relation['right_key']]).strip()
            ]
            if not left_data or not right_data:
                continue
            connection.register('__tp_left', pd.DataFrame(left_data))
            connection.register('__tp_right', pd.DataFrame(right_data))
            try:
                pairs = connection.execute('''
                    SELECT l.row_number, r.row_number
                    FROM __tp_left l JOIN __tp_right r ON l.join_key = r.join_key
                    ORDER BY l.row_number, r.row_number
                    LIMIT ?
                ''', [MAX_JOIN_MATCHES + 1]).fetchall()
            finally:
                connection.unregister('__tp_left')
                connection.unregister('__tp_right')
            if len(pairs) > MAX_JOIN_MATCHES:
                raise FoundationError('DuckDB candidate matches exceed the 1M lineage audit budget')
            for anchor_pos, right_pos in pairs:
                answer.setdefault((feature.name, int(anchor_pos)), []).append(
                    (int(right_pos), by_pos[other][int(right_pos)]))
    finally:
        connection.close()
    return answer
