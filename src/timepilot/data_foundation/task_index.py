"""Read-only project task directory over the existing durable stores.

This is a metadata projection, not a new queue or proof of result validity.
Owner-scoped tasks retain their original policy; tabular runs remain project
readable. Consumers must open the native task/result API for verified evidence.
"""
from .contracts import FoundationError
from .standardization_jobs import StandardizationJobs


def list_tasks(service,pid,offset=0,limit=50):
    if not 0<=offset<=5000 or not 1<=limit<=100:
        raise FoundationError('Task index offset/limit outside 0–5000 / 1–100')
    # Reuse exact authorization used by source task APIs.
    owner=StandardizationJobs(service)._actor(pid,write=False)
    with service.catalog._db() as db:
        db.execute('BEGIN')
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        parts=[];args=[]
        if 'df_standardization_jobs' in tables:
            parts.append("""SELECT 'standardization' AS kind,job_id AS task_id,status AS state,
                asset_id AS subject_id,version_id,checked_rows AS progress_done,total_rows AS progress_total,
                NULL AS development_ref,result_sha256 AS final_ref,updated_at,created_at
                FROM df_standardization_jobs WHERE project_id=? AND owner_id=?""");args.extend((pid,owner))
        if 'df_partition_jobs' in tables:
            parts.append("""SELECT 'partition_compile' AS kind,job_id AS task_id,status AS state,
                job_id AS subject_id,NULL AS version_id,done AS progress_done,total AS progress_total,
                NULL AS development_ref,result_sha256 AS final_ref,updated_at,created_at
                FROM df_partition_jobs WHERE project_id=? AND owner_id=?""");args.extend((pid,owner))
        if 'df_feature_studies' in tables:
            parts.append("""SELECT 'feature_study' AS kind, study_id AS task_id, status AS state,
                view_id AS subject_id, NULL AS version_id, done AS progress_done,total AS progress_total,
                development_sha256 AS development_ref,final_sha256 AS final_ref,updated_at,created_at
                FROM df_feature_studies WHERE project_id=? AND owner_id=?""");args.extend((pid,owner))
        if 'df_sequence_jobs' in tables:
            parts.append("""SELECT 'sequence' AS kind,job_id AS task_id,status AS state,
                asset_id AS subject_id,version_id,numeric_children_done AS progress_done,NULL AS progress_total,
                development_id AS development_ref,final_id AS final_ref,updated_at,created_at
                FROM df_sequence_jobs WHERE project_id=? AND owner_id=?""");args.extend((pid,owner))
        if 'df_partition_training' in tables:
            parts.append("""SELECT 'partition_training' AS kind,job_id AS task_id,status AS state,
                asset_id AS subject_id,NULL AS version_id,done AS progress_done,total AS progress_total,
                development_sha256 AS development_ref,result_sha256 AS final_ref,updated_at,created_at
                FROM df_partition_training WHERE project_id=? AND owner_id=?""");args.extend((pid,owner))
        if 'df_partition_forecasts' in tables:
            parts.append("""SELECT 'partition_forecast' AS kind,job_id AS task_id,status AS state,
                job_id AS subject_id,NULL AS version_id,done AS progress_done,total AS progress_total,
                NULL AS development_ref,result_sha256 AS final_ref,updated_at,created_at
                FROM df_partition_forecasts WHERE project_id=? AND owner_id=?""");args.extend((pid,owner))
        if 'model_task_runs' in tables:
            parts.append("""SELECT 'tabular' AS kind,run_id AS task_id,state,
                task_id AS subject_id,NULL AS version_id,NULL AS progress_done,NULL AS progress_total,
                result_sha256 AS development_ref,NULL AS final_ref,updated_at,created_at
                FROM model_task_runs WHERE project_id=?""");args.append(service.catalog._id(pid))
        if not parts:return {'items':[],'offset':offset,'limit':limit,'total':0,'scope':'task_metadata_only'}
        sql=' UNION ALL '.join(parts)
        total=db.execute('SELECT COUNT(*) FROM ('+sql+')',args).fetchone()[0]
        rows=db.execute('SELECT * FROM ('+sql+') ORDER BY updated_at DESC,kind,task_id LIMIT ? OFFSET ?',[*args,limit,offset]).fetchall()
    states={'development_ready':'awaiting_final','final_queued':'queued','final_running':'running','completed':'succeeded','cancel_requested':'cancelling','final_failed':'failed'}
    items=[{**dict(r),'normalized_state':states.get(r['state'],r['state']),
            'progress_kind':{'feature_study':'model_fits','sequence':'numeric_children','tabular':None,'partition_training':'rows_in_phase','partition_forecast':'rows_in_phase','standardization':'rows_in_phase','partition_compile':'rows_in_phase'}[r['kind']]} for r in rows]
    return {'items':items,'offset':offset,'limit':limit,'total':total,
            'scope':'task_metadata_only','notice':'Recorded task states and references; open the original result API to verify evidence. Owner and project policies unchanged.'}
