"""Reviewed-field business configuration suggestions; never authorize a run.

Templates describe business choices, not inferred semantics or fitted models.
No values, dates, units, entity IDs, or clocks are invented from field names.
"""
from __future__ import annotations
from .contracts import Strict, FoundationError, content_sha
from pydantic import Field
from typing import Literal

TemplateId=Literal['vehicle_sales','material_price','work_order_demand','equipment_temperature','equipment_failure']
CATALOG={
 'vehicle_sales':{'title':'汽车销量预测','target':['sales_qty','sales_volume','销量','target'],'cadence':'month_start','step_seconds':None,'context_steps':24,'horizons':[1,3,6,12],'seasonal_period':12,'models':['last_value','seasonal_naive','multioutput_ridge'],'aggregation':'sum_if_same_unit_and_scope','evaluation':['MAE','WAPE','Bias','total_error'],'feature_aliases':[],'review':['确认车型唯一编码、统计口径及销量单位','排除汇总行；选择实际月初或月末口径']},
 'material_price':{'title':'物料价格预测','target':['unit_price','material_price','price','物料价格','单价','target'],'cadence':'fixed_seconds','step_seconds':86400,'context_steps':14,'horizons':[1,3,7],'seasonal_period':7,'models':['last_value','seasonal_naive','multioutput_ridge'],'aggregation':'per_entity_or_reviewed_weighted_mean','evaluation':['MAE','WAPE','Bias'],'feature_aliases':['freight','index_price','inventory_qty'],'review':['确认币种、计价单位和税费口径','期货、物流、风险事件使用已审核时点关联；未来实际值不得作为X']},
 'work_order_demand':{'title':'工单需求预测','target':['demand_qty','order_qty','需求量','工单需求量','target'],'cadence':'fixed_seconds','step_seconds':86400,'context_steps':14,'horizons':[1,3,7],'seasonal_period':7,'models':['last_value','seasonal_naive','croston_sba','multioutput_ridge'],'aggregation':'sum_if_same_unit_and_scope','evaluation':['MAE','WAPE','Bias','zero_demand_coverage'],'feature_aliases':[],'review':['区分真实零需求和数据缺失','Croston-SBA仅适用非负需求；比较基线后选模']},
 'equipment_temperature':{'title':'设备运行预测','target':['temperature_c','temperature','设备温度','温度','target'],'cadence':'fixed_seconds','step_seconds':3600,'context_steps':24,'horizons':[1,6,12],'seasonal_period':24,'models':['last_value','seasonal_naive','multioutput_ridge'],'aggregation':'per_entity','evaluation':['MAE','RMSE','Bias','domain_holdout'],'feature_aliases':['load_pct','load','power_kw','power','vibration_mm_s','负载','功率','振动'],'review':['确认设备时钟、采样频率和测量单位','历史X至多两列，按字段可用时间审核；设备/工况留出另用表格实验']},
 'equipment_failure':{'title':'设备故障分类','target':['failure_label','fault_label','quality_label','defect','故障标签','故障','不良标签'],'aggregation':'per_entity','evaluation':['average_precision','PR_AUC_trapezoid','false_positive_rate','false_negative_rate','domain_holdout'],'feature_aliases':['temperature_c','temperature','load_pct','load','power_kw','power','vibration_mm_s','温度','负载','功率','振动'],'review':['明确正负标签的业务定义、故障发生窗口与标签成熟时间','确认预测决策时刻；不得将故障后测量用作X','工况分组需直接、离散、已审核的编码字段；在特征实验单独配置']}
}

class BusinessTemplateRequest(Strict):
    template_id: TemplateId
    semantic_sha256: str=Field(pattern=r'^[a-f0-9]{64}$')
    target_column: str|None=Field(default=None,max_length=256)


def catalog():
    return [{'id':k,'title':v['title'],'task_kind':'tabular_classification' if k=='equipment_failure' else 'sequence'} for k,v in CATALOG.items()]


