"""Derived public method contracts. Executability comes from existing registries.

Crosswalks are conceptual correspondences, not automatic recipe conversion.
An old row-lag or rolling-window operator is not equivalent to a PIT duration
window; explicit user review and a new TaskView remain mandatory.
"""
from typing import get_args
from .contracts import FeatureRule, HISTORY_OPERATIONS, TRANSFORM_OPERATIONS
from timepilot.statistical_features import WINDOW_STATISTICS,minimum_points
from timepilot.feature_operator_registry import OPERATORS,SUPPORTED,PARAMETER_CONTROLS
from timepilot.model_adapters.preprocessing import RECIPES

CROSSWALK={
    'difference.rows':'history_diff','lag.rows':'history_last','rolling.mean':'history_mean',
    'rolling.std':'history_std','rolling.min':'history_min','rolling.max':'history_max',
    'rolling.duration.mean':'history_mean','rolling.duration.min':'history_min','rolling.duration.max':'history_max',
    'rolling.sum':'history_sum','rolling.median':'history_median','rolling.p90':'history_p90','rolling.range':'history_range',
    'rolling.cv':'history_cv','transform.log1p':'direct_log1p','transform.sqrt':'direct_sqrt','transform.abs':'direct_abs',
    'category.is_value':'category_onehot','event.since':'event_interval_seconds',
}


