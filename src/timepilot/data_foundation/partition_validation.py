"""Development-only expanding-window comparison and row-level entity transfer.

Main boundary, model receipt and final evaluation contract stay unchanged.
Earlier folds independently fit preprocessing, ranking and candidate models.
Candidate policies must succeed on every fold. Pool MAE by validation rows.
The final frozen coefficients come from the main development fit, not a refit
on its validation labels. Entity transfer is a separate diagnostic, never a
selection input; prepared features may contain reviewed cross-entity sources.
"""
from .contracts import FoundationError
from .partition_auto_training import develop_auto, predict_model
from .partition_training import batches, Scores
import numpy as np


def _summary(dev):
    membership=dict(dev['membership']);membership['post_validation_unscored']=membership.pop('final')
    return {'train_before':dev['train_before'],'validation_before':dev['final_from'],
            'membership':membership,'train_membership_sha256':dev['train_membership_sha256'],
            'validation_membership_sha256':dev['validation_membership_sha256'],
            'train_mean_x':dev['train_mean_x'],'train_scale_x':dev['train_scale_x'],
            'ranking':dev['ranking'],'rankings_by_strategy':dev.get('rankings_by_strategy'),
            'statistical_evidence':dev.get('statistical_evidence'),
            'candidates':[{'id':c['model']['id'],'features':c['features'],'fit_rows':c['model']['fit_rows'],'validation':c['validation']} for c in dev['candidates']]}


def develop_validated(service,pid,aid,req,progress):
    starts=[*req.rolling_starts,req.train_before];ends=[*req.rolling_starts[1:],req.train_before,req.final_from] if req.rolling_starts else [req.final_from]
    folds=[];main=None
    for i,(start,end) in enumerate(zip(starts,ends,strict=True)):
        fold_req=req.model_copy(update={'train_before':start,'final_from':end,'rolling_starts':[],'holdout_entities':[]})
        main=develop_auto(service,pid,aid,fold_req,lambda phase,n,t:progress(f'fold_{i+1}_{phase}',n,t))
        folds.append(_summary(main))
    # Candidates are policy IDs (selected feature identities may vary by fold).
    maps=[{c['id']:c for c in f['candidates']} for f in folds];common=set.intersection(*(set(m) for m in maps))
    if not common:raise FoundationError('No candidate succeeded in every rolling fold')
    totals=[]
    for key in sorted(common):
        rows=[m[key]['validation']['rows'] for m in maps];values=[m[key]['validation']['mae'] for m in maps]
        totals.append({'id':key,'validation_rows':sum(rows),'pooled_mae':sum(n*v for n,v in zip(rows,values))/sum(rows),'fold_mae':values,
                       'worst_fold_mae':max(values),'feature_counts':[len(m[key]['features']) for m in maps]})
    chosen=min(totals,key=lambda a:(a['pooled_mae'],sum(a['feature_counts']),a['id']))
    main['winner']=next(c for c in main['candidates'] if c['model']['id']==chosen['id'])
    main['rolling_validation']={'folds':folds,'comparison':sorted(totals,key=lambda x:(x['pooled_mae'],x['id'])),
                               'excluded_candidate_ids':sorted(set.union(*(set(m) for m in maps))-common),
                               'selected_id':chosen['id'],'selection':'row-weighted validation MAE across disjoint chronological windows; ties prefer fewer total features then stable ID',
                               'frozen_fit':'main train boundary only; no fit on main validation','final_labels_scored':False}
    if req.holdout_entities:
        # No held-out-entity labels enter this diagnostic's fit OR selection.
        # Main model selection is independent, and may legitimately pick a
        # different policy. Only the seen-entity winner is scored on heldout.
        held=frozenset(req.holdout_entities)
        group=develop_auto(service,pid,aid,req,lambda phase,n,t:progress('entity_seen_'+phase,n,t),entity_holdout=held,entity_validation_mode='seen')
        selected=group['winner'];mean=np.asarray(group['train_mean_x']);scale=np.asarray(group['train_scale_x']);score=Scores();base=Scores();test_meta=None
        for x,y,meta in batches(service,pid,aid,req,'validation',lambda _,n,t:progress('entity_heldout_evaluate',n,t),entity_holdout=held,entity_validation_mode='heldout'):
            if meta:test_meta=meta;continue
            score.add(y,predict_model(selected['model'],x,mean,scale));base.add(y,np.full(len(y),group['train_mean_y']))
        counts=test_meta['counts'];seen_counts=group['membership']
        if counts['train']!=seen_counts['train'] or counts['validation']!=seen_counts['excluded_entity_validation'] or counts['excluded_entity_validation']!=seen_counts['validation']:
            raise FoundationError('Entity holdout membership changed between selection and evaluation')
        main['entity_validation']={'entities':req.holdout_entities,'selected_policy':selected['model']['id'],'membership':counts,
                                   'train_membership_sha256':group['train_membership_sha256'],'validation_membership_sha256':test_meta['membership_sha256'],
                                   'selection_membership_sha256':group['validation_membership_sha256'],'selection_validation':selected['validation'],
                                   'selection_mean_baseline':group['validation_mean_baseline'],'train_mean_x':group['train_mean_x'],'train_scale_x':group['train_scale_x'],
                                   'features':selected['features'],'fit_rows':selected['model']['fit_rows'],'validation':score.result(),'mean_baseline':base.result(),
                                   'used_for_selection':False,'main_model_unchanged':True,'scope':'seen-entity-only fitting and validation selection; separate held-out entity test in the same validation time window; prepared features may include known history or reviewed cross-entity sources; not a cold-start test'}
    return main
