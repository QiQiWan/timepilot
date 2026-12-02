"""Reviewed Data Foundation endpoints over existing project authorization boundary."""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, UploadFile, File, Form
from fastapi.responses import Response
from pydantic import ValidationError, BaseModel, ConfigDict, Field
from timepilot.enterprise_contract.profile import profile_signed_csv
from timepilot.enterprise_contract.impact import inspect_project_impact
from timepilot.enterprise_contract.crosswalk import audit_signed_crosswalk
from timepilot.enterprise_contract.visibility import audit_signed_visibility
from timepilot.enterprise_contract import (EnterprisePreviewRequest, inspect_enterprise_contract,
    list_templates, get_template, recommend_templates)

from .feature_proposals import FeatureProposalInput, proposals
from .forecast_calendar import CalendarPlanInput, plan as calendar_plan
from .distributions import DistributionRequest, asset_distribution
from . import statistics as statistical_analysis
from . import temporal_analysis, sequence_forecast, sequence_planning
from .sequence_planning import SequencePlanRequest, SequenceComparisonRequest
from .sequence_forecast import SequenceRequest
from .sequence_jobs import SequenceJobs, SequenceJobRequest, SequenceJobSubmission, SequenceFinalConfirmation
from .model_assets import ModelAssets, FreezeRidge, PredictFrozen
from .model_hub import ModelHub, MAX_PACKAGE_BYTES
from .model_bindings import ModelDataBindings
from .deployments import Deployments, ValidateFrozen, ApproveFrozen, ChangeDeployment, DeploymentBatch, MonitorInput
from . import frozen_study
from .frozen_study import FrozenStudyInput
from .raw_frozen import RawPredictions, RawFrozenInput, RawSourceReview, classification_csv
from .external_evaluation import ExternalEvaluation, ExternalPlanInput, ExternalDeposit, ExternalOpen, ExternalApproval
from . import result_workbench
from .result_workbench import ResultSelection
from .temporal_analysis import TemporalAnalysisRequest
from timepilot.statistical_analysis import StatisticalRequest
from . import feature_experiments
from .feature_experiments import FeatureComparisonInput
from .standardization_jobs import StandardizationJobs, ConfirmPreview
from .feature_studies import FeatureStudies, StudyRequest, StudySubmission, FinalConfirmation
from . import business_templates
from .business_templates import BusinessTemplateRequest
from . import auto_study, partitioned_views
from .partitioned_views import PartitionedViewInput, PartitionLifecycleInput, PartitionModelInput
from .partition_jobs import PartitionJobs
from .partition_forecasts import PartitionForecasts, ForecastRequest, ActualBatch
from .forecast_cycles import ForecastCycles, CycleRequest, CycleBundle, CycleState
from .actual_revisions import ActualRevision, history as actual_history, revise as revise_actual
from .forecast_monitoring import MonitorRequest, CycleMonitorRequest, monitor, cycle_monitor
from .forecast_comparison import ForecastComparisonRequest, compare_forecasts
from .maintenance_review import MaintenanceReview, MaintenanceReviews
from .forecast_workbench import ModelUse, ModelUseChange, BusinessActualBatch, business_actuals, trend, final_trend, trend_arrow
from . import partition_agent
from .partition_agent import PartitionAgentPlan
from .partition_training import PartitionTraining, PartitionTrainRequest, PartitionTrainFinal, PartitionTrainPlan, preview_plan
from .auto_study import AutoStudyRequest, AutoStudySubmission
from . import entity_mappings, quality_review
from .entity_mappings import EntityMappingInput
from .quality_review import QualityReviewInput
from .standardization import StandardizationPlan, StandardizationPublish, preview as standard_preview, publish as standard_publish, list_runs, get_run, published_rows, export_archive

from .contracts import (AssetSemantic, DatasetBundleInput, TaskViewInput,
                        FoundationError, ViewModelRequest, RelationProposalInput, WorkflowDraftInput)


class ModelDataBindingCreateInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    model_id: str=Field(min_length=1,max_length=128)
    version: str=Field(min_length=1,max_length=64)
    source_view_id: str=Field(pattern=r'^[0-9a-f]{24}$')
    mapping: dict=Field(min_length=1,max_length=32)


class ModelDataBindingJobInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    parameters: dict=Field(default_factory=dict,max_length=64)
    max_rows: int|None=Field(default=None,ge=1,le=50000)


class EnterpriseRecommendationRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    asset_id: str=Field(min_length=1,max_length=150)
    version_id: str=Field(min_length=1,max_length=150)
    domain: str|None=None


class EnterpriseDataProfileRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    asset_id: str=Field(min_length=1,max_length=150)
    version_id: str=Field(min_length=1,max_length=150)
    template_id: str=Field(min_length=2,max_length=80)
    column_map: dict[str,str]=Field(default_factory=dict,max_length=512)
    max_rows: int=Field(default=1000,ge=1,le=5000)


class EnterpriseCrosswalkRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    asset_id: str=Field(min_length=1,max_length=150)
    version_id: str=Field(min_length=1,max_length=150)
    mappings: list[dict]=Field(max_length=20000)
    columns: dict[str,str]=Field(min_length=5,max_length=5)
    max_rows: int=Field(default=1000,ge=1,le=5000)


class EnterpriseImpactRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    asset_id: str=Field(min_length=1,max_length=150)
    version_id: str=Field(min_length=1,max_length=150)
    before_contract: dict
    after_contract: dict
    column_map: dict[str,str]=Field(default_factory=dict,max_length=512)


class EnterpriseVisibilityRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    asset_id: str=Field(min_length=1,max_length=150)
    version_id: str=Field(min_length=1,max_length=150)
    template_id: str|None=None
    contract: dict|None=None
    feature_fields: list[str]=Field(min_length=1,max_length=64)
    decision_time_column: str=Field(min_length=1,max_length=256)
    valid_at_column: str|None=None
    column_map: dict[str,str]=Field(default_factory=dict,max_length=512)
    max_rows: int=Field(default=1000,ge=1,le=5000)


