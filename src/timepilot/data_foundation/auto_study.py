"""Deterministic budgeted planning over the existing signed FeatureStudies executor.
No external test values, arbitrary tools or new fitting path.
"""
from typing import Literal
from pydantic import Field, model_validator
from .contracts import Strict, FoundationError, content_sha
from .feature_studies import FeatureStudies, StudyRequest, StudySubmission

class AutoStudyRequest(Strict):
    request: StudyRequest
    max_development_fits: int=Field(default=12,ge=6,le=27)
    tool_sequence: list[Literal['recommend_preprocessing','preview_feature_study']]=Field(default_factory=lambda:['recommend_preprocessing','preview_feature_study'],min_length=2,max_length=2)

    @model_validator(mode='after')
    def validate_tools(self):
        if self.tool_sequence!=['recommend_preprocessing','preview_feature_study']:
            raise ValueError('Only the ordered read-only tool sequence is permitted')
        return self

class AutoStudySubmission(Strict):
    request: AutoStudyRequest
    auto_plan_sha256: str=Field(pattern=r'^[a-f0-9]{64}$')
    confirm: bool=False
    confirm_test_not_used: bool=False


def preview(service,pid,view_id,q):
    studies=FeatureStudies(service)
    # Explicit ablation groups are preserved. Only suggested, not explicitly
    # requested, preprocessing recipes are budgeted in this planner.
    base=q.request.model_copy(update={'preprocessing_candidates':[]})
    required=(3+len(base.ablation_groups)+int(base.compare_forest))*base.folds
    if required>q.max_development_fits:
        raise FoundationError('Mandatory feature comparisons exceed development fit budget')
    evidence=studies.recommend(pid,view_id,base)
    allowed=set(q.request.preprocessing_candidates) or {'robust','yeo_johnson','pca95'}
    recipes=[];skipped=[]
    for item in evidence['suggestions']:
        recipe=item['recipe']
        if recipe not in allowed or required+(len(recipes)+1)*base.folds>q.max_development_fits:
            skipped.append({'recipe':recipe,'reason':'not permitted or development fit budget exhausted'})
        else:recipes.append(recipe)
    chosen=StudyRequest.model_validate({**base.model_dump(),'preprocessing_candidates':recipes})
    p=studies.preview(pid,view_id,chosen)
    plan={'format':'budgeted-feature-study-plan-v1','study_plan_sha256':p['plan_sha256'],'request':chosen.model_dump(mode='json',exclude=({'domain_holdout'} if chosen.domain_holdout is None else set())|({'operating_point'} if chosen.operating_point is None else set())),'source_sha256':p['plan']['source_sha256'],'membership':p['plan']['membership'],'development_fits':len(p['plan']['variants'])*chosen.folds,'final_fits_separate':1,'tool_sequence':q.tool_sequence,'human_gated_next_tools':['submit_feature_study','confirm_final'],'max_development_fits':q.max_development_fits,'scope':'bounded_cross_family_train_fold_recommendation' if chosen.compare_forest else 'fixed_model_family_train_fold_recommendation'}
    if plan['development_fits']>q.max_development_fits:raise FoundationError('Development fit budget exceeded')
    # Numeric evidence has its own digest; floating-point roundoff in a report
    # need not change the exact executable configuration identity.
    return {'plan':plan,'auto_plan_sha256':content_sha(plan),'study_preview':p,'recommendation':evidence,'skipped':skipped,'notice':'Requires explicit submission and separate final confirmation. Only declared linear preprocessing presets and optional forest; no unconstrained hyperparameter search.'}


def submit(service,pid,view_id,q):
    if not q.confirm or not q.confirm_test_not_used:raise FoundationError('Confirm the budgeted plan and prior test non-use')
    studies=FeatureStudies(service)
    studies.auth._actor(pid)  # submission and replay both require write permission
    existing=studies.get(pid,view_id)
    omit=({'domain_holdout'} if q.request.request.domain_holdout is None else set())|({'operating_point'} if q.request.request.operating_point is None else set())
    request_sha=content_sha(q.request.model_dump(mode='json',exclude={'request':omit} if omit else None))
    if existing['status']!='not_created':
        receipt=existing.get('automatic_plan') or {}
        if receipt.get('request_sha256')!=request_sha or receipt.get('auto_plan_sha256')!=q.auto_plan_sha256:
            raise FoundationError('Existing study has a different automatic plan; no retuning is permitted')
        return existing
    p=preview(service,pid,view_id,q.request)
    if p['auto_plan_sha256']!=q.auto_plan_sha256:raise FoundationError('Automatic study plan changed')
    request=StudyRequest.model_validate(p['plan']['request'])
    receipt={'format':'automatic-study-receipt-v1','request_sha256':request_sha,'auto_plan_sha256':q.auto_plan_sha256,'study_plan_sha256':p['plan']['study_plan_sha256'],'development_fits':p['plan']['development_fits'],'max_development_fits':q.request.max_development_fits,'tool_sequence':q.request.tool_sequence}
    return studies.submit(pid,view_id,StudySubmission(request=request,plan_sha256=p['plan']['study_plan_sha256'],confirm=True,confirm_test_not_used=True),auto_receipt=receipt)
