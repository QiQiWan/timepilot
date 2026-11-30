"""Read-only reuse of the actual final-study model on explicit numeric X.

The supplied matrix is not an audited TaskView and cannot be published as a
production forecast. No arbitrary weight upload or model fitting is exposed.
"""
from __future__ import annotations
from typing import Annotated
from pydantic import Field
from .contracts import Strict, FoundationError, content_sha
from .feature_studies import FeatureStudies, StudyRequest, _source, _membership, _arrays
from timepilot.model_adapters.frozen_tabular import predict, training_digest
from .classification_operating_point import verified_inference_policy, inference_outputs

class FrozenStudyInput(Strict):
    expected_state_sha256: str=Field(pattern=r'^[a-f0-9]{64}$')
    features: list[str]=Field(min_length=1,max_length=16)
    rows: list[Annotated[list[float|None],Field(min_length=1,max_length=16)]]=Field(min_length=1,max_length=5000)
    confirm_precomputed_features: bool=False
    expected_policy_sha256: str|None=Field(default=None,pattern=r'^[a-f0-9]{64}$')


def _read(service,pid,view_id):
    q=FeatureStudies(service);actor=q.auth._actor(pid,write=False);row=q._row(pid,view_id,actor)
    if not row:raise KeyError('Frozen study not found')
    if row['status']!='completed':raise FoundationError('Completed final study required')
    q.get(pid,view_id)  # verify plan, source and final/development receipts
    plan=q._document(row,'plan');final=q._document(row,'final');state=final.get('model_state')
    if not state:raise FoundationError('Historical study has no frozen state; do not replay final holdout')
    if content_sha(state)!=final.get('model_state_sha256') or state['features']!=final['features'] or state['family']!=final['model'] or state['recipe']!=final.get('preprocessing','default'):
        raise FoundationError('Frozen study state mismatch')
    req=StudyRequest.model_validate(plan['request']);view,rows,ids=_source(service,pid,view_id)
    membership,dev,_,_=_membership(view,rows,ids,req)
    if membership!=plan['membership']:raise FoundationError('Frozen study membership changed')
    x,y=_arrays(rows,dev,final['features'],req)
    if state['training_rows']!=len(x) or state['training_matrix_sha256']!=training_digest(x,y) or state['task']!=('binary_classification' if req.task_kind=='tabular_classification' else 'regression'):raise FoundationError('Frozen training matrix changed')
    return state,final,row,req


def policy_for(row, final, state):
    development=FeatureStudies._document(row,'development')
    return verified_inference_policy(final,development,state)


def metadata(service,pid,view_id):
    state,final,row,req=_read(service,pid,view_id)
    return {'format':state['format'],'state_sha256':final['model_state_sha256'],'final_sha256':row['final_sha256'],'features':state['features'],'training_rows':state['training_rows'],'family':state['family'],'recipe':state['recipe'],'task':state['task'],'positive_label':req.positive_label,'negative_label':req.negative_label,'scope':'precomputed_x_preview_not_pit_verified','classification_policy':policy_for(row,final,state)}


def infer(service,pid,view_id,request):
    if not request.confirm_precomputed_features:raise FoundationError('Confirm caller-provided feature matrix and time availability; not production inference')
    state,final,row,req=_read(service,pid,view_id)
    if request.expected_state_sha256!=final['model_state_sha256']:raise FoundationError('Frozen study state identity differs')
    if any(len(r)!=len(request.features) for r in request.rows):raise FoundationError('Input row width differs')
    import numpy as np
    x=np.asarray(request.rows,dtype=float)
    if np.any(np.abs(x[~np.isnan(x)])>1e100) or np.isinf(x).any():raise FoundationError('Unsafe numeric input magnitude')
    values=predict(state,x,request.features)
    doc={'format':'frozen-study-preview-v1','view_id':view_id,'final_sha256':row['final_sha256'],'state_sha256':final['model_state_sha256'],'input_sha256':content_sha(request.rows),'features':request.features,'prediction_kind':'positive_class_probability' if req.task_kind=='tabular_classification' else 'numeric_forecast','positive_label':req.positive_label,'predictions':values.tolist(),'scope':'precomputed_x_preview_not_pit_verified','notice':'Caller supplies already compiled features; no source/time verification or production approval of these X. Not saved as a verified prediction asset.'}
    adjusted=inference_outputs(values,policy_for(row,final,state) if request.expected_policy_sha256 else None,request.expected_policy_sha256,req.positive_label,req.negative_label)
    if adjusted:doc.update(adjusted)
    doc['receipt_sha256']=content_sha(doc);return doc
