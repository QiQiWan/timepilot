"""Export the current feature capabilities from executable schema/registries."""
from __future__ import annotations
import json
import sys
from pathlib import Path
from typing import get_args
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from timepilot.data_foundation.contracts import FeatureRule
from timepilot.feature_operator_registry import OPERATORS, SUPPORTED, PARAMETER_CONTROLS
from timepilot.feature_expression import ALLOWED_FUNCTIONS
from timepilot.feature_advanced import TSFreshRecipe, FeaturetoolsRecipe
from timepilot.statistical_analysis import METHODS
from timepilot.statistical_features import WINDOW_STATISTICS
from timepilot.temporal_statistics import METHODS as TEMPORAL_METHODS
from timepilot.feature_selection import RANK_METHODS
from timepilot.data_foundation.feature_studies import STUDY_VARIANTS
from timepilot.data_foundation.sequence_forecast import MODELS as SEQUENCE_MODELS
from timepilot.spectral_features import SPECTRAL_FEATURES
from timepilot.model_adapters import catalog as adapter_catalog
from timepilot.data_foundation.method_contracts import catalog as method_contracts


def catalog():
    from dataclasses import asdict
    return {'taskview_operations': list(get_args(FeatureRule.model_fields['operation'].annotation)),
            'method_contracts':method_contracts(),
            'statistical_tests': [{'id':k,**v} for k,v in METHODS.items()],
            'temporal_diagnostics': [{'id':k,**v} for k,v in TEMPORAL_METHODS.items()],
            'feature_study_variants': list(STUDY_VARIANTS),
            'sequence_spectral_features': [{'id':k,**v} for k,v in SPECTRAL_FEATURES.items()],
            'sequence_models': [{'id':k,**v} for k,v in SEQUENCE_MODELS.items()],
            'model_adapters': adapter_catalog(),
            'model_artifacts': [{'id':'frozen-sequence-ridge-v1','model':'multioutput_ridge','format':'numeric_json','scope':'candidate_or_validated_internal_pilot'}, {'id':'frozen-tabular-numeric-v1','models':['tabular_ridge','tabular_logistic','tabular_random_forest'],'format':'numeric_json','scope':'final_study_precomputed_x_or_reviewed_raw_prediction'}],
            'pilot_deployment': {'scope':'internal_pilot_only','model':'multioutput_ridge','batch_requests':5,'production_eligible':False,'monitor':['coverage','mae','bias','wape']},
            'result_analysis': {'format':'prediction-slice-v1','metrics':{'numeric':['mae','rmse','bias','wape'],'binary':['brier','average_precision','roc_auc','tp','fp','tn','fn']},'diagnostics':['signed_residual_histogram','probability_calibration'],'max_source_rows':5000,'native_status':'requires_real_dependency_acceptance'},
            'result_readers': ['sequence','comparison','study_development','study_final','tabular','tabular_frozen'],
            'partition_result_reader':{'directory_kind':'partition_final','format':'partition-regression-result-v1','model_format':'partition-frozen-regression-v1','max_rows':1000000,'max_page_rows':200,'max_group_page':50,'groups':['entity','month'],'index':'verified_sqlite','production_eligible':False},
            'prepared_partition_inference':{'format':'prepared-partition-inference-v1','max_rows':1000000,'partition_rows':[100,20000],'scope':'offline_prepared_numeric_features_only','production_eligible':False},
            'partition_forecast_workflow':{'format':'pit-partition-forecast-v1','max_anchor_rows':1000000,'max_total_source_rows':4000000,'partition_rows':[100,20000],'max_asset_bytes':1073741824,'source':'reviewed_compatible_published_versions','schedule':'one_shot_fixed_inputs','actuals':'append_monitoring_max_5000_per_batch_explicit_versioned_corrections','production_eligible':False},
            'forecast_cycles':{'scope':'partition_frozen_regression_single_host','interval_seconds':[60,31622400],'model':'fixed_sha256','version_selection':'latest_reviewed_registered_at_or_before_due','missing_data':'record_blocked_slot_no_fallback','recovery':'durable_bound_request_replay_and_committed_manifest_verification','queue_capacity':'defer_bound_slot_preserve_original_cutoff','runtime_status':'owner_project_counts','min_rows_per_slot':[1,1000000],'production_eligible':False},
            'forecast_monitoring':{'reference':'original_training_membership_before_imputation','reference_storage':'private_digest_verified_frozen_profile_legacy_scan_fallback','drift':['psi','sampled_ks_d','missing_rate_change'],'ks_sample_max_per_feature_cohort':4096,'ks_p_value':False,'max_slots':100,'max_rows':1000000,'max_groups':2000,'error_scope':'adjacent_equal_target_time_windows_actual_revision_as_of_available_and_registered_by_cutoff','action':'review_only'},
            'source_capture':{'modes':['directory','http','sqlite'],'scope':'administrator_local_cli','configuration':'browser_local_config_download_and_receipt_hash','max_rows':1000000,'max_bytes':1073741824,'max_files':1000,'max_pages':2000,'cursor':'strict_increasing_integer_append_only','publication':'explicit_review_required','receipt_binding':'exact_physical_digest_and_row_count_or_verified_published_scdc_single_step'},
            'forecast_comparison':{'format':'paired-forecast-comparison-v1','scope':'same_reviewed_sources_and_exact_members_common_actuals','metrics':['mae','rmse','wape','bias'],'minimum_matched_default':30,'coverage_default':0.8,'action':'read_only_comparison_with_explicit_evidence_bound_named_model_review','actual_versions':'as_of_cutoff_preserve_first_available_clock','switch':'reject_new_actual_evidence_after_comparison_cutoff','production_eligible':False},
            'classification_operating_point':{'scope':'selected_candidate_out_of_fold_development_scores','min_positive':20,'min_negative':20,'calibration':'optional_logit_sigmoid_l2','threshold_grid':[0,1,0.01],'selection':'minimize_declared_fp_fn_cost','final':'separate_frozen_diagnostic_raw_predictions_unchanged','inference':'explicit_verified_policy_sha256_opt_in; raw scores preserved; calibrated score and label'},
            'actual_revisions':{'scope':'explicit_correction_of_existing_partition_forecast_actual','max_revisions_per_sample':100,'history':'checksum_bound_before_after_and_request','selection':'available_and_registered_by_evaluation_cutoff','prediction_changes':False},
            'revision_csv':{'scope':'administrator_local_immutable_snapshot','max_rows':1000000,'max_patch_rows':10000,'max_file_bytes':1073741824,'max_patch_bytes':33554432,'mutable_fields':'explicit_allowlist','clocks':'explicit_initial_and_strictly_later_revision_known_at','publication':'explicit_review_required','delete':False},
            'incremental_csv':{'scope':'local_append_snapshot_preparation','max_output_rows':1000000,'max_file_bytes':1073741824,'identical_replay':'skip','conflict':'reject','publication':'explicit_review_required'},
            'forecast_workbench':{'areas':['build','large','forecast','overview'],'task_directory_kinds':['standardization','partition_compile','feature_study','sequence','tabular','partition_training','partition_forecast'],'model_use':'owner_project_revisioned_selection_only','business_actual_keys':['entity_id','target_at','business_key_optional','decision_at_optional'],'business_actual_max_rows':5000,'trend_axes':['decision','target'],'trend_buckets':['day','week','month'],'trend_aggregations':['mean','sum'],'quantity_sum_scope':'explicit additive target; unique entity/target; paired totals; target axis only','trend_timezone':'UTC','trend_max_buckets':2000,'trend_native':'verified_aggregate_arrow_requires_native_dependencies','production_eligible':False},
            'partition_agent_planning':{'tools':['inspect_asset','inspect_membership'],'max_llm_calls':3,'max_candidate_evaluations':110,'write_tools':[],'external_payload':'counts_and_policy_ids_only','submission':'explicit_user_confirmation'},
            'raw_frozen_prediction':{'format':'raw-frozen-prediction-v1','max_rows':5000,'compiler':'current_python_taskview','classification_export':'explicit_policy_sha256_bound_csv','source_scope':'reviewed_compatible_nonstandard_or_regular_semantic','scopes':['pit_frozen_inference','reviewed_static_frozen_inference']},
            'external_evaluation':{'format':'external-evaluation-plan-v1','mode':'enterprise_only','min_rows':15,'max_rows':5000,'metrics':['mae','average_precision'],'roles':['owner','custodian','approver'],'production_eligible':False},
            'auto_study':{'format':'budgeted-feature-study-plan-v1','scopes':['fixed_model_family_train_fold_recommendation','bounded_cross_family_train_fold_recommendation'],'development_fit_budget':[6,27],'final_fits_separate':1,'idempotent_receipt':'automatic-study-receipt-v1'},
            'partitioned_features':{'formats':['partitioned-task-view-v1','partitioned-task-view-v2','partitioned-task-view-v3'],'max_source_rows':1000000,'partition_rows':[100,20000],'operations':['direct','history','fixed_elapsed_horizon','calendar_horizon','dimension','event','external','graph'],'relation_audit_total_rows':4000000,'max_history_window_candidates':4096,'max_partition_history_scans':2000000,'max_partition_history_links':250000,'max_relation_key_candidates':4096,'max_partition_relation_pairs':1000000,'lifecycle':['active','archived'],'generation':'durable_worker_or_sync','worker_recovery':'signed_completed_chunk_reuse_with_index_rebuild','bounded_taskview_rows':[80,20000],'large_numeric_temporal_regression_rows':[20001,1000000]},
            'sequence_job_kinds': ['forecast','comparison','study'],
            'sequence_evaluation_scopes': ['development_backtest','future_inference','frozen_inference','final_rolling_refit','frozen_internal_validation','pilot_frozen_inference'],
            'business_identity': {'mode':'reviewed_canonical_code_opt_in','default':'legacy_recipe_identity','aggregate_rows':'excluded','series_scope':'source_and_statistical_scope'},
            'sequence_panel_totals': {'group_by':['model','origin_at','decision_at','horizon','target_at'],'members':'complete_selected_entity_cohort','scope':'arithmetic sums for additive targets only; no hierarchy reconciliation'},
            'sequence_metrics': ['mae','rmse','bias','wape','entity_macro_mae'],
            'training_fold_rank_methods': [{'id':k,**v} for k,v in RANK_METHODS.items()],
            'causal_window_statistics': [{'id':k,**v} for k,v in WINDOW_STATISTICS.items()],
            'featurelab_operators': [{**asdict(o), 'implemented': oid in SUPPORTED,
                                      'parameters': PARAMETER_CONTROLS.get(oid, [])} for oid, o in OPERATORS.items()],
            'safe_formula_functions': {key: list(value) for key, value in ALLOWED_FUNCTIONS.items()},
            'optional_advanced': {'tsfresh_presets': list(get_args(TSFreshRecipe.model_fields['preset'].annotation)),
                                  'featuretools_primitives': list(get_args(get_args(FeaturetoolsRecipe.model_fields['primitives'].annotation)[0]))},
            'scope': 'Registration is not a production acceptance claim. FeatureLab operators are not automatically executable in signed TaskView.'}


if __name__ == '__main__':
    dest = ROOT / 'docs/FEATURE_METHODS.json'
    dest.write_text(json.dumps(catalog(), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(dest)