def create_data_foundation_router(service, model_bridge=None, standard_jobs=None, feature_studies=None, unified_runs=None, sequence_jobs=None, partition_jobs=None, model_gateway=None, model_jobs=None) -> APIRouter:
    router=APIRouter(prefix='/api/v1/projects/{pid}/data-foundation',
                     tags=['Standardized data and task views'])

    def registry():
        return ModelAssets(service,model_bridge,unified_runs=unified_runs)

    def standard_queue():
        return standard_jobs or StandardizationJobs(service)

    def invoke(action,*args,**kwargs):
        try:return action(*args,**kwargs)
        except KeyError as exc:raise HTTPException(status_code=404,detail=str(exc)) from exc
        except TimeoutError as exc:raise HTTPException(status_code=409,detail=str(exc)) from exc
        except (FoundationError, ValueError, ValidationError) as exc:
            raise HTTPException(status_code=422,detail=str(exc)) from exc

    @router.post('/task-views/calendar-plan')
    def plan_calendar(pid:str, request:CalendarPlanInput):
        return invoke(calendar_plan,service,pid,request)

    @router.get('/workflow-draft')
    def workflow_draft(pid:str):
        return invoke(service.get_workflow_draft,pid)

    @router.post('/workflow-draft')
    def save_workflow_draft(pid:str,request:WorkflowDraftInput):
        return invoke(service.save_workflow_draft,pid,request)

    @router.delete('/workflow-draft')
    def clear_workflow_draft(pid:str):
        return invoke(service.delete_workflow_draft,pid)

    @router.get('/assets/{asset_id}/versions/{version_id}/inspect')
    def inspect(pid:str,asset_id:str,version_id:str):
        return invoke(service.inspect,pid,asset_id,version_id)

    @router.post('/assets/{asset_id}/versions/{version_id}/distribution-profile')
    def distribution_profile(pid:str,asset_id:str,version_id:str,request:DistributionRequest):
        return invoke(asset_distribution,service,pid,asset_id,version_id,request)

    @router.get('/task-index')
    def task_index(pid:str,offset:int=0,limit:int=50):
        from .task_index import list_tasks
        return invoke(list_tasks,service,pid,offset,limit)

    @router.get('/feature-methods')
    def feature_methods(pid:str):
        from .method_contracts import catalog
        return invoke(lambda: (service.catalog.get(pid),catalog())[1])

    @router.get('/temporal-methods')
    def temporal_methods(pid:str):
        return invoke(temporal_analysis.methods,service,pid)

    @router.post('/assets/{asset_id}/versions/{version_id}/temporal-analysis')
    def temporal_statistics(pid:str,asset_id:str,version_id:str,request:TemporalAnalysisRequest):
        return invoke(temporal_analysis.analyze,service,pid,asset_id,version_id,request)

    @router.get('/model-adapters')
    def model_adapters(pid:str):
        from timepilot.model_adapters import capabilities
        def read():
            service.catalog.get(pid)
            return {'schema_version':'model-adapters-v1','models':capabilities()}
        return invoke(read)

    @router.get('/business-templates')
    def business_catalog(pid:str):
        return invoke(lambda: (service.catalog.get(pid), {'items':business_templates.catalog()})[1])

    @router.post('/assets/{asset_id}/versions/{version_id}/business-template')
    def business_preview(pid:str,asset_id:str,version_id:str,request:BusinessTemplateRequest):
        return invoke(business_templates.preview,service,pid,asset_id,version_id,request)

    @router.get('/sequence-models')
    def sequence_models(pid:str):
        return invoke(sequence_forecast.capabilities,service,pid)

    @router.get('/assets/{asset_id}/versions/{version_id}/sequence-context')
    def sequence_context(pid:str,asset_id:str,version_id:str):
        return invoke(sequence_forecast.context,service,pid,asset_id,version_id)

    @router.post('/assets/{asset_id}/versions/{version_id}/sequence-preflight')
    def sequence_preflight(pid:str,asset_id:str,version_id:str,request:SequenceRequest):
        return invoke(lambda:sequence_forecast.run(service,pid,asset_id,version_id,request,preflight=True))

    @router.post('/assets/{asset_id}/versions/{version_id}/sequence-forecast')
    def sequence_run(pid:str,asset_id:str,version_id:str,request:SequenceRequest,persist:bool=False):
        def execute():
            if persist:registry().auth._actor(pid)
            result=sequence_forecast.run(service,pid,asset_id,version_id,request)
            if persist:registry().save_result(pid,'sequence',result)
            return result
        return invoke(execute)

    @router.post('/assets/{asset_id}/versions/{version_id}/sequence-plan')
    def sequence_plan(pid:str,asset_id:str,version_id:str,request:SequencePlanRequest):
        return invoke(sequence_planning.plan,service,pid,asset_id,version_id,request)

    @router.post('/assets/{asset_id}/versions/{version_id}/sequence-comparison')
    def sequence_comparison(pid:str,asset_id:str,version_id:str,request:SequenceComparisonRequest,persist:bool=False):
        def execute():
            if persist:registry().auth._actor(pid)
            result=sequence_planning.compare(service,pid,asset_id,version_id,request)
            if persist:registry().save_result(pid,'comparison',result)
            return result
        return invoke(execute)

    def sequence_queue():
        return sequence_jobs or SequenceJobs(service)

    @router.post('/assets/{asset_id}/versions/{version_id}/sequence-jobs/preview')
    def sequence_job_preview(pid:str,asset_id:str,version_id:str,request:SequenceJobRequest):
        return invoke(sequence_queue().preview,pid,asset_id,version_id,request)

    @router.post('/assets/{asset_id}/versions/{version_id}/sequence-jobs')
    def sequence_job_submit(pid:str,asset_id:str,version_id:str,request:SequenceJobSubmission):
        return invoke(sequence_queue().submit,pid,asset_id,version_id,request)

    @router.get('/assets/{asset_id}/versions/{version_id}/sequence-jobs')
    def sequence_job_list(pid:str,asset_id:str,version_id:str):
        return invoke(sequence_queue().list,pid,asset_id,version_id)

    @router.get('/sequence-jobs/{job_id}')
    def sequence_job_get(pid:str,job_id:str):
        return invoke(sequence_queue().get,pid,job_id)

    @router.post('/sequence-jobs/{job_id}/cancel')
    def sequence_job_cancel(pid:str,job_id:str):
        return invoke(sequence_queue().cancel,pid,job_id)

    @router.post('/sequence-jobs/{job_id}/retry')
    def sequence_job_retry(pid:str,job_id:str):
        return invoke(sequence_queue().retry,pid,job_id)

    @router.post('/sequence-jobs/{job_id}/final')
    def sequence_job_final(pid:str,job_id:str,request:SequenceFinalConfirmation):
        return invoke(sequence_queue().confirm_final,pid,job_id,request)

    @router.post('/assets/{asset_id}/versions/{version_id}/freeze-ridge')
    def freeze_ridge(pid:str,asset_id:str,version_id:str,request:FreezeRidge):
        return invoke(registry().fit,pid,asset_id,version_id,request)

    def model_hub():
        return ModelHub(service)

    _model_jobs_instance = model_jobs
    _model_bindings_instance = None

    def model_inference_jobs():
        nonlocal _model_jobs_instance
        if _model_jobs_instance is None:
            from .model_jobs import ModelInferenceJobs
            _model_jobs_instance = ModelInferenceJobs(service)
        return _model_jobs_instance

    @router.get('/model-hub/models')
    def model_hub_list(pid: str, offset: int = 0, limit: int = 50):
        return invoke(model_hub().list_models, pid, offset, limit)

    @router.post('/model-hub/packages', status_code=201)
    async def model_hub_import(pid: str, package: UploadFile = File(...)):
        filename = package.filename or ''
        if not filename.lower().endswith('.zip'):
            raise HTTPException(status_code=415, detail='Model package must be a ZIP file')
        data = await package.read(MAX_PACKAGE_BYTES + 1)
        if len(data) > MAX_PACKAGE_BYTES:
            raise HTTPException(status_code=413, detail='Model package exceeds 512 MiB')
        return invoke(model_hub().import_package, pid, data)

    @router.get('/model-hub/models/{model_id}/versions')
    def model_hub_versions(pid: str, model_id: str):
        return invoke(model_hub().list_versions, pid, model_id)

    @router.get('/model-hub/models/{model_id}/versions/{version}')
    def model_hub_version(pid: str, model_id: str, version: str):
        return invoke(model_hub().get_version, pid, model_id, version)

    @router.post('/model-hub/custom-packages', status_code=201)
    async def model_hub_custom_package(
        pid: str,
        name: str = Form(...),
        version: str = Form(...),
        source_code: str = Form(...),
        input_schema: str = Form(...),
        output_schema: str = Form(...),
        framework: str = Form('python'),
        requirements_lock: str = Form(''),
        cpu: float = Form(1),
        memory_mb: int = Form(2048),
        gpu_count: int = Form(0),
        timeout_seconds: int = Form(60),
        max_batch_size: int = Form(256),
        weight: UploadFile | None = File(None),
    ):
        if len(source_code.encode('utf-8')) > 2 * 1024 * 1024:
            raise HTTPException(status_code=413, detail='Python source exceeds 2 MiB')
        if len(input_schema.encode('utf-8')) > 256 * 1024 or len(output_schema.encode('utf-8')) > 256 * 1024:
            raise HTTPException(status_code=413, detail='JSON contract exceeds 256 KiB')
        try:
            input_doc = json.loads(input_schema)
            output_doc = json.loads(output_schema)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail='Input and output contracts must be valid JSON') from exc
        weight_bytes = None
        weight_name = None
        if weight is not None:
            weight_name = weight.filename or 'weights.bin'
            weight_bytes = await weight.read(MAX_PACKAGE_BYTES + 1)
            if len(weight_bytes) > MAX_PACKAGE_BYTES:
                raise HTTPException(status_code=413, detail='Model weight exceeds 512 MiB')
        return invoke(model_hub().create_custom_package, pid, name=name, version=version,
                      source_code=source_code, input_schema=input_doc, output_schema=output_doc,
                      weight_name=weight_name, weight_bytes=weight_bytes,
                      requirements_lock=requirements_lock, framework=framework,
                      cpu=cpu, memory_mb=memory_mb, gpu_count=gpu_count,
                      timeout_seconds=timeout_seconds, max_batch_size=max_batch_size)

    @router.post('/model-hub/models/{model_id}/versions/{version}/build')
    def model_hub_build(pid: str, model_id: str, version: str):
        return invoke(model_hub().build, pid, model_id, version)

    @router.post('/model-hub/models/{model_id}/versions/{version}/predict')
    def model_hub_predict(pid: str, model_id: str, version: str, request: dict):
        return invoke(model_hub().predict, pid, model_id, version, request)

    @router.post('/model-hub/models/{model_id}/versions/{version}/jobs', status_code=202)
    def model_hub_submit_job(pid: str, model_id: str, version: str, request: dict):
        return invoke(model_inference_jobs().submit, pid, model_id, version, request)

    @router.get('/model-hub/jobs')
    def model_hub_jobs(pid: str, limit: int = 50):
        return invoke(model_inference_jobs().list, pid, limit)

    @router.get('/model-hub/jobs/{job_id}')
    def model_hub_job(pid: str, job_id: str):
        return invoke(model_inference_jobs().get, pid, job_id)

    @router.post('/model-hub/jobs/{job_id}/cancel')
    def model_hub_cancel_job(pid: str, job_id: str):
        return invoke(model_inference_jobs().cancel, pid, job_id)

    @router.post('/model-hub/jobs/{job_id}/retry')
    def model_hub_retry_job(pid: str, job_id: str):
        return invoke(model_inference_jobs().retry, pid, job_id)

    @router.get('/model-hub/runtime-instances')
    def model_hub_runtime_instances(pid: str, limit: int = 50):
        return invoke(model_inference_jobs().runtime_instances, pid, limit)

    def model_data_bindings():
        nonlocal _model_bindings_instance
        if _model_bindings_instance is None:
            _model_bindings_instance = ModelDataBindings(service, model_inference_jobs())
        return _model_bindings_instance

    @router.get('/model-hub/data-sources')
    def model_hub_data_sources(pid: str):
        return invoke(model_data_bindings().list_sources, pid)

    @router.get('/model-hub/binding-template')
    def model_hub_binding_template(pid: str, model_id: str, version: str, source_view_id: str):
        return invoke(model_data_bindings().suggest_mapping, pid, model_id, version, source_view_id)

    @router.get('/model-hub/bindings')
    def model_hub_bindings(pid: str, limit: int = 50):
        return invoke(model_data_bindings().list, pid, limit)

    @router.post('/model-hub/bindings', status_code=201)
    def model_hub_create_binding(pid: str, request: ModelDataBindingCreateInput):
        return invoke(model_data_bindings().create, pid, request.model_dump(mode='json'))

    @router.get('/model-hub/bindings/{binding_id}')
    def model_hub_binding(pid: str, binding_id: str):
        return invoke(model_data_bindings().get, pid, binding_id)

    @router.post('/model-hub/bindings/{binding_id}/preview')
    def model_hub_binding_preview(pid: str, binding_id: str, offset: int = 0, limit: int = 10):
        return invoke(model_data_bindings().preview, pid, binding_id, offset=offset, limit=limit)

    @router.post('/model-hub/bindings/{binding_id}/jobs', status_code=202)
    def model_hub_binding_submit(pid: str, binding_id: str, request: ModelDataBindingJobInput):
        return invoke(model_data_bindings().submit, pid, binding_id,
                      parameters=request.parameters, max_rows=request.max_rows)

    @router.get('/model-hub/binding-runs')
    def model_hub_binding_runs(pid: str, limit: int = 50):
        return invoke(model_data_bindings().list_runs, pid, limit)

    @router.get('/model-hub/binding-runs/{binding_run_id}')
    def model_hub_binding_run(pid: str, binding_run_id: str):
        return invoke(model_data_bindings().get_run, pid, binding_run_id)

    @router.post('/model-hub/binding-runs/{binding_run_id}/cancel')
    def model_hub_binding_run_cancel(pid: str, binding_run_id: str):
        return invoke(model_data_bindings().cancel_run, pid, binding_run_id)

    @router.post('/model-hub/binding-runs/{binding_run_id}/retry')
    def model_hub_binding_run_retry(pid: str, binding_run_id: str):
        return invoke(model_data_bindings().retry_run, pid, binding_run_id)

    @router.get('/model-hub/runs')
    def model_hub_runs(pid: str, limit: int = 50):
        return invoke(model_hub().list_runs, pid, limit)

    @router.get('/model-hub/runs/{run_id}')
    def model_hub_run(pid: str, run_id: str):
        return invoke(model_hub().get_run, pid, run_id)

    @router.get('/model-assets')
    def list_models_and_results(pid:str,offset:int=0,limit:int=50):
        return invoke(registry().list,pid,offset,limit)

    @router.get('/model-assets/{model_id}')
    def read_frozen_model(pid:str,model_id:str):
        return invoke(registry().model,pid,model_id)

    @router.post('/model-assets/{model_id}/predict')
    def predict_frozen_model(pid:str,model_id:str,request:PredictFrozen):
        return invoke(registry().predict,pid,model_id,request)

    def deployment_service():
        return Deployments(service,registry())

    @router.get('/model-assets/{model_id}/lifecycle')
    def model_lifecycle(pid:str,model_id:str):
        return invoke(deployment_service().status,pid,model_id)

    @router.post('/model-assets/{model_id}/validate')
    def validate_frozen(pid:str,model_id:str,request:ValidateFrozen):
        return invoke(deployment_service().validate,pid,model_id,request)

    @router.post('/model-assets/{model_id}/approve-pilot')
    def approve_pilot(pid:str,model_id:str,request:ApproveFrozen):
        return invoke(deployment_service().approve,pid,model_id,request)

    @router.get('/deployments')
    def list_deployments(pid:str):
        return invoke(deployment_service().list,pid)

    @router.get('/deployments/{slot}')
    def read_deployment(pid:str,slot:str):
        return invoke(deployment_service().get,pid,slot)

    @router.post('/deployments/{slot}')
    def change_deployment(pid:str,slot:str,request:ChangeDeployment):
        return invoke(deployment_service().change,pid,slot,request)

    @router.post('/deployments/{slot}/predict')
    def deployment_predict(pid:str,slot:str,request:DeploymentBatch):
        return invoke(deployment_service().predict,pid,slot,request)

    @router.get('/deployments/{slot}/receipts')
    def deployment_receipts(pid:str,slot:str,offset:int=0,limit:int=50):
        return invoke(deployment_service().receipts,pid,slot,offset,limit)

    @router.get('/deployments/{slot}/batches/{receipt_id}')
    def deployment_batch_receipt(pid:str,slot:str,receipt_id:str):
        return invoke(deployment_service().batch_read,pid,slot,receipt_id)

    @router.post('/deployments/{slot}/monitor')
    def deployment_monitor(pid:str,slot:str,request:MonitorInput):
        return invoke(deployment_service().monitor,pid,slot,request)

    @router.get('/deployments/{slot}/monitor/{receipt_id}')
    def read_deployment_monitor(pid:str,slot:str,receipt_id:str):
        return invoke(deployment_service().monitor_read,pid,slot,receipt_id)

    @router.get('/task-views/{view_id}/frozen-study')
    def frozen_study_info(pid:str,view_id:str):
        return invoke(frozen_study.metadata,service,pid,view_id)

    @router.post('/task-views/{view_id}/frozen-study/review-source')
    def frozen_study_review_source(pid:str,view_id:str,request:RawSourceReview):
        return invoke(lambda: RawPredictions(service).review_source(pid,view_id,request))

    @router.post('/task-views/{view_id}/frozen-study/predict-source')
    def frozen_study_source_predict(pid:str,view_id:str,request:RawFrozenInput):
        return invoke(lambda: RawPredictions(service).create(pid,view_id,request))

    @router.get('/frozen-source-results/{result_id}')
    def read_frozen_source_result(pid:str,result_id:str):
        return invoke(lambda: RawPredictions(service).get(pid,result_id))

    @router.get('/frozen-source-results/{result_id}/classification.csv')
    def download_classification_result(pid:str,result_id:str,expected_policy_sha256:str):
        data=invoke(classification_csv,service,pid,result_id,expected_policy_sha256)
        return Response(content=data,media_type='text/csv; charset=utf-8',headers={'Cache-Control':'no-store','Content-Disposition':'attachment; filename="classification_predictions.csv"'})

    @router.get('/external-evaluations')
    def external_evaluation_list(pid:str):
        return invoke(lambda: ExternalEvaluation(service).list(pid))

    @router.post('/external-evaluations')
    def external_evaluation_create(pid:str,request:ExternalPlanInput):
        return invoke(lambda: ExternalEvaluation(service).create(pid,request))

    @router.get('/external-evaluations/{case_id}')
    def external_evaluation_get(pid:str,case_id:str):
        return invoke(lambda: ExternalEvaluation(service).get(pid,case_id))

    @router.post('/external-evaluations/{case_id}/deposit')
    def external_evaluation_deposit(pid:str,case_id:str,request:ExternalDeposit):
        return invoke(lambda: ExternalEvaluation(service).deposit(pid,case_id,request))

    @router.post('/external-evaluations/{case_id}/open')
    def external_evaluation_open(pid:str,case_id:str,request:ExternalOpen):
        return invoke(lambda: ExternalEvaluation(service).open_once(pid,case_id,request))

    @router.post('/external-evaluations/{case_id}/approve')
    def external_evaluation_approve(pid:str,case_id:str,request:ExternalApproval):
        return invoke(lambda: ExternalEvaluation(service).approve(pid,case_id,request))

    @router.post('/task-views/{view_id}/frozen-study/predict')
    def frozen_study_predict(pid:str,view_id:str,request:FrozenStudyInput):
        return invoke(frozen_study.infer,service,pid,view_id,request)

    @router.get('/model-results/{result_id}')
    def read_model_result(pid:str,result_id:str):
        return invoke(registry().result,pid,result_id)

    @router.get('/model-result-rows')
    def read_result_rows(pid:str,kind:str,reference:str,offset:int=0,limit:int=100,variant:str|None=None,fold:int|None=None,expected_evidence_sha256:str|None=None):
        return invoke(registry().rows,pid,kind,reference,offset,limit,variant,fold,expected_evidence_sha256)

    @router.get('/result-directory')
    def result_directory(pid:str,offset:int=0,limit:int=50):
        return invoke(result_workbench.directory,registry(),pid,offset,limit)

    @router.get('/result-options')
    def result_options(pid:str,kind:str,reference:str,version_ref:str|None=None):
        return invoke(result_workbench.options,registry(),pid,kind,reference,version_ref)

    @router.post('/result-slice')
    def result_slice(pid:str,request:ResultSelection,offset:int=0,limit:int=50,native:bool=False):
        return invoke(result_workbench.native_page if native else result_workbench.page,registry(),pid,request,offset,limit)

    @router.post('/result-slice/report')
    def result_slice_report(pid:str,request:ResultSelection):
        return invoke(result_workbench.report,registry(),pid,request)

    @router.post('/result-slice/report-md')
    def result_slice_report_md(pid:str,request:ResultSelection):
        manifest,data=invoke(result_workbench.report_markdown,registry(),pid,request)
        return Response(content=data,media_type='text/markdown; charset=utf-8',headers={'Content-Disposition':'attachment; filename="prediction-report.md"','X-Result-Slice-SHA256':manifest['slice_sha256']})

    @router.post('/result-slice/csv')
    def result_slice_csv(pid:str,request:ResultSelection):
        manifest,data=invoke(result_workbench.export_csv,registry(),pid,request)
        return Response(content=data,media_type='text/csv; charset=utf-8',headers={'Content-Disposition':'attachment; filename="prediction-slice.csv"','X-Result-Slice-SHA256':manifest['slice_sha256']})

    @router.post('/result-slice/lineage/{prediction_id}')
    def result_slice_lineage(pid:str,prediction_id:str,request:ResultSelection):
        return invoke(result_workbench.lineage,registry(),pid,request,prediction_id)

    @router.post('/result-slice/native')
    def result_slice_native(pid:str,request:ResultSelection):
        return invoke(result_workbench.native_snapshot,registry(),pid,request)

    @router.post('/result-slice/arrow')
    def result_slice_arrow(pid:str,request:ResultSelection):
        manifest,receipt,data=invoke(result_workbench.native_arrow,registry(),pid,request)
        return Response(content=data,media_type='application/vnd.apache.arrow.stream',headers={
            'Cache-Control':'no-store','X-Result-Slice-SHA256':manifest['slice_sha256'],
            'X-Result-Evidence-SHA256':manifest['evidence_sha256'],
            'X-Native-Receipt-SHA256':receipt['receipt_sha256']})

    @router.get('/model-results/{result_id}/csv')
    def export_result_csv(pid:str,result_id:str):
        data=invoke(registry().csv,pid,result_id)
        return Response(content=data,media_type='text/csv; charset=utf-8',headers={'Content-Disposition':'attachment; filename="model-predictions.csv"'})

    @router.get('/statistical-methods')
    def statistical_methods(pid:str):
        return invoke(statistical_analysis.methods,service,pid)

    @router.get('/assets/{asset_id}/versions/{version_id}/statistical-context')
    def statistical_context(pid:str,asset_id:str,version_id:str):
        return invoke(statistical_analysis.context,service,pid,asset_id,version_id)

    @router.post('/assets/{asset_id}/versions/{version_id}/statistical-analysis')
    def statistics(pid:str,asset_id:str,version_id:str,request:StatisticalRequest):
        return invoke(statistical_analysis.analyze,service,pid,asset_id,version_id,request)

    @router.get('/enterprise-contracts/templates')
    def enterprise_templates(pid:str,domain:str|None=None,q:str|None=None,limit:int=100):
        def load_templates():
            service.catalog.get(pid)
            return list_templates(domain=domain,q=q,limit=limit)
        return invoke(load_templates)

    @router.get('/enterprise-contracts/templates/{template_id}')
    def enterprise_template(pid:str,template_id:str):
        def load_template():
            service.catalog.get(pid)
            return get_template(template_id)
        return invoke(load_template)

    @router.post('/enterprise-contracts/recommend')
    def enterprise_recommend(pid:str,request:EnterpriseRecommendationRequest):
        def run_recommend():
            source=service._source(pid,request.asset_id,request.version_id)
            return recommend_templates(source['columns'],domain=request.domain)
        return invoke(run_recommend)

    @router.post('/enterprise-contracts/preview')
    def preview_enterprise_contract(pid:str,request:EnterprisePreviewRequest):
        def inspect_enterprise():
            # Mandatory project-scoped signed asset read; never accept a path or SQL.
            source=service._source(pid,request.asset_id,request.version_id)
            if (request.contract is None) == (request.template_id is None):
                raise ValueError('Provide exactly one of contract or template_id')
            contract=request.contract if request.contract is not None else get_template(request.template_id)
            return inspect_enterprise_contract(contract,
                asset_id=request.asset_id,version_id=request.version_id,
                source_columns=source['columns'],
                source_sha256=source['manifest']['data_sha256'],
                entity_key_hint=request.entity_key_hint,column_map=request.column_map)
        return invoke(inspect_enterprise)

    @router.post('/enterprise-contracts/data-profile')
    def enterprise_data_profile(pid:str, request:EnterpriseDataProfileRequest):
        def run_profile():
            source=service._source(pid,request.asset_id,request.version_id)
            contract=get_template(request.template_id)
            return profile_signed_csv(path=source['path'],manifest=source['manifest'],
                contract=contract,asset_id=request.asset_id,
                version_id=request.version_id,column_map=request.column_map,
                max_rows=request.max_rows)
        return invoke(run_profile)

    @router.post('/enterprise-contracts/visibility-preview')
    def enterprise_visibility_preview(pid:str,request:EnterpriseVisibilityRequest):
        def run_visibility():
            # _source enforces project ownership and verifies the immutable asset.
            source=service._source(pid,request.asset_id,request.version_id)
            if (request.template_id is None)==(request.contract is None):
                raise ValueError('Provide exactly one of template_id or contract')
            contract=request.contract if request.contract is not None else get_template(request.template_id)
            return audit_signed_visibility(path=source['path'],manifest=source['manifest'],
                contract=contract,asset_id=request.asset_id,version_id=request.version_id,
                feature_fields=request.feature_fields,
                decision_time_column=request.decision_time_column,
                valid_at_column=request.valid_at_column,column_map=request.column_map,
                max_rows=request.max_rows)
        return invoke(run_visibility)

    @router.post('/enterprise-contracts/crosswalk-preview')
    def enterprise_crosswalk_preview(pid:str,request:EnterpriseCrosswalkRequest):
        def scan():
            source=service._source(pid,request.asset_id,request.version_id)
            return audit_signed_crosswalk(path=source['path'],manifest=source['manifest'],
                mappings=request.mappings,columns=request.columns,max_rows=request.max_rows)
        return invoke(scan)

    @router.post('/enterprise-contracts/change-impact')
    def enterprise_change_impact(pid:str,request:EnterpriseImpactRequest):
        def scan():
            return inspect_project_impact(service,pid,
                asset_id=request.asset_id,version_id=request.version_id,
                before=request.before_contract,after=request.after_contract,
                column_map=request.column_map)
        return invoke(scan)

    @router.post('/entity-mappings',status_code=201)
    def register_entity_mapping(pid:str,request:EntityMappingInput):
        return invoke(entity_mappings.register,service,pid,request)

    @router.get('/entity-mappings')
    def entity_mapping_list(pid:str):
        return invoke(entity_mappings.list_sets,service,pid)

    @router.get('/entity-mappings/{mapping_set_id}')
    def entity_mapping(pid:str,mapping_set_id:str):
        return invoke(entity_mappings.get,service,pid,mapping_set_id)

    @router.post('/quality-reviews',status_code=201)
    def compare_quality(pid:str,request:QualityReviewInput):
        return invoke(quality_review.compare,service,pid,request)

    @router.get('/quality-reviews')
    def quality_reviews(pid:str):
        return invoke(quality_review.list_reviews,service,pid)

    @router.get('/quality-reviews/{review_id}')
    def quality_review_record(pid:str,review_id:str):
        return invoke(quality_review.get,service,pid,review_id)

    @router.post('/standardization-jobs/preview',status_code=202)
    def submit_standard_preview(pid:str,request:StandardizationPlan):
        return invoke(standard_queue().submit_preview,pid,request)

    @router.post('/standardization-jobs/publish',status_code=202)
    def submit_standard_publish(pid:str,request:ConfirmPreview):
        return invoke(standard_queue().submit_publish,pid,request)

    @router.get('/standardization-jobs/{job_id}')
    def standard_job(pid:str,job_id:str):
        return invoke(standard_queue().get,pid,job_id)

    @router.get('/assets/{asset_id}/versions/{version_id}/standardization-jobs')
    def standard_job_list(pid:str,asset_id:str,version_id:str):
        return invoke(standard_queue().list,pid,asset_id,version_id)

    @router.post('/standardization-jobs/{job_id}/cancel')
    def cancel_standard_job(pid:str,job_id:str):
        return invoke(standard_queue().cancel,pid,job_id)

    @router.post('/standardization-jobs/{job_id}/retry')
    def retry_standard_job(pid:str,job_id:str):
        return invoke(standard_queue().retry,pid,job_id)

    @router.post('/standardizations/preview')
    def preview_standardization(pid:str,request:StandardizationPlan):
        return invoke(standard_preview,service,pid,request)

    @router.post('/standardizations/publish',status_code=201)
    def publish_standardization(pid:str,request:StandardizationPublish):
        return invoke(standard_publish,service,pid,request)

    @router.get('/standardizations/{run_id}/rows')
    def standard_rows(pid:str,run_id:str,limit:int=50,offset:int=0):
        return invoke(published_rows,service,pid,run_id,limit,offset)

    @router.get('/standardizations/{run_id}/download')
    def standard_download(pid:str,run_id:str):
        data=invoke(export_archive,service,pid,run_id)
        return Response(content=data,media_type='application/zip',headers={
            'Content-Disposition':f'attachment; filename="standard_asset_{run_id}.zip"','Cache-Control':'no-store'})

    @router.get('/standardizations/{run_id}')
    def get_standardization(pid:str,run_id:str):
        return invoke(get_run,service,pid,run_id)

    @router.get('/assets/{asset_id}/versions/{version_id}/standardizations')
    def asset_standardizations(pid:str,asset_id:str,version_id:str):
        return invoke(list_runs,service,pid,asset_id,version_id)

    @router.post('/semantics',status_code=201)
    def confirm_semantics(pid:str,request:AssetSemantic):
        return invoke(service.register_semantic,pid,request)

    @router.get('/assets/{asset_id}/versions/{version_id}/semantics/{semantic_sha256}')
    def semantic(pid:str,asset_id:str,version_id:str,semantic_sha256:str):
        def get():
            item,source,doc=service.semantic(pid,asset_id,version_id,semantic_sha256)
            return {'semantic':item.model_dump(mode='json'),
                    'source_sha256':doc['source_sha256'],'semantic_sha256':semantic_sha256,
                    'audit':doc['audit']}
        return invoke(get)

    @router.post('/relations/suggest')
    def suggest_relations(pid:str,request:RelationProposalInput):
        return invoke(service.suggest_relations,pid,request)

    @router.post('/relations/preview')
    def preview_relation_quality(pid:str,request:DatasetBundleInput):
        return invoke(service.preview_relation_quality,pid,request)

    @router.post('/bundles',status_code=201)
    def freeze_bundle(pid:str,request:DatasetBundleInput):
        return invoke(service.create_bundle,pid,request)

    @router.get('/bundles/{bundle_id}')
    def bundle(pid:str,bundle_id:str):
        return invoke(service.bundle,pid,bundle_id)

    @router.post('/feature-candidates')
    def feature_candidates(pid:str,request:FeatureProposalInput):
        return invoke(proposals,service,pid,request)

    def partition_queue():
        return partition_jobs or PartitionJobs(service)

    @router.post('/partition-jobs',status_code=202)
    def partition_submit(pid:str,request:PartitionedViewInput):
        return invoke(partition_queue().submit,pid,request)

    @router.get('/partition-jobs')
    def partition_jobs_list(pid:str):
        return invoke(partition_queue().list,pid)

    @router.get('/partition-jobs/{job_id}')
    def partition_job_get(pid:str,job_id:str):
        return invoke(partition_queue().get,pid,job_id)

    @router.post('/partition-jobs/{job_id}/cancel')
    def partition_job_cancel(pid:str,job_id:str):
        return invoke(partition_queue().cancel,pid,job_id)

    @router.post('/partition-jobs/{job_id}/retry')
    def partition_job_retry(pid:str,job_id:str):
        return invoke(partition_queue().retry,pid,job_id)

    @router.post('/partitioned-task-views/{asset_id}/training-plan')
    def partition_train_plan(pid:str,asset_id:str,request:PartitionTrainPlan):
        return invoke(preview_plan,service,pid,asset_id,request,model_gateway)

    @router.post('/partitioned-task-views/{asset_id}/training-agent-plan')
    def partition_train_agent_plan(pid:str,asset_id:str,request:PartitionAgentPlan):
        return invoke(partition_agent.plan,service,pid,asset_id,request,model_gateway)

    @router.post('/partitioned-task-views/{asset_id}/training',status_code=202)
    def partition_train(pid:str,asset_id:str,request:PartitionTrainRequest):
        return invoke(PartitionTraining(service).submit,pid,asset_id,request)

    # Version-pinned reviewed-source prediction and monitoring.
    @router.get('/forecast-runtime-status')
    def forecast_runtime_status(pid:str):
        return invoke(ForecastCycles(service).status,pid)

    @router.get('/forecast-cycles')
    def forecast_cycles_list(pid:str):
        return invoke(ForecastCycles(service).list,pid)

    @router.post('/forecast-cycles',status_code=201)
    def forecast_cycles_create(pid:str,request:CycleRequest):
        return invoke(ForecastCycles(service).create,pid,request)

    @router.get('/forecast-cycles/{cycle_id}/history')
    def forecast_cycles_history(pid:str,cycle_id:str):
        return invoke(ForecastCycles(service).history,pid,cycle_id)

    @router.post('/forecast-cycles/{cycle_id}/bundles')
    def forecast_cycles_register(pid:str,cycle_id:str,request:CycleBundle):
        return invoke(ForecastCycles(service).register,pid,cycle_id,request)

    @router.post('/forecast-cycles/{cycle_id}/state')
    def forecast_cycles_state(pid:str,cycle_id:str,request:CycleState):
        return invoke(ForecastCycles(service).change,pid,cycle_id,request)

    @router.post('/forecast-cycles/{cycle_id}/monitor')
    def forecast_cycle_monitor(pid:str,cycle_id:str,request:CycleMonitorRequest):
        return invoke(cycle_monitor,service,pid,cycle_id,request)

    @router.post('/partition-forecasts/{job_id}/monitor')
    def forecast_monitor(pid:str,job_id:str,request:MonitorRequest):
        return invoke(monitor,service,pid,job_id,request)

    @router.post('/forecast-comparison')
    def compare_frozen_forecasts(pid:str,request:ForecastComparisonRequest):
        return invoke(compare_forecasts,service,pid,request)

    @router.post('/forecast-maintenance/reviews')
    def submit_maintenance_review(pid:str,request:MaintenanceReview):
        return invoke(MaintenanceReviews(service).submit,pid,request)

    @router.get('/forecast-maintenance/{name}/history')
    def maintenance_review_history(pid:str,name:str,offset:int=0,limit:int=50):
        return invoke(MaintenanceReviews(service).list,pid,name,offset,limit)

    @router.get('/forecast-model-use')
    def forecast_model_use_list(pid:str):
        return invoke(ModelUse(service).list,pid)

    @router.post('/forecast-model-use')
    def forecast_model_use_change(pid:str,request:ModelUseChange):
        return invoke(ModelUse(service).change,pid,request)

    @router.get('/forecast-model-use/{name}/history')
    def forecast_model_use_history(pid:str,name:str,offset:int=0,limit:int=50):
        return invoke(ModelUse(service).history,pid,name,offset,limit)

    @router.get('/partition-forecast-models')
    def forecast_models(pid:str):
        return invoke(PartitionForecasts(service).versions,pid)

    @router.get('/partition-forecast-models/{job_id}')
    def forecast_model_version(pid:str,job_id:str):
        return invoke(PartitionForecasts(service).version,pid,job_id)

    @router.post('/partition-forecast-models/{job_id}/review-source',status_code=201)
    def forecast_review_source(pid:str,job_id:str,request:RawSourceReview):
        return invoke(PartitionForecasts(service).review_source,pid,job_id,request)

    @router.get('/partition-forecasts')
    def forecast_list(pid:str):
        return invoke(PartitionForecasts(service).list,pid)

    @router.post('/partition-forecasts/preflight')
    def forecast_preflight(pid:str,request:ForecastRequest):
        return invoke(PartitionForecasts(service).preflight,pid,request)

    @router.post('/partition-forecasts',status_code=202)
    def forecast_submit(pid:str,request:ForecastRequest):
        return invoke(PartitionForecasts(service).submit,pid,request)

    @router.get('/partition-forecasts/{job_id}')
    def forecast_get(pid:str,job_id:str):
        return invoke(PartitionForecasts(service).get,pid,job_id)

    @router.post('/partition-forecasts/{job_id}/retry',status_code=202)
    def forecast_retry(pid:str,job_id:str):
        return invoke(PartitionForecasts(service).retry,pid,job_id)

    @router.post('/partition-forecasts/{job_id}/cancel')
    def forecast_cancel(pid:str,job_id:str):
        return invoke(PartitionForecasts(service).cancel,pid,job_id)

    @router.get('/partition-forecasts/{job_id}/manifest')
    def forecast_manifest(pid:str,job_id:str):
        return invoke(PartitionForecasts(service).manifest,pid,job_id)

    @router.get('/partition-forecasts/{job_id}/query')
    def forecast_query(pid:str,job_id:str,offset:int=0,limit:int=50):
        return invoke(PartitionForecasts(service).query,pid,job_id,offset,limit)

    @router.get('/partition-forecasts/{job_id}/parts/{number}/{kind}')
    def forecast_download(pid:str,job_id:str,number:int,kind:str):
        raw=invoke(PartitionForecasts(service).download,pid,job_id,number,kind)
        return Response(content=raw,media_type='text/csv; charset=utf-8' if kind=='data' else 'application/json',headers={'Cache-Control':'no-store','Content-Disposition':f'attachment; filename="forecast_{number:05}'+('.csv' if kind=='data' else '.json')+'"'})

    @router.get('/partition-forecasts/{job_id}/trend')
    def forecast_trend(pid:str,job_id:str,entity:str='',start:str='',end:str='',axis:str='target',bucket:str='month',aggregation:str='mean'):
        return invoke(trend,service,pid,job_id,entity,start,end,axis,bucket,aggregation)

    @router.get('/partition-forecasts/{job_id}/trend/arrow')
    def forecast_trend_arrow(pid:str,job_id:str,expected_sha256:str,entity:str='',start:str='',end:str='',axis:str='target',bucket:str='month',aggregation:str='mean'):
        raw=invoke(trend_arrow,service,pid,job_id,expected_sha256,entity,start,end,axis,bucket,False,aggregation)
        return Response(content=raw,media_type='application/vnd.apache.arrow.stream',headers={'Cache-Control':'no-store','X-Trend-SHA256':expected_sha256})

    @router.post('/partition-forecasts/{job_id}/business-actuals/preflight')
    def forecast_business_actuals_preflight(pid:str,job_id:str,request:BusinessActualBatch):
        return invoke(business_actuals,service,pid,job_id,request,True)

    @router.post('/partition-forecasts/{job_id}/business-actuals')
    def forecast_business_actuals(pid:str,job_id:str,request:BusinessActualBatch):
        return invoke(business_actuals,service,pid,job_id,request)

    @router.get('/partition-forecasts/{job_id}/actuals/{sample_id}/history')
    def forecast_actual_history(pid:str,job_id:str,sample_id:str):
        return invoke(actual_history,PartitionForecasts(service),pid,job_id,sample_id)

    @router.post('/partition-forecasts/{job_id}/actual-revisions')
    def forecast_actual_revision(pid:str,job_id:str,request:ActualRevision):
        return invoke(revise_actual,PartitionForecasts(service),pid,job_id,request)

    @router.post('/partition-forecasts/{job_id}/actuals')
    def forecast_actuals(pid:str,job_id:str,request:ActualBatch):
        return invoke(PartitionForecasts(service).backfill,pid,job_id,request)

    @router.get('/partition-training')
    def partition_training_list(pid:str):
        return invoke(PartitionTraining(service).list,pid)

    @router.get('/partition-training/{job_id}')
    def partition_training_get(pid:str,job_id:str):
        return invoke(PartitionTraining(service).get,pid,job_id)

    @router.get('/partition-training/{job_id}/prediction-asset/trend')
    def partition_final_trend(pid:str,job_id:str,entity:str='',start:str='',end:str='',axis:str='decision',bucket:str='month',aggregation:str='mean'):
        return invoke(final_trend,service,pid,job_id,entity,start,end,axis,bucket,aggregation)

    @router.get('/partition-training/{job_id}/prediction-asset/trend/arrow')
    def partition_final_trend_arrow(pid:str,job_id:str,expected_sha256:str,entity:str='',start:str='',end:str='',axis:str='decision',bucket:str='month',aggregation:str='mean'):
        raw=invoke(trend_arrow,service,pid,job_id,expected_sha256,entity,start,end,axis,bucket,True,aggregation)
        return Response(content=raw,media_type='application/vnd.apache.arrow.stream',headers={'Cache-Control':'no-store','X-Trend-SHA256':expected_sha256})

    @router.get('/partition-training/{job_id}/prediction-asset')
    def partition_prediction_asset(pid:str,job_id:str):
        from . import partition_model_results as results
        return invoke(results.manifest,service,pid,job_id)

    @router.get('/partition-training/{job_id}/prediction-asset/query')
    def partition_prediction_query(pid:str,job_id:str,entity:str='',start:str='',end:str='',offset:int=0,limit:int=50,group:str='entity',group_offset:int=0):
        from . import partition_model_results as results
        return invoke(results.query,service,pid,job_id,entity,start,end,offset,limit,group,group_offset)

    @router.get('/partition-training/{job_id}/prediction-asset/model')
    def partition_prediction_model(pid:str,job_id:str):
        from . import partition_model_results as results
        data=invoke(results.download,service,pid,job_id,'model')
        return Response(content=data,media_type='application/json',headers={'Cache-Control':'no-store','Content-Disposition':'attachment; filename="frozen_model.json"'})

    @router.get('/partition-training/{job_id}/prediction-asset/report')
    def partition_prediction_report(pid:str,job_id:str):
        from . import partition_model_results as results
        data=invoke(results.download,service,pid,job_id,'report')
        return Response(content=data,media_type='text/markdown; charset=utf-8',headers={'Cache-Control':'no-store','Content-Disposition':'attachment; filename="frozen_evaluation.md"'})

    @router.get('/partition-training/{job_id}/prediction-asset/lineage/{sample_id}')
    def partition_prediction_lineage(pid:str,job_id:str,sample_id:str):
        from . import partition_model_results as results
        return invoke(results.lineage,service,pid,job_id,sample_id)

    @router.get('/partition-training/{job_id}/prediction-asset/parts/{number}')
    def partition_prediction_part(pid:str,job_id:str,number:int):
        from . import partition_model_results as results
        data=invoke(results.download,service,pid,job_id,'data',number)
        return Response(content=data,media_type='text/csv; charset=utf-8',headers={'Cache-Control':'no-store','Content-Disposition':f'attachment; filename="prediction_{number:05}.csv"'})

    @router.post('/partition-training/{job_id}/final',status_code=202)
    def partition_training_final(pid:str,job_id:str,request:PartitionTrainFinal):
        return invoke(PartitionTraining(service).confirm_final,pid,job_id,request)

    @router.post('/partition-training/{job_id}/retry',status_code=202)
    def partition_training_retry(pid:str,job_id:str):
        return invoke(PartitionTraining(service).retry,pid,job_id)

    @router.post('/partitioned-task-views/{asset_id}/model-view',status_code=201)
    def partition_model_view(pid:str,asset_id:str,request:PartitionModelInput):
        return invoke(partitioned_views.model_view,service,pid,asset_id,request)

    @router.get('/partitioned-task-views/{asset_id}/history')
    def partition_history(pid:str,asset_id:str):
        return invoke(partitioned_views.lifecycle_history,service,pid,asset_id)

    @router.post('/partitioned-task-views',status_code=201)
    def partitioned_create(pid:str,request:PartitionedViewInput):
        return invoke(partitioned_views.create,service,pid,request)

    @router.get('/partitioned-task-views')
    def partitioned_list(pid:str,offset:int=0,limit:int=50,status:str='all'):
        return invoke(partitioned_views.list_assets,service,pid,offset,limit,status)

    @router.post('/partitioned-task-views/{asset_id}/lifecycle')
    def partitioned_lifecycle(pid:str,asset_id:str,request:PartitionLifecycleInput):
        return invoke(partitioned_views.lifecycle,service,pid,asset_id,request)

    @router.get('/partitioned-task-views/{asset_id}')
    def partitioned_get(pid:str,asset_id:str):
        return invoke(partitioned_views.get,service,pid,asset_id)

    @router.get('/partitioned-task-views/{asset_id}/parts/{number}/{kind}')
    def partitioned_part(pid:str,asset_id:str,number:int,kind:str):
        contents=invoke(partitioned_views.part,service,pid,asset_id,number,kind)
        return Response(content=contents,media_type='text/csv; charset=utf-8' if kind=='data' else 'application/json',headers={'Cache-Control':'no-store','Content-Disposition':f'attachment; filename="partition_{number:05}.{"csv" if kind=="data" else "json"}"'})

    @router.post('/task-views/preview')
    def preview(pid:str,request:TaskViewInput):
        return invoke(service.preview_view,pid,request)

    @router.post('/task-views/materialize',status_code=201)
    def materialize(pid:str,request:TaskViewInput):
        return invoke(service.publish_view,pid,request)

    @router.get('/task-views/{view_id}/rows')
    def rows(pid:str,view_id:str,limit:int=50,offset:int=0):
        return invoke(lambda:service.view_rows(pid,view_id,limit=limit,offset=offset))

    @router.get('/task-views/{view_id}/download')
    def download(pid:str,view_id:str):
        contents=invoke(lambda:service.view_csv_bytes(pid,view_id))
        return Response(content=contents,media_type='text/csv; charset=utf-8',
                        headers={'Content-Disposition':f'attachment; filename="task_view_{view_id}.csv"',
                                 'Cache-Control':'no-store'})

    @router.get('/task-views/{view_id}')
    def view(pid:str,view_id:str,sample_id:str|None=None):
        return invoke(lambda:service.view(pid,view_id,sample_id=sample_id))

    if model_bridge is not None:
        def studies():
            return feature_studies or FeatureStudies(service)

        @router.post('/task-views/{view_id}/feature-study/auto-plan')
        def auto_study_plan(pid:str,view_id:str,request:AutoStudyRequest):
            return invoke(auto_study.preview,service,pid,view_id,request)

        @router.post('/task-views/{view_id}/feature-study/auto-submit',status_code=201)
        def auto_study_submit(pid:str,view_id:str,request:AutoStudySubmission):
            return invoke(auto_study.submit,service,pid,view_id,request)

        @router.post('/task-views/{view_id}/feature-study/recommend')
        def study_recommend(pid:str,view_id:str,request:StudyRequest):
            return invoke(studies().recommend,pid,view_id,request)

        @router.post('/task-views/{view_id}/feature-study/preview')
        def study_preview(pid:str,view_id:str,request:StudyRequest):
            return invoke(studies().preview,pid,view_id,request)

        @router.post('/task-views/{view_id}/feature-study',status_code=201)
        def study_submit(pid:str,view_id:str,request:StudySubmission):
            return invoke(studies().submit,pid,view_id,request)

        @router.get('/task-views/{view_id}/feature-study')
        def study_get(pid:str,view_id:str):
            return invoke(studies().get,pid,view_id)

        @router.get('/task-views/{view_id}/feature-study/evidence')
        def study_evidence(pid:str,view_id:str,variant_id:str,fold:int,offset:int=0,limit:int=100):
            return invoke(studies().evidence,pid,view_id,variant_id,fold,offset,limit)

        @router.post('/task-views/{view_id}/feature-study/final')
        def study_final(pid:str,view_id:str,request:FinalConfirmation):
            return invoke(studies().confirm_final,pid,view_id,request)

        @router.get('/task-views/{view_id}/feature-experiments/runs')
        def feature_experiment_runs(pid:str,view_id:str):
            return invoke(feature_experiments.list_runs,model_bridge,pid,view_id)

        @router.post('/task-views/{view_id}/feature-experiments/compare')
        def compare_feature_experiments(pid:str,view_id:str,request:FeatureComparisonInput):
            return invoke(feature_experiments.compare,model_bridge,pid,view_id,request)

        @router.get('/task-views/{view_id}/model-task/preview')
        def model_preview(pid:str,view_id:str):
            return invoke(model_bridge.available_features,pid,view_id)

        @router.get('/task-views/{view_id}/model-task/latest')
        def model_latest(pid:str,view_id:str):
            return invoke(model_bridge.latest_task,pid,view_id)

        @router.get('/task-views/{view_id}/model-task/evaluation')
        def model_evaluation(pid:str,view_id:str,offset:int=0,limit:int=12,
                             sample_id:str|None=None):
            return invoke(lambda:model_bridge.evaluation(pid,view_id,offset=offset,
                                                        limit=limit,sample_id=sample_id))

        @router.post('/task-views/{view_id}/model-task',status_code=201)
        def model_task(pid:str,view_id:str,request:ViewModelRequest):
            return invoke(model_bridge.register_task,pid,view_id,request)

    return router