def catalog():
    formal=[]
    for op in get_args(FeatureRule.model_fields['operation'].annotation):
        history=op in HISTORY_OPERATIONS;numeric=(history and op!='history_count') or op in TRANSFORM_OPERATIONS
        if op in ('history_cv','direct_log1p','direct_sqrt'):unit='explicitly dimensionless input; dimensionless output'
        elif op in WINDOW_STATISTICS:unit=WINDOW_STATISTICS[op]['unit']
        elif op=='direct_zero_indicator' or op=='category_onehot':unit='1'
        elif op in ('history_count','event_count','event_active_count','graph_out_degree','graph_in_degree'):unit='count'
        elif op=='event_interval_seconds':unit='seconds'
        else:unit='source unit; business interpretation requires review'
        formal.append({'id':op,'input_schema':'FeatureRule; '+('same-entity past numeric observations' if history and numeric else 'reviewed sources, fields and relations'),
            'fit_scope':'no_fitted_parameters','uses_y':'historical_mature_target_only' if history and numeric else False,
            'causal':'PIT compiler enforced; requires reviewed semantics and clocks', 'unit_rule':unit,
            'min_support':minimum_points(op) if history else 1,'output_schema':'fixed reviewed one-hot columns' if op=='category_onehot' else 'one feature per sample; missing permitted where contract allows',
            'execution_path':'data_foundation.task_views.compile_task_view','status':'formal_executable',
            'test_id':'tests/test_feature_pipeline.py' if op in ('history_diff','history_cv') else 'TaskView family regression (see ACCEPTANCE.md)'})
    legacy=[{'id':oid,'input_schema':f'FeatureSpecV2; {op.type}; {op.input_count} inputs','fit_scope':'operator_specific_no_automatic_taskview_fit',
             'uses_y':'requires approved FeatureLab contract','causal':'legacy execution only; not certified for signed TaskView',
             'unit_rule':'FeatureLab compiler; formal equivalent requires separate unit review','min_support':'operator parameter dependent',
             'output_schema':'FeatureLab derived column','execution_path':'FeatureLab registry/compiler' if oid in SUPPORTED else None,
             'status':'legacy_executable' if oid in SUPPORTED else 'not_open', 'parameters':PARAMETER_CONTROLS.get(oid,[]),
             'formal_related_method':CROSSWALK.get(oid),'auto_convert':False,'test_id':'FeatureLab operator regression; see ACCEPTANCE.md'} for oid,op in OPERATORS.items()]
    transforms=[{'id':key,**value,'input_schema':'finite or missing signed numeric matrix, 16–20000 rows, <=16 columns',
                 'causal':'training-fold fit only; apply frozen transform to evaluation X','min_support':16,
                 'output_schema':'numeric transformed matrix; PCA component count fitted on training',
                 'execution_path':'model_adapters.tabular.fit_predict_tabular via isolated fit worker',
                 'status':'feature_study_optional_linear','test_id':'tests/test_feature_pipeline.py'} for key,value in RECIPES.items()]
    return {'formal':formal,'legacy':legacy,'fold_preprocessing':transforms,
            'large_partition_regression':{'id':'streamed_centered_ridge_v1','input_rows':[20001,1000000],'max_features':32,'max_candidates':4,'fit_scope':'pre-boundary mature labels only','validation':'chronological; maturity embargo; separate final authorization','missing_policy':'reject_non_numeric_or_missing','output':'frozen coefficients, final prediction partitions and aggregate metrics; no production inference','execution_path':'data_foundation.partition_training','test_id':'tests/test_release_v04223.py'},
            'large_partition_auto_regression':{'id':'streamed_auto_regression_v1','input_rows':[20001,1000000],'max_features':32,'max_candidates':11,'fit_scope':'pre-boundary mature labels only','validation':'same chronological validation for every candidate; maturity embargo; separate final authorization','diagnostics':'exact missing counts and moments; Pearson after train-mean imputation; sample quantiles/skew/tail descriptive only','feature_selection':'training absolute Pearson ranking; compare full eligible and top-half subsets at matching ridge penalties','models':['mean','ridge','sgd','tree'],'sgd_epochs':1,'tree_max_fit_rows':50000,'diagnostic_sample_max_rows':50000,'sample_seed':42,'missing_policy':'blank_X_only_train_mean; exclude all-missing and constant training columns; finite numeric Y required','output':'frozen numeric model state, training diagnostics, final prediction partitions and aggregate metrics; no production inference','advisory_planning':'opt-in metadata-only mode choice; deterministic fallback; user confirms training and final independently','execution_path':'data_foundation.partition_auto_training','test_id':'tests/test_release_v04224.py'},
            'large_partition_advanced_validation':{'id':'partition_advanced_validation_v1','input_rows':[20001,1000000],'mode':'auto','feature_strategy':'multi_strategy','optional_rolling_starts_max':3,'time_folds_max':4,'holdout_entities_max':64,'max_candidates_per_development_run':22,'max_development_runs':5,'max_candidate_fold_evaluations':110,'membership_preview':'one checked metadata scan; no numeric parsing, no claims or fits','selection':'row-weighted MAE on disjoint expanding chronological validation windows; only policies available on all folds; freeze main training fit','entity_validation':'separate seen-entity-only training and selection, then held-out entity evaluation; main model unchanged; prepared cross-entity history may remain','statistics':['pearson','spearman','welch_t','ks_2sample','chi_square'],'p_values':'nominal iid exploratory only, Holm within fold; no p-value selection gate','diagnostic_sample_max_rows':50000,'mi_sample_max_rows':5000,'permutation_fit_max_rows':35000,'permutation_probe_max_rows':5000,'feature_selection':['all_eligible','pearson_top_half','mutual_information_top_half','permutation_mae_top_half'],'candidate_models':['mean','ridge','sgd','tree'],'execution_path':'data_foundation.partition_validation / partition_statistics / partition_auto_training','test_id':'tests/test_release_v04226.py'},
            'future_domain_holdout':{'id':'future_domain_holdout_v1','scope':'signed temporal TaskView; 100–20000 rows; entity OR discrete numeric condition','membership':'earlier non-held domains for development; later held domains for final; maturity purge; excluded members tracked','classification':'fixed 0.5 score threshold; AP and trapezoid PR AUC; confusion matrix; FPR/FNR; training prevalence baseline','limitations':'membership isolation, not cold-start feature provenance; optional development-only calibration and threshold selection; explicit frozen policy inference; no production approval','execution_path':'data_foundation.feature_studies / domain_evaluation','test_id':'tests/test_release_v04231.py'},
            'business_templates':{'id':'reviewed_business_templates_v1','scenarios':['vehicle_sales','material_price','work_order_demand','equipment_temperature','equipment_failure'],'scope':'reviewed field suggestions only; manual confirmation of clocks, units, identities and training','execution_path':'data_foundation.business_templates','test_id':'tests/test_release_v04231.py'},
            'notice':'Conceptual crosswalk only; do not automatically convert row windows or label-aware recipes into PIT windows.'}
