"""Read-only impact scanner for SCDC changes on this TimePilot project's frozen views.

No mutation of project data, model tasks, signed assets or approval state.
"""
from __future__ import annotations
import hashlib
import json
from .compatibility import compare_contracts
from timepilot.data_foundation.contracts import TaskViewInput, content_sha


def inspect_project_impact(service, pid, *, asset_id, version_id,
                           before, after, column_map=None):
    source=service._source(pid,asset_id,version_id)
    columns=set(source['columns']);mapping=column_map or {}
    comparison=compare_contracts(before,after)
    old={f['field_id']:f for f in before['fields']}
    new={f['field_id']:f for f in after['fields']}
    changed_ids={k for k in set(old)|set(new) if old.get(k)!=new.get(k)}
    changed_columns={mapping.get(old[k]['name'],old[k]['name']) for k in changed_ids if k in old}
    global_change=any(before.get(key)!=after.get(key) for key in (
        'keys','temporal','grain','record_kind','domain','shapes','producer','usage_policy','delivery','security'))
    with service.catalog._db() as db:
        candidate_rows=db.execute('SELECT view_id, document FROM df_task_views WHERE project_id=? LIMIT 1001',(pid,)).fetchall()
    if len(candidate_rows)>1000:
        raise ValueError('Impact inventory exceeds 1,000 views; partition the project audit')
    views=[];candidates=[];affected_models=0;potential_models=0
    for stored in candidate_rows:
        document=json.loads(stored['document'])
        specification=TaskViewInput.model_validate(document['identity']['spec'])
        # This also verifies the frozen bundle and source signatures.
        bundle=service.bundle(pid,specification.bundle_id)
        references=[b for b in bundle['assets']
             if b['asset_id']==asset_id and b['version_id']==version_id]
        source_aliases={b['alias'] for b in references}
        if not source_aliases:continue
        # Only a frozen semantic binding to this exact SCDC hash proves the
        # selected contract governed the task. Other dependencies are candidates.
        pinned=all((lambda item: item[0].enterprise_contract_sha256==content_sha(before)
                    and bool(item[2].get('standardization_run_id')))(
                        service.semantic(pid,b['asset_id'],b['version_id'],b['semantic_sha256'])) for b in references)
        used={feat.column for feat in specification.features
              if feat.source_alias in source_aliases and feat.column}
        if specification.anchor_alias in source_aliases:
            used.update(x for x in (specification.decision_at,specification.anchor_id,
                                    specification.target_at,specification.target_column) if x)
        touched=sorted((changed_columns & used))
        if not global_change and not touched:continue
        service.view(pid,stored['view_id'])
        with service.catalog._db() as db:
            has_links=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='df_view_model_links'").fetchone()
            model_rows=(db.execute('SELECT task_id FROM df_view_model_links WHERE project_id=? AND view_id=?',
                                   (pid,stored['view_id'])).fetchall() if has_links else [])
        record={'view_id':stored['view_id'],'used_source_fields':sorted(used),
                'changed_used_fields':touched,'affected_model_tasks':len(model_rows),
                'contract_binding':'VERIFIED' if pinned else 'UNVERIFIED_CANDIDATE',
                'required_action':'RECOMPILE_AND_COMPARE_FOLDS' if pinned else 'CONFIRM_CONTRACT_ASSOCIATION'}
        if pinned:
            affected_models+=len(model_rows);views.append(record)
        else:
            potential_models+=len(model_rows);candidates.append(record)
    report={'schema_version':'tp-enterprise-impact-1.0','project_scope':pid,
      'asset_id':asset_id,'version_id':version_id,'source_sha256':source['manifest']['data_sha256'],
      'old_contract_sha256':content_sha(before),'new_contract_sha256':content_sha(after),
      'comparison':comparison,'changed_field_ids':sorted(changed_ids),
      'source_columns_changed':sorted(changed_columns),'global_semantic_change':global_change,
      'affected_views':views,'affected_model_task_count':affected_models,
      'unverified_candidates':candidates,'potential_model_task_count':potential_models,
      'reviewed_views':len(candidate_rows),
      'status':'BLOCKED' if comparison['breaking'] else 'REVIEW_REQUIRED',
      'requires_human_approval':True,'writes_performed':0,
      'inventory_scope':'current project and signed asset version only; unbound contract associations are candidates, not confirmed impacts; other systems not inventoried'}
    report['report_sha256']=content_sha(report)
    return report
