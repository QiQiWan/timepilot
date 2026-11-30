"""Trace standardization ancestry for server-owned native BI derivatives.

A BI selection, aggregation or exploratory feature publication does not preserve
field-level predictive availability automatically. Keep descriptive BI available,
but require a fresh verified TaskView for supervised consumption. No claim is
made about provenance of arbitrary manually re-uploaded external CSV files.
"""
from __future__ import annotations
from .contracts import FoundationError


def standardization_ancestry(projects, native, pid, aid, *, max_assets=64):
    projects.get(pid)
    visited=set();active=set();runs=set()

    def visit(asset):
        if asset in active:raise FoundationError('Native data lineage contains a cycle')
        if asset in visited:return
        if len(visited)>=max_assets:raise FoundationError('Native data lineage exceeds reviewed ancestry budget')
        try:projects.require_generic(pid,asset)
        except KeyError:projects.require_native(pid,asset)
        visited.add(asset);active.add(asset)
        meta=native.asset(asset);lineage=meta.get('lineage') or {}
        if lineage.get('standardization_run_id'):
            runs.add(lineage['standardization_run_id'])
        kind=lineage.get('type')
        if kind=='bi_agent_derived':
            sources=lineage.get('sources')
            if not isinstance(sources,list) or not sources:raise FoundationError('BI derivative lineage is incomplete')
            for source in sources:
                if not source.get('asset_id'):raise FoundationError('BI derivative source identity missing')
                visit(source['asset_id'])
        elif kind=='feature_lab_v2':
            with projects._db() as db:
                row=db.execute('''SELECT asset_id FROM feature_sets WHERE project_id=? AND set_id=? AND published_asset_id=?''',
                               (pid,lineage.get('feature_set_id'),asset)).fetchone()
            if not row:raise FoundationError('Feature publication lineage is incomplete')
            visit(row['asset_id'])
        active.remove(asset)

    visit(aid)
    return sorted(runs)