def _match(fields,names):
    # Specific aliases take precedence over generic canonical 'target'.
    specific=[f for f in fields if f.casefold() in {x.casefold() for x in names if x!='target'}]
    return specific or [f for f in fields if f.casefold()=='target' and 'target' in names]


def suggestion(sem,template_id,target_column=None):
    from .temporal_analysis import _eligible_semantic
    from .temporal import evidence_columns
    cfg=CATALOG[template_id];classification=template_id=='equipment_failure'
    by={f.source_column:f for f in sem.fields if f.status=='confirmed'}
    excluded=evidence_columns(sem)
    numeric={'number','float','integer','decimal','duration'}
    targets=[c for c,f in by.items() if c not in excluded and ((classification and f.semantic_type=='label') or (not classification and f.physical_type in numeric and f.semantic_type in ('measurement','currency','percentage','label') and f.availability_role not in ('future_known','static') and (f.semantic_type!='label' and f.availability_role!='postfact' or sem.label_mature_at)))]
    matches=_match(targets,cfg['target'])
    if target_column is not None and target_column not in targets:raise FoundationError('Template target must be a reviewed eligible business field')
    target=target_column if target_column is not None else matches[0] if len(matches)==1 else None
    available=[c for c,f in by.items() if c not in excluded and c!=target and f.physical_type in numeric and f.semantic_type in ('measurement','currency','percentage') and f.availability_role in ('observed','unspecified')]
    features=[c for c in available if c.casefold() in {x.casefold() for x in cfg['feature_aliases']}]
    missing=[]
    if not target:missing.append('target_selection')
    if not sem.confirmed:missing.append('confirmed_semantic')
    if not sem.entity_key:missing.append('entity_key')
    if classification:
        if not sem.event_time or sem.availability!='known_time' or not sem.label_mature_at or not sem.time_zone:missing.append('decision_and_maturity_contract')
        if len(sem.primary_key)!=1:missing.append('single_anchor_id')
        if len(features)<2:missing.append('at_least_two_reviewed_measurements_for_study')
    elif not _eligible_semantic(sem):missing.append('reviewed_actual_series_or_panel')
    defaults={k:cfg[k] for k in ('cadence','step_seconds','context_steps','horizons','seasonal_period','models') if k in cfg}
    return {'template_id':template_id,'title':cfg['title'],'task_kind':'tabular_classification' if classification else 'sequence',
            'mapping':{'entity':sem.entity_key,'event_time':sem.event_time,'known_at':sem.known_at,'consumer_received_at':sem.consumer_received_at,'label_mature_at':sem.label_mature_at,'anchor_id':sem.primary_key[0] if len(sem.primary_key)==1 else None,'target':target,'unit':by[target].unit if target else None},
            'target_candidates':targets,'name_matches':matches,'suggested_features':features if classification else features[:2],
            'sequence_defaults':defaults,'missing_roles':missing,'ready_for_review':not missing,
            'evaluation':cfg['evaluation'],'aggregation':cfg['aggregation'],'review_checklist':cfg['review'],
            'manual_inputs':['decision_at','training_cutoff','positive_label','negative_label','holdout_members'] if classification else ['entities','history_start_at','origins','decision_delay_seconds','evaluation_as_of','cadence_confirmation'],
            'scope':'configuration_suggestion_only'}


def preview(service,pid,aid,vid,request):
    sem,source,doc=service.semantic(pid,aid,vid,request.semantic_sha256)
    result=suggestion(sem,request.template_id,request.target_column)
    if doc.get('audit',{}).get('inference_target') is not None:
        result['missing_roles'].append('supervised_source_required');result['ready_for_review']=False
    result.update(asset_id=aid,version_id=vid,semantic_sha256=request.semantic_sha256,source_sha256=source['version']['data_sha256'])
    return {**result,'suggestion_sha256':content_sha(result)}
