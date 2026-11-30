"""Compare feature sets on the SAME signed TaskView and actual fitted folds.

The existing ModelTask worker performs training. This service verifies both
prediction manifests and fold metrics through the ordinary evaluation path.
No fitting, automatic tuning, approval, or sample intersection occurs here.
"""
from __future__ import annotations

from typing import Literal
from pydantic import Field
from .contracts import Strict, FoundationError, content_sha
from .evaluation import compile_evaluation


class FeatureComparisonInput(Strict):
    baseline_run_id: str = Field(min_length=1,max_length=80)
    candidate_run_id: str = Field(min_length=1,max_length=80)
    model: Literal['linear','forest'] = 'linear'


def list_runs(bridge,pid,view_id):
    view=bridge._verified(pid,view_id)
    with bridge.catalog._db() as db:
        ids=db.execute('''SELECT DISTINCT r.run_id,r.created_at FROM model_task_runs r
            JOIN df_view_model_links l ON l.project_id=r.project_id AND l.task_id=r.task_id
            WHERE l.project_id=? AND l.view_id=? AND r.state='succeeded'
            ORDER BY r.created_at DESC LIMIT 20''',(pid,view_id)).fetchall()
    items=[]
    for row in ids:
        run=bridge.runs.get(pid,row['run_id'])
        if run['effective_state']!='succeeded' or not run.get('prediction_asset') or run['source_sha256']!=view['data_sha256']:
            continue
        result=run['result']
        task=bridge.tasks.get(pid,run['task_id'])
        items.append({'run_id':run['run_id'],'task_id':run['task_id'],
            'name':task['spec']['name'],'features':result['features'],
            'task_kind':result['task_kind'],'validation_kind':task['spec']['validation']['kind'],
            'fold_count':len(result['folds']),'primary_metric':result['primary_metric'],
            'summary':result['summary'],'created_at':row['created_at']})
    return {'view_id':view_id,'source_sha256':view['data_sha256'],'runs':items,'limit':20,
            'notice':'Runs are listed for selection; the comparison rechecks exact folds and signed predictions.'}


def compare(bridge,pid,view_id,request):
    if request.baseline_run_id==request.candidate_run_id:
        raise FoundationError('Select two different completed feature-set runs')
    view=bridge._verified(pid,view_id)
    verified=[]
    for run_id in (request.baseline_run_id,request.candidate_run_id):
        run=bridge.runs.get(pid,run_id)
        task=bridge.tasks.get(pid,run['task_id'])
        if task['spec']['asset_id']!='dfv_'+view_id or run['source_sha256']!=view['data_sha256']:
            raise FoundationError('Both feature experiments must use this exact signed TaskView')
        if run['effective_state']!='succeeded' or not run.get('prediction_asset'):
            raise FoundationError('Both runs must be current, successful and have signed predictions')
        path,asset=bridge.runs.predictions.verified_csv_file(pid,run['task_id'],run_id)
        evidence=compile_evaluation(view=view,view_path=bridge.foundation.view_path(pid,view_id),
            run=run,task=task,prediction_path=path,prediction_asset=asset,limit=1)
        verified.append((task,run,evidence))
    (a,ra,ea),(b,rb,eb)=verified
    sa,sb=a['spec'],b['spec']; va,vb=ra['result'],rb['result']
    # Only X may differ. Never compare different targets, encodings, calendars,
    # splits, engine versions or resource envelopes as a feature experiment.
    for key in ('task_kind','target','time','validation','asset','asset_id','version_id'):
        if sa[key]!=sb[key]: raise FoundationError('Feature experiment contract mismatch: '+key)
    for key in ('engine_version','library_versions','budget','primary_metric','metric_scope','source_rowset_sha256','sample_anchor_evidence'):
        if key not in va or key not in vb or va[key]!=vb[key]:
            raise FoundationError('Feature experiment execution mismatch: '+key)
    fa={f['column']:f for f in sa['features']}; fb={f['column']:f for f in sb['features']}
    if set(fa)==set(fb): raise FoundationError('Feature comparison requires different feature sets')
    if any(fa[k]!=fb[k] for k in fa.keys() & fb.keys()):
        raise FoundationError('Shared feature definitions differ')
    if va['features']!=list(fa) or vb['features']!=list(fb):
        raise FoundationError('Fitted X do not match task feature roles')
    if not va['sample_anchor_evidence'] or len(va['folds'])!=len(vb['folds']):
        raise FoundationError('Verified sample anchors and identical fold counts required')
    # Verify training and validation membership, not merely the split name.
    for x,y in zip(va['folds'],vb['folds']):
        required=('fold','train_rows','validation_rows','train_index_sha256','validation_index_sha256',
                  'train_sample_ids_sha256','validation_sample_ids_sha256')
        if any(k not in x or k not in y or x[k]!=y[k] for k in required) or x.get('cutoff_utc')!=y.get('cutoff_utc'):
            raise FoundationError('Actual train/validation fold membership differs')
    metric=ea['primary_metric']; model=request.model
    direction=-1 if metric=='mae' else 1
    folds=[]
    for x,y in zip(ea['fold_comparisons'],eb['fold_comparisons']):
        left=x['primary_metric'][model];right=y['primary_metric'][model]
        # Independent baseline is constant with respect to X and must agree.
        if abs(x['primary_metric']['baseline']-y['primary_metric']['baseline'])>2e-6:
            raise FoundationError('Feature-independent baseline differs on identical folds')
        folds.append({'fold':x['fold'],'train_rows':x['train_rows'],'validation_rows':x['validation_rows'],
            'train_index_sha256':x['train_index_sha256'],'validation_sample_ids_sha256':x['validation_sample_ids_sha256'],
            'baseline_metric':left,'candidate_metric':right,'improvement':round(direction*(right-left),8)})
    n=len(folds)
    out={'schema_version':'tp-feature-comparison-1.0','status':'verified','view_id':view_id,
         'source_sha256':view['data_sha256'],'lineage_sha256':view['lineage_sha256'],
         'baseline_run_id':ra['run_id'],'candidate_run_id':rb['run_id'],
         'baseline_result_sha256':ra['result_sha256'],'candidate_result_sha256':rb['result_sha256'],
         'baseline_evaluation_sha256':ea['evaluation_sha256'],'candidate_evaluation_sha256':eb['evaluation_sha256'],
         'model':model,'metric':metric,'baseline_features':list(fa),'candidate_features':list(fb),
         'added_features':sorted(fb.keys()-fa.keys()),'removed_features':sorted(fa.keys()-fb.keys()),
         'folds':folds,'mean_baseline_metric':round(sum(f['baseline_metric'] for f in folds)/n,8),
         'mean_candidate_metric':round(sum(f['candidate_metric'] for f in folds)/n,8),
         'mean_improvement':round(sum(f['improvement'] for f in folds)/n,8),
         'improved_fold_count':sum(f['improvement']>0 for f in folds),
         'interpretation':'Same signed samples, model family, budget and train/validation folds; retrospective comparison, not independent test or causal attribution.'}
    out['comparison_sha256']=content_sha(out)
    return out
