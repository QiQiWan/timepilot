"""TimePilot source release contract (stdlib only).

Every distributed source file is signed by RELEASE_MANIFEST.json.  The native
Perspective WASM build is managed by a separate, independently hashed bundle.
Generated assets and user data are deliberately outside the source contract.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tomllib
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
MANIFEST_NAME = 'docs/RELEASE_MANIFEST.json'
FORMAT = 2
# Release dotfiles copied to visible recovery paths must be byte-for-byte
# identical. The source manifest signs both, but independent signatures alone
# do not guarantee a restored installation can be recovered.
RECOVERY_PAIRS = {
    '.dockerignore': 'dockerignore.txt',
    '.env.example': 'env_example.txt',
    '.github/workflows/ci.yml': 'github_workflows_ci.yml',
    '.github/workflows/offline-release.yml': 'github_workflows_offline_release.yml',
    '.gitignore': 'gitignore.txt',
    '.python-version': 'python_version.txt',
}

def recovery_pair_issues(root: Path) -> list[str]:
    problems = []
    for primary, backup in RECOVERY_PAIRS.items():
        canonical = root / primary
        visible = root / 'bootstrap/visible_hidden_config_backup' / backup
        if not canonical.is_file() or not visible.is_file():
            problems.append(f'HIDDEN RECOVERY MISSING: {primary}')
        elif canonical.read_bytes() != visible.read_bytes():
            problems.append(f'HIDDEN RECOVERY OUT OF SYNC: {primary}')
    return problems
SKIP_DIRS = {
    '.git', '.pytest_cache', '.venv', '__pycache__', 'node_modules',
    'runtime', 'offline-wheelhouse', 'dist', 'build', '.mypy_cache', '.ruff_cache', '.tox',
    '.timepilot-backup', '.native-bi-previous', '.vscode', '.idea',
    'reports', 'screenshots', 'native_bi_evidence', 'ui_evidence',
    '.coverage', 'logs',
}
SKIP_FILES = {
    '.env', '.DS_Store', 'RELEASE_MANIFEST.json',
    'SHA256SUMS.txt', 'VERIFICATION_RESULT.json', '.coverage',
}
SKIP_SUFFIXES = {'.pyc', '.png', '.jpg', '.jpeg', '.webp', '.gif', '.log', '.zip', '.tmp'}
REQUIRED = (
    'src/timepilot/model_runtime/__init__.py',
    'src/timepilot/model_runtime/runner.py',
    'src/timepilot/model_runtime/providers.py',
    'src/timepilot_model_sdk/__init__.py',
    'src/timepilot/static/model-hub-ui.js',
    'src/timepilot/static/model-hub-ui.css',
    'tests/test_model_hub_runtime_v04243.py',
    'tests/test_model_hub_v04244.py',
    'src/timepilot/data_foundation/model_bindings.py',
    'tests/test_model_bindings_v04245.py',
    'tests/test_model_runtime_cpu_budget_v04245.py',
    'contracts/data_foundation/model_data_binding.schema.json',
    'contracts/data_foundation/model_binding_job.schema.json',
    'docs/MODEL_HUB_CPU_FIRST.md',
    'tests/test_release_v04246.py',
    'tests/test_model_hub_v04246.py',
    'scripts/benchmark_model_cpu.py',
    'src/timepilot/model_runtime/benchmark.py',
    'src/timepilot/data_foundation/model_jobs.py',
    'src/timepilot/model_runtime/supervisor.py',
    'tests/test_release_v04244.py',
    'examples/model_package_torch/manifest.yaml',
    'examples/model_package_torch/src/model.py',
    'examples/model_package_torch/contracts/input.schema.json',
    'examples/model_package_torch/contracts/output.schema.json',
    'examples/model_package_torch/artifacts/mlp_state.pt',
    'examples/model_package_torch/benchmark-request.json',
    'docs/MODEL_HUB.md',
    'src/timepilot/runtime_health.py',
    'tests/test_release_v04240.py',
    'tests/test_release_v04239.py',
    'frontend/native-bi/tests/system-health-v04239.test.mjs',
    'frontend/native-bi/src/workspace-lifecycle.mjs',
    'frontend/native-bi/tests/workspace-lifecycle-v04237.test.mjs',
    'scripts/qa_case_receipt.py',
    'scripts/qa_isolation.py',
    'tests/test_release_v04237.py',
    'scripts/accept_service_lifecycle.py',
    'tests/test_release_v04236.py',
    'scripts/accept_interaction_release.py',
    'scripts/accept_trend_native.py',
    'tests/test_interaction_release_v04235.py',
    'frontend/native-bi/tests/data_foundation_interaction_v04235.test.mjs',
    'src/timepilot/data_foundation/actual_revisions.py',
    'contracts/data_foundation/forecast_actual_revision.schema.json',
    'src/timepilot/data_foundation/forecast_comparison.py',
    'src/timepilot/data_foundation/source_capture.py',
    'src/timepilot/data_foundation/classification_operating_point.py',
    'src/timepilot/data_foundation/maintenance_review.py',
    'contracts/data_foundation/forecast_maintenance_review.schema.json',
    'contracts/data_foundation/forecast_comparison_request.schema.json',
    'src/timepilot/data_foundation/domain_evaluation.py',
    'src/timepilot/data_foundation/business_templates.py',
    'contracts/data_foundation/business_template_request.schema.json',
    'tests/test_release_v04231.py',
    'tests/test_release_v04232.py',
    'tests/test_release_v04234.py',
    'frontend/native-bi/tests/data_foundation_reliability_v04234.test.mjs',
    'scripts/prepare_revision_csv.py',
    'tests/test_release_v04233.py',
    'frontend/native-bi/tests/data_foundation_maintenance_v04233.test.mjs',
    'scripts/prepare_source_snapshot.py',
    'scripts/accept_source_capture.py',
    'src/timepilot/data_foundation/forecast_cycles.py',
    'src/timepilot/data_foundation/forecast_monitoring.py',
    'contracts/data_foundation/forecast_cycle_request.schema.json',
    'contracts/data_foundation/forecast_cycle_bundle.schema.json',
    'contracts/data_foundation/forecast_cycle_state.schema.json',
    'contracts/data_foundation/forecast_monitor_request.schema.json',
    'contracts/data_foundation/forecast_cycle_monitor_request.schema.json',
    'scripts/prepare_incremental_csv.py',
    'scripts/accept_incremental_updates.py',
    'tests/test_release_v04230.py',
    'docs/CONTINUOUS_FORECASTS.md',
    'src/timepilot/data_foundation/forecast_workbench.py',
    'contracts/data_foundation/forecast_model_use.schema.json',
    'contracts/data_foundation/forecast_business_actuals.schema.json',
    'tests/test_release_v04228.py',
    'scripts/accept_forecast_workbench.py',
    'scripts/accept_forecast_workbench_browser.py',
    'frontend/native-bi/tests/data_foundation_forecast_workbench.test.mjs',
    'src/timepilot/data_foundation/partition_forecasts.py',
    'src/timepilot/data_foundation/partition_agent.py',
    'contracts/data_foundation/partition_forecast_request.schema.json',
    'contracts/data_foundation/partition_forecast_actuals.schema.json',
    'contracts/data_foundation/partition_agent_plan.schema.json',
    'tests/test_release_v04227.py',
    'scripts/accept_partition_forecasts.py',
    'src/timepilot/data_foundation/partition_statistics.py',
    'src/timepilot/data_foundation/partition_validation.py',
    'scripts/accept_partition_validation.py',
    'scripts/accept_partition_validation_browser.py',
    'tests/test_release_v04226.py',
    'src/timepilot/data_foundation/partition_model_results.py',
    'src/timepilot/data_foundation/prepared_partition_inference.py',
    'scripts/predict_partition_model.py',
    'tests/test_release_v04225.py',
    'src/timepilot/data_foundation/partition_training.py',
    'src/timepilot/data_foundation/relation_audit.py',
    'contracts/data_foundation/partition_train_request.schema.json',
    'contracts/data_foundation/partition_train_final.schema.json',
    'scripts/accept_partition_training.py',
    'tests/test_release_v04223.py',
    'src/timepilot/data_foundation/audit_index.py',
    'src/timepilot/data_foundation/partitioned_views.py',
    'src/timepilot/data_foundation/partition_jobs.py',
    'contracts/data_foundation/partition_model_input.schema.json',
    'tests/test_release_v04222.py',
    'scripts/accept_partition_relations.py',
    'src/timepilot/data_foundation/partition_source_index.py',
    'contracts/data_foundation/partition_lifecycle_input.schema.json',
    'tests/test_release_v04221.py',
    'scripts/accept_partitioned_views.py',
    'scripts/accept_partition_browser.py',
    'scripts/accept_partition_model_browser.py',
    'contracts/data_foundation/partitioned_view_input.schema.json',
    'tests/test_release_v04220.py',
    'src/timepilot/data_foundation/auto_study.py',
    'contracts/data_foundation/auto_study_request.schema.json',
    'contracts/data_foundation/auto_study_submission.schema.json',
    'src/timepilot/data_foundation/raw_frozen.py',
    'src/timepilot/data_foundation/external_evaluation.py',
    'contracts/data_foundation/raw_source_review.schema.json',
    'contracts/data_foundation/raw_frozen_input.schema.json',
    'contracts/data_foundation/external_plan_input.schema.json',
    'contracts/data_foundation/external_deposit.schema.json',
    'contracts/data_foundation/external_open.schema.json',
    'contracts/data_foundation/external_approval.schema.json',
    'tests/test_external_frozen_evaluation.py',
    'scripts/accept_industrial_scale.py',
    'scripts/accept_business_cases.py',
    'tests/test_standard_inference_scale.py',
    'contracts/data_foundation/standardization_plan.schema.json',
    'contracts/data_foundation/standardization_publish.schema.json',
    'src/timepilot/data_foundation/deployments.py',
    'src/timepilot/data_foundation/frozen_study.py',
    'src/timepilot/model_adapters/frozen_tabular.py',
    'contracts/data_foundation/validate_frozen.schema.json',
    'contracts/data_foundation/approve_frozen.schema.json',
    'contracts/data_foundation/change_deployment.schema.json',
    'contracts/data_foundation/deployment_batch.schema.json',
    'contracts/data_foundation/monitor_input.schema.json',
    'contracts/data_foundation/frozen_study_input.schema.json',
    'scripts/accept_model_deployment.py',
    'tests/test_frozen_deployment.py',
    'README.md',
    'docs/DOCUMENT_INDEX.md',
    'docs/CURRENT_USER_GUIDE.md',
    'docs/ARCHITECTURE.md',
    'docs/DATA_CONTRACT.md',
    'docs/FEATURE_ENGINEERING.md',
    'docs/FEATURE_METHODS.json',
    'docs/BUSINESS_PREDICTION_CASES.md',
    'tests/test_release_v04229.py',
    'src/timepilot/statistical_analysis.py',
    'src/timepilot/data_foundation/sequence_forecast.py',
    'src/timepilot/data_foundation/sequence_jobs.py',
    'src/timepilot/data_foundation/method_contracts.py',
    'src/timepilot/data_foundation/task_index.py',
    'src/timepilot/data_foundation/result_workbench.py',
    'scripts/accept_prediction_native.py',
    'src/timepilot/static/result-workbench-ui.js',
    'tests/test_result_workbench.py',
    'contracts/data_foundation/result_selection.schema.json',
    'src/timepilot/model_adapters/preprocessing.py',
    'tests/test_feature_pipeline.py',
    'src/timepilot/data_foundation/sequence_execution.py',
    'tests/test_sequence_jobs.py',
    'contracts/data_foundation/sequence_job_request.schema.json',
    'contracts/data_foundation/sequence_job_submission.schema.json',
    'contracts/data_foundation/sequence_final_confirmation.schema.json',
    'src/timepilot/model_adapters/__init__.py',
    'src/timepilot/model_adapters/tabular.py',
    'src/timepilot/model_adapters/foundation.py',
    'scripts/accept_foundation_model.py',
    'tests/test_model_adapters.py',
    'src/timepilot/data_foundation/model_assets.py',
    'tests/test_model_assets.py',
    'contracts/data_foundation/freeze_ridge.schema.json',
    'contracts/data_foundation/predict_frozen.schema.json',
    'src/timepilot/data_foundation/sequence_planning.py',
    'src/timepilot/spectral_features.py',
    'contracts/data_foundation/sequence_plan_request.schema.json',
    'contracts/data_foundation/sequence_comparison_request.schema.json',
    'tests/test_sequence_planning.py',
    'src/timepilot/static/sequence-forecast-ui.js',
    'contracts/data_foundation/sequence_request.schema.json',
    'tests/test_sequence_forecast.py',
    'src/timepilot/temporal_statistics.py',
    'src/timepilot/data_foundation/temporal_analysis.py',
    'src/timepilot/static/temporal-analysis-ui.js',
    'contracts/data_foundation/temporal_analysis_request.schema.json',
    'tests/test_temporal_analysis.py',
    'tests/test_training_fold_statistics.py',
    'src/timepilot/statistical_features.py',
    'src/timepilot/data_foundation/statistics.py',
    'src/timepilot/static/statistical-analysis-ui.js',
    'contracts/data_foundation/statistical_request.schema.json',
    'tests/test_statistical_analysis.py',
    'tests/test_statistical_features.py',
    'docs/API.md',
    'docs/BI_USER_GUIDE_CN.md',
    'docs/DEPLOYMENT.md',
    'docs/EXTERNAL_MODEL_INTEGRATION.md',
    'docs/ACCEPTANCE.md',
    'docs/FILE_TREE.md',
    'docs/THIRD_PARTY_COMPONENTS.md',
    'src/timepilot/data_foundation/forecast_calendar.py',
    'src/timepilot/data_foundation/feature_transforms.py',
    'contracts/data_foundation/calendar_plan_input.schema.json',
    'scripts/export_feature_catalog.py',
    'tests/test_forecast_calendar_and_feature_reliability.py',
    # v0.42.4 distribution diagnostics and verified feature comparisons
    'src/timepilot/distribution_profile.py',
    'src/timepilot/data_foundation/distributions.py',
    'src/timepilot/data_foundation/feature_experiments.py',
    'src/timepilot/data_foundation/feature_studies.py',
    'contracts/data_foundation/feature_study_request.schema.json',
    'contracts/data_foundation/feature_study_submission.schema.json',
    'contracts/data_foundation/feature_study_final.schema.json',
    'tests/test_feature_studies.py',
    'src/timepilot/static/distribution-profile-ui.js',
    'contracts/data_foundation/distribution_request.schema.json',
    'contracts/data_foundation/feature_comparison_input.schema.json',
    'tests/test_distribution_profile_v0424.py',
    'tests/test_feature_experiments_v0424.py',


    # v0.42.3 contract-driven feature proposals and fixed-horizon regression
    'src/timepilot/data_foundation/feature_proposals.py',
    'contracts/data_foundation/feature_proposal_input.schema.json',
    'tests/test_feature_proposals_v0423.py',
    'tests/test_fixed_horizon_v0423.py',
    'tests/test_browser_feature_candidates_v0423.py',

    # v0.42.2 versioned entity mappings, remediation, and exact standard exports
    'src/timepilot/data_foundation/entity_mappings.py',
    'src/timepilot/data_foundation/quality_review.py',
    'contracts/data_foundation/entity_mapping_input.schema.json',
    'contracts/data_foundation/quality_review_input.schema.json',
    'tests/test_entity_mappings_v0422.py',
    'tests/test_quality_review_v0422.py',
    'frontend/native-bi/tests/data_foundation_mapping_quality_v0422.test.mjs',
    'examples/entity_mapping_v0422.synthetic.json',


    # v0.42.1 durable standardization and supervised data evidence
    'src/timepilot/data_foundation/standardization_jobs.py',
    'src/timepilot/data_foundation/standard_lineage.py',
    'tests/test_standardization_jobs_v0421.py',
    'tests/test_standard_lineage_v0421.py',
    'tests/test_standardized_feature_windows_v0421.py',
    'tests/test_standardized_model_v0421.py',

    # v0.42.0 signed data standardization
    'src/timepilot/data_foundation/standardization.py',
    'tests/test_standardization_v0420.py',

    # v0.41.15: business standard sync and open validity
    'tests/test_enterprise_standard_v04115.py',
    'scripts/release_gate_v04115.py',

    'src/timepilot/enterprise_contract/schemas/sc_relationship_registry.v1_2.schema.json',
    # v0.41.14: enterprise field clocks enforced during signed TaskView compilation,
    # project-scoped change impact, cross-system material mapping review
    'src/timepilot/enterprise_contract/impact.py',
    'src/timepilot/enterprise_contract/crosswalk.py',
    'src/timepilot/enterprise_contract/compatibility.py',
    'tests/test_enterprise_pit_taskview_v04114.py',
    'tests/test_enterprise_crosswalk_v04114.py',
    'frontend/native-bi/tests/enterprise_compiled_pit_v04114.test.mjs',
    'frontend/native-bi/tests/enterprise_crosswalk_v04114.test.mjs',
    'scripts/release_gate_v04114.py',

    # v0.41.13 enterprise field-level point-in-time audit
    'src/timepilot/enterprise_contract/visibility.py',
    'tests/test_enterprise_visibility_v04113.py',
    'frontend/native-bi/tests/enterprise_field_visibility_v04113.test.mjs',
    'scripts/release_gate_v04113.py',

    # v0.41.12 independent enterprise standard, signed, project-scoped manual review
    'scripts/release_gate_v04112.py',
    'src/timepilot/enterprise_contract/catalog.py',
    'src/timepilot/enterprise_contract/profile.py',
    'src/timepilot/enterprise_contract/templates/material_master.contract.json',
    'src/timepilot/enterprise_contract/schemas/sc_dataset_contract.v1_2.schema.json',
    'tests/test_enterprise_contract_v04112.py',
    'frontend/native-bi/tests/enterprise_protocol_v04112.test.mjs',

    'scripts/release_gate_v04111.py',
    'src/timepilot/enterprise_contract/adapter.py',
    'src/timepilot/enterprise_contract/validate.py',
    'tests/test_enterprise_contract_v04111.py',
    'frontend/native-bi/tests/enterprise_contract_preview_v04111.test.mjs',

    # Current cross-source PIT safety, deterministic scale and independent native parity gate.
    'scripts/generate_scale_data.py',
    'scripts/physical_data_gate.py',
    'scripts/accept_scale_taskview.py',
    'tests/test_taskview_direct_pit.py',
    'tests/test_scale_factory.py',
    'tests/test_scale_taskview.py',
    'tests/test_physical_data_gate.py',
    'frontend/native-bi/tests/data_foundation_clocks_and_limits.test.mjs',
    # v0.41.9 deterministic industrial data + real training/HTTP release evidence
    'scripts/generate_industrial_cases_v0419.py',
    'scripts/accept_industrial_workflow_v0419.py',
    'scripts/release_gate_v0419.py',
    'scripts/browser_real_backend_v0419.py',
    'tests/test_industrial_acceptance_v0419.py',

    # v0.41.5 signed paired evaluation with per-sample provenance
    'src/timepilot/data_foundation/evaluation.py',
    'contracts/data_foundation/paired_evaluation.schema.json',
    'tests/test_data_foundation_v0415.py',
    'frontend/native-bi/tests/data_foundation_evaluation_v0415.test.mjs',
    'scripts/release_gate_v0415.py',

    # v0.41.4 simplified user workflow and signed model suggestions
    'tests/test_data_foundation_v0414.py',
    'frontend/native-bi/tests/data_foundation_3stage_v0414.test.mjs',
    'scripts/release_gate_v0414.py',
    'scripts/browser_smoke_v0414.py',

    # v0.41.3 time-aware graph / event / external features and release audit
    'src/timepilot/data_foundation/advanced_features.py',
    'tests/test_data_foundation_v0413.py',
    'tests/test_data_foundation_relation_quality_v0413.py',
    'tests/test_data_foundation_generator_v0413.py',
    'frontend/native-bi/tests/data_foundation_graph_external_v0413.test.mjs',
    'scripts/generate_data_foundation_cases_v0413.py',
    'scripts/release_gate_v0413.py',

    # v0.41.2 PIT windows, reviewed encoding, project drafts and optional SQL kernel
    'src/timepilot/data_foundation/duckdb_pit.py',
    'tests/test_data_foundation_v0412.py',
    'frontend/native-bi/tests/data_foundation_drafts_v0412.test.mjs',
    'scripts/generate_data_foundation_cases_v0412.py',
    'scripts/release_gate_v0412.py',
    'contracts/data_foundation/workflow_draft.schema.json',

    # v0.41.1 signed TaskView to existing supervised model and reviewed UI
    'src/timepilot/data_foundation/model_bridge.py',
    'src/timepilot/static/data-foundation-ui.js',
    'src/timepilot/static/data-foundation-ui.css',
    'scripts/release_gate_v0411.py',
    'tests/test_data_foundation_v0411.py',
    'frontend/native-bi/tests/data_foundation_quick_model_v0411.test.mjs',

    # v0.41.0 reviewed typed assets, frozen dataset bundles, point-in-time task views
    'src/timepilot/data_foundation/__init__.py',
    'src/timepilot/data_foundation/contracts.py',
    'src/timepilot/data_foundation/inference.py',
    'src/timepilot/data_foundation/temporal.py',
    'src/timepilot/data_foundation/service.py',
    'src/timepilot/data_foundation/task_views.py',
    'src/timepilot/data_foundation/api.py',
    'contracts/data_foundation/asset_semantic.schema.json',
    'contracts/data_foundation/dataset_bundle.schema.json',
    'contracts/data_foundation/task_view.schema.json',
    'scripts/generate_data_foundation_cases_v0410.py',
    'scripts/release_gate_v0410.py',
    'tests/test_data_foundation_v0410.py',

    # v0.40.6 Windows one-command Node/npm/Perspective source bootstrap
    'scripts/node_toolchain.py',
    'scripts/npm_runtime.py',
    'tests/test_one_command_start_v0406.py',
    'scripts/release_gate_v0406.py',

    # v0.40.5 deterministic industrial synthetic QA and real browser contract
    'src/timepilot/synthetic_industrial.py',
    'scripts/accept_synthetic_industrial_v0405.py',
    'scripts/accept_prediction_browser_contract_v0405.py',
    'tests/test_synthetic_industrial_v0405.py',
    'scripts/release_gate_v0405.py',

    # v0.40.4 million-row query budgets, native prediction-row identity and
    # target-only physical performance acceptance
    'frontend/native-bi/src/prediction-selection.mjs',
    'frontend/native-bi/tests/model_prediction_scale_v0404.test.mjs',
    'tests/test_model_prediction_scale_v0404.py',
    'scripts/accept_prediction_scale_v0404.py',
    'scripts/release_gate_v0404.py',

    # v0.40.3 signed tabular lineage, forecast history edges and scoped BI query
    'src/timepilot/model_tabular_lineage.py',
    'src/timepilot/model_prediction_query.py',
    'tests/test_model_prediction_query_lineage_v0403.py',
    'frontend/native-bi/tests/model_prediction_query_v0403.test.mjs',
    'scripts/release_gate_v0403.py',

    # v0.40.2 selected-source row lineage, Worker logs and OOD preflight
    'src/timepilot/model_source_lineage.py',
    'src/timepilot/temporal_worker_log.py',
    'tests/test_model_source_lineage_v0402.py',
    'frontend/native-bi/tests/model_source_lineage_v0402.test.mjs',
    'scripts/release_gate_v0402.py',

    # v0.40.1 full temporal task watchdog, durable experiment budgets, device OOD
    'src/timepilot/temporal_experiment_control.py',
    'src/timepilot/temporal_worker_child.py',
    'tests/test_temporal_experiment_v0401.py',
    'frontend/native-bi/tests/temporal_experiment_v0401.test.mjs',
    'scripts/release_gate_v0401.py',

    # v0.40.0 frozen experiment budget, fenced lease and staged publication
    'src/timepilot/model_experiment_control.py',
    'src/timepilot/model_prediction_commit.py',
    'tests/test_model_experiment_control_v0400.py',
    'frontend/native-bi/tests/model_experiment_control_v0400.test.mjs',
    'scripts/release_gate_v0400.py',

    # v0.39.6 isolated plugin training, signed temporal folds and native BI row lineage
    'src/timepilot/model_fit_isolation.py',
    'src/timepilot/model_legacy_isolation.py',
    'src/timepilot/model_temporal_evidence.py',
    'src/timepilot/model_prediction_assets.py',
    'tests/test_model_worker_predictions_v0396.py',
    'frontend/native-bi/tests/model_task_worker_predictions_v0396.test.mjs',
    'scripts/release_gate_v0396.py',

    # v0.39.4/5 timestamp evidence and unified result diagnostics
    'src/timepilot/model_task_time_audit.py',
    'src/timepilot/model_task_diagnostics.py',
    'tests/test_model_task_time_and_results_v0395.py',
    'frontend/native-bi/tests/model_task_results_workbench_v0395.test.mjs',
    'scripts/release_gate_v0395.py',

    'src/timepilot/model_task_unified_runs.py',
    'tests/test_model_task_unified_runs_v0393.py',
    'frontend/native-bi/tests/model_task_unified_runs_v0393.test.mjs',
    'scripts/release_gate_v0393.py',

    'src/timepilot/model_task_temporal_bridge.py',
    'tests/test_model_task_temporal_bridge_v0392.py',
    'tests/test_model_task_pit_v0392.py',
    'frontend/native-bi/tests/model_task_temporal_bridge_v0392.test.mjs',
    'scripts/release_gate_v0392.py',

    'src/timepilot/model_task_execution.py',
    'tests/test_model_task_execution_v0391.py',
    'scripts/release_gate_v0391.py',

    'src/timepilot/model_task_spec.py',
    'src/timepilot/model_task_store.py',
    'src/timepilot/model_task_api.py',
    'tests/test_model_task_contract_v0390.py',
    'tests/test_model_task_api_integration_v0390.py',
    'frontend/native-bi/tests/model_task_contract_v0390.test.mjs',
    'scripts/release_gate_v0390.py',

    'scripts/target_mac_acceptance_v03810.py',
    'scripts/release_gate_v03810.py',
    'tests/test_v03810_mac_release_acceptance.py',

    # v0.38.9 goal-driven Y/X task configuration
    'src/timepilot/model_task_designer.py',
    'tests/test_model_task_designer_v0389.py',
    'frontend/native-bi/tests/model_task_designer_v0389.test.mjs',
    'scripts/release_gate_v0389.py',

    # v0.38.8 hash-verified source-to-ZIP parity and fail-closed offline gating
    'bootstrap/visible_hidden_config_backup/github_workflows_offline_release.yml',
    'scripts/repair_macos_workflows_v0388.py',
    'tests/test_v0388_macos_workflows_fix.py',
    'scripts/verify_offline_archive_v0388.py',
    'scripts/accept_offline_zip_runtime_v0388.py',
    'scripts/release_gate_v0388.py',
    'tests/test_v0388_archive_gate.py',

    # v0.38.7 independent registered asset integrity & strict filesystem audit
    'scripts/release_gate_v0387.py',
    'scripts/v0387_physical_integrity_acceptance.py',
    'tests/test_v0387_integrity_audit.py',

    # v0.38.6 provenance-scoped Parquet crash recovery and forensic evidence
    'src/timepilot/native_bi_recovery.py',
    'scripts/native_snapshot_audit.py',
    'scripts/native_snapshot_quarantine.py',
    'scripts/native_bi_physical_crash_acceptance.py',
    'scripts/release_gate_v0386.py',
    'tests/test_v0386_native_recovery.py',

    # v0.38.5 durable synchronous publication and write-ahead stage receipts
    'src/timepilot/publication_journal.py',
    'scripts/release_gate_v0385.py',
    'tests/test_v0385_durable_publication.py',
    'frontend/native-bi/tests/featurelab385_publication_journal.test.mjs',

    # v0.38.4 cross-process source identity and immutable catalog conflict gates
    'src/timepilot/publication_identity.py',
    'scripts/release_gate_v0384.py',
    'tests/test_v0384_publication_identity.py',

    # v0.38.3 audited reconciliation, idempotent review and publish evidence
    'src/timepilot/publication_reconciliation.py',
    'scripts/release_gate_v0383.py',
    'tests/test_v0383_publication_reconciliation.py',
    'frontend/native-bi/tests/featurelab383_reconciliation_ui.test.mjs',

    # v0.38.2 role-scoped runtime, artifact commit fencing and measured footprint
    'src/timepilot/worker_runtime.py',
    'src/timepilot/worker_entrypoint.py',
    'scripts/featurelab382_worker_acceptance.py',
    'scripts/release_gate_v0382.py',
    'tests/test_v0382_light_runtime_and_fencing.py',

    # v0.38.1 independent job workers and operational diagnostics
    'src/timepilot/worker_supervisor.py',
    'src/timepilot/startup_guard.py',
    'scripts/worker_pool.py',
    'scripts/featurelab381_performance.py',
    'scripts/featurelab381_worker_acceptance.py',
    'scripts/release_gate_v0381.py',
    'tests/test_v0381_worker_supervisor.py',
    'frontend/native-bi/tests/featurelab381_worker_diagnostics.test.mjs',

    # v0.38.0 task-first lazy workbench, pinned statistical selection and regressions
    'scripts/release_gate_v0380.py',
    'scripts/featurelab380_chromium_dom_qa.py',
    'tests/test_featurelab380_field_scope.py',
    'frontend/native-bi/tests/featurelab380_task_scope.test.mjs',

    # v0.37.9 recovery and complete offline runtime
    'scripts/offline_wheels.py',
    'scripts/release_gate_v0379.py',
    'scripts/BUILD_OFFLINE_RELEASE.sh',
    '.github/workflows/offline-release.yml',
    'Dockerfile.offline',
    'tests/test_v0379_runtime_recovery.py',
    'tests/test_v0379_offline_release.py',

    # v0.37.8 contract and physical release gates
    'src/timepilot/dashboard_metrics_contract.py',
    'contracts/featurelab/dashboard_metrics.schema.json',
    'tests/test_featurelab378_contract_and_cache.py',
    'tests/test_featurelab378_physical.py',
    'tests/test_featurelab378_logging_readiness.py',
    'frontend/native-bi/tests/featurelab378_metric_contract.test.mjs',
    'scripts/release_gate_v0378.py',

    # v0.37.5-7 dashboard SQL, truthful statistics, independent verification
    'src/timepilot/feature_dashboard_sql.py',
    'tests/test_featurelab377_dashboard_regression.py',
    'tests/test_featurelab377_real_duckdb.py',
    'frontend/native-bi/tests/featurelab377_chart_race.test.mjs',
    'scripts/featurelab377_dashboard_acceptance.py',
    'scripts/featurelab377_dashboard_performance.py',

    'tests/test_featurelab374_dashboard_diagnostics.py',
    'frontend/native-bi/tests/featurelab374_dashboard_ui.test.mjs',

    'scripts/npm_lock_health.py',
    'tests/test_mac_startup_npm_lock_hotfix.py',

    # v0.37.3: unified evidence-only explanations, model comparisons and immutable reporting
    'src/timepilot/feature_evidence_v0373.py',
    'scripts/featurelab373_evidence_acceptance.py',
    'tests/test_featurelab373_evidence.py',
    'frontend/native-bi/tests/featurelab373_evidence_ui.test.mjs',

    # v0.37.2: parameterized DuckDB overview, charts, real SQL parity and UI recovery
    'src/timepilot/feature_dashboard_v0372.py',
    'src/timepilot/static/data-dashboard-v0372.js',
    'src/timepilot/static/data-dashboard-v0372.css',
    'benchmarks/featurelab_v0372/FIXED_DASHBOARD.csv',
    'benchmarks/featurelab_v0372/MANIFEST.json',
    'scripts/featurelab372_dashboard_acceptance.py',
    'tests/test_featurelab372_dashboard_contract.py',
    'tests/test_featurelab372_real_duckdb.py',
    'frontend/native-bi/tests/featurelab372_dashboard_ui.test.mjs',

    # v0.37.1: singleton ESM, audited WebSocket, tested feature BI and 30 real Chrome transitions
    'src/timepilot/static/perspective-loader.js',
    'frontend/native-bi/src/connection-diagnostics.mjs',
    'frontend/native-bi/tests/connection-diagnostics-v0371.test.mjs',
    'scripts/featurelab371_chrome_cycles.py',
    'tests/test_v0371_bi_repair.py',

    # v0.37.0: real industrial raw-data contract, device/time separation, benchmarking
    'src/timepilot/industrial_dataset_v0370.py',
    'src/timepilot/industrial_eval_v0370.py',
    'src/timepilot/industrial_physical_v0370.py',
    'scripts/featurelab370_fetch_public.py',
    'scripts/featurelab370_real_data.py',
    'scripts/featurelab370_verify_oracle.py',
    'src/timepilot/industrial_oracle_v0370.py',
    'tests/test_featurelab370_oracle.py',
    'tests/test_featurelab370_performance_budget.py',
    'benchmarks/featurelab_v0370/NAB_INDEPENDENT_ORACLE.json',
    'scripts/featurelab370_performance.py',
    'tests/test_featurelab370_industrial.py',
    'benchmarks/featurelab_v0370/PUBLIC_NAB_PIN.json',
    'examples/featurelab370_factory_schema.example.json',

    # v0.36.5: mandatory installed-Chrome UI journey, browser-visible fixes, reproducible QA
    'scripts/featurelab365_chrome_journey.py',
    'tests/test_featurelab365_browser_gate.py',
    'frontend/native-bi/tests/featurelab365_refresh_and_error.test.mjs',

    # v0.36.3-v0.36.4: reproducible real QA, project UX, math help and admin logs
    'scripts/featurelab364_physical_acceptance.py',
    'src/timepilot/system_logs.py',
    'src/timepilot/system_logs_api.py',
    'src/timepilot/static/system-logs-ui.js',
    'src/timepilot/static/system-logs-ui.css',
    'src/timepilot/static/feature-operator-help.js',
    'src/timepilot/static/vendor/mathjax-tex-svg.js',
    'src/timepilot/static/vendor/MATHJAX_LICENSE.txt',
    'tests/test_system_logs_v0364.py',
    'frontend/native-bi/tests/featurelab364_workspace_and_help.test.mjs',

    # v0.36.2 frozen, independent synthetic QA and reproducible API/ML gates
    'src/timepilot/featurelab362_reference.py',
    'src/timepilot/featurelab362_model_matrix.py',
    'scripts/featurelab362_model_audit.py',
    'scripts/featurelab362_acceptance.py',
    'tests/test_featurelab362_baselines.py',
    'tests/test_featurelab362_flow.py',
    'tests/test_featurelab362_leakage_policy.py',
    'tests/test_featurelab362_duckdb.py',
    'benchmarks/featurelab_v0362/BASELINE.json',
    'benchmarks/featurelab_v0362/MODEL_BASELINE.json',

    # v0.36.1 deterministic data-driven QA (not a production certification)
    'src/timepilot/featurelab361_fixtures.py',
    'src/timepilot/featurelab361_public.py',
    'scripts/featurelab361_data.py',
    'scripts/featurelab361_acceptance.py',
    'scripts/featurelab361_public_data.py',
    'tests/test_featurelab361_fixtures.py',
    'tests/test_featurelab361_public.py',

    # v0.36.0 real-source release gates and OS crash/migration QA
    'src/timepilot/featurelab360_gate.py',
    'scripts/featurelab360_acceptance.py',
    'scripts/featurelab360_performance.py',
    'tests/test_featurelab360_gate.py',
    'tests/test_featurelab360_migration.py',
    'tests/test_featurelab360_real_lease.py',
    'tests/test_featurelab360_static_assets.py',

    'examples/featurelab360_field_map.example.json',
    # v0.35.6 integrated hand-built features, native BI, immutable report delivery
    'src/timepilot/static/analysis-delivery-ui.js',
    'src/timepilot/static/analysis-delivery-ui.css',
    'src/timepilot/static/feature-integrated-bi-ui.js',
    'tests/test_featurelab356_delivery_contract.py',
    'frontend/native-bi/tests/featurelab356_unified_tools.test.mjs',
    'scripts/featurelab356_acceptance.py',

    # v0.35.5 evidence-only automatic judgement and model comparison
    'src/timepilot/feature_insights.py',
    'src/timepilot/static/analysis-insights-ui.js',
    'src/timepilot/static/analysis-insights.css',
    'tests/test_featurelab355_evidence.py',
    'tests/test_featurelab355_api.py',
    'frontend/native-bi/tests/featurelab355_insight_ui.test.mjs',
    'scripts/featurelab355_acceptance.py',

    # v0.35.3-v0.35.4 evidence-based visual explanation and one-page journey
    'src/timepilot/feature_chart_insights.py',
    'src/timepilot/feature_analysis_journey.py',
    'src/timepilot/static/analysis-workspace.js',
    'src/timepilot/static/analysis-workspace.css',
    'tests/test_featurelab353_chart_insights.py',
    'tests/test_featurelab354_journey.py',
    'frontend/native-bi/tests/featurelab354_unified_workspace.test.mjs',
    'scripts/featurelab354_acceptance.py',

    # v0.35.2: human-attested maintenance resets, regime epochs and heldout-transfer evidence
    'src/timepilot/feature_industrial.py',
    'src/timepilot/feature_industrial_transfer.py',
    'tests/test_featurelab352_industrial_mechanisms.py',
    'tests/test_featurelab352_transfer.py',
    'tests/test_featurelab352_real_duckdb.py',
    'frontend/native-bi/tests/featurelab352_industrial_ui.test.mjs',
    'scripts/featurelab352_acceptance.py',

    # v0.34.4—v0.35.1 trusted charts, search evidence, ablation, advanced handoff and QA
    'src/timepilot/feature_chart_semantics.py',
    'src/timepilot/feature_search_orchestrator.py',
    'src/timepilot/feature_ablation.py',
    'tests/test_featurelab344_351_integration.py',
    'tests/test_featurelab344_real_duckdb.py',
    'frontend/native-bi/tests/featurelab351_integrated_ui.test.mjs',
    'scripts/featurelab351_acceptance.py',

    # v0.34.1-v0.34.3: adaptive, multi-family and PIT-safe review
    'src/timepilot/feature_strategy.py',
    'src/timepilot/feature_candidate_bridge.py',
    'tests/test_featurelab341_343_integration.py',
    'frontend/native-bi/tests/featurelab343_unified_workbench.test.mjs',

    # v0.34.0: source-pinned automatic EDA and model evidence UI
    'src/timepilot/feature_data_analysis.py',
    'src/timepilot/static/data-analysis-ui.js',
    'src/timepilot/static/data-analysis-ui.css',
    'tests/test_featurelab340_data_analysis.py',
    'frontend/native-bi/tests/featurelab340_data_analysis_ui.test.mjs',
    'frontend/native-bi/tests/featurelab340_model_evidence.test.mjs',

    'scripts/featurelab340_acceptance.py',
    # v0.33.5: immutable report and actual DuckDB chart gate
    'src/timepilot/feature_report_artifacts.py',
    'tests/test_featurelab335_immutable_reports.py',
    'tests/test_featurelab335_real_duckdb_charts.py',
    # v0.33.4: process crash and two-worker fencing
    'tests/test_featurelab334_worker_crash.py',
    # v0.33.3 server-side continuation, bounded AI modes and delivery resilience
    'src/timepilot/feature_auto_coordinator.py',
    'tests/test_featurelab333_resilience.py',
    'frontend/native-bi/tests/featurelab333_resilience_ui.test.mjs',

    # v0.33.2 fixed evaluation benchmarks, split isolation and audit
    'tests/test_featurelab332_fixed_benchmarks.py',
    'tests/test_featurelab332_real_duckdb.py',
    'tests/fixtures/featurelab_v0332/MANIFEST.json',
    'tests/fixtures/featurelab_v0332/static_regression.csv',
    'tests/fixtures/featurelab_v0332/static_binary.csv',
    'tests/fixtures/featurelab_v0332/multi_device_time.csv',
    'frontend/native-bi/tests/featurelab332_supervision.test.mjs',

    # v0.33.0–v0.33.1 focused workbench, four real feature chart families and QA
    'src/timepilot/feature_workbench.py',
    'src/timepilot/static/feature-workbench-ui.js',
    'tests/test_feature_workbench_contract_v033.py',
    'tests/test_feature_workbench_v033.py',
    'frontend/native-bi/tests/featurelab331_workbench.test.mjs',
    'frontend/native-bi/tests/featurelab331_interaction.test.mjs',

    # v0.32.4: legacy time/partition audit, strict real same-source receipt and UX
    'src/timepilot/feature_legacy_audit.py',
    'scripts/featurelab324_acceptance.py',
    'tests/test_featurelab324_legacy_gate_and_evidence.py',
    'tests/test_featurelab324_next_action.py',
    'frontend/native-bi/tests/featurelab324_manual_and_audit.test.mjs',

    # v0.32.3 P0/P1 safe temporal topology and supervised evidence UX
    'src/timepilot/feature_topology.py',
    'tests/test_featurelab323_topology_and_p1.py',
    'frontend/native-bi/tests/featurelab323_safe_auto_ui.test.mjs',

    # v0.32.2 supervised handoff, immutable artifact report and updated user docs
    'src/timepilot/feature_auto_delivery.py',
    'tests/test_featurelab322_same_artifact.py',
    'frontend/native-bi/tests/featurelab322_delivery_ui.test.mjs',




    # v0.32.1 evidence-bounded LLM orchestration and candidate reranking
    'src/timepilot/feature_auto_agent.py',
    'tests/test_featurelab321_agent_orchestration.py',
    'frontend/native-bi/tests/featurelab321_agent_ui.test.mjs',

    # v0.32.0 source-pinned guided automatic FeatureLab
    'src/timepilot/feature_auto_analysis.py',
    'src/timepilot/feature_time_inference.py',
    'src/timepilot/static/feature-auto-ui.js',
    'tests/test_featurelab32_auto_workflow.py',
    'frontend/native-bi/tests/featurelab32_auto_ui.test.mjs',

    # v0.31.0 macOS/OneDrive deployment repair entry points
    'scripts/setup_native_bi.py',
    'tests/test_mac_source_repair_v0310.py',

    # v0.31.0 production gates: dynamic workflow, advanced PIT, real human QA
    'src/timepilot/feature_advanced_join.py',
    'src/timepilot/feature_workflow.py',
    'src/timepilot/static/feature-advanced-ui.js',
    'scripts/featurelab31_agent_business_acceptance.py',
    'scripts/featurelab31_browser_acceptance.py',
    'scripts/featurelab31_real_advanced_e2e.py',
    'scripts/featurelab31_release_gate.py',
    'tests/test_featurelab31_join_release.py',
    'tests/test_featurelab31_business_metrics.py',
    'frontend/native-bi/tests/featurelab31_workflow.test.mjs',

    # v0.30.0 optional industrial feature algorithms and same-source supervised gate
    'src/timepilot/feature_advanced.py','src/timepilot/feature_advanced_service.py',
    'src/timepilot/feature_advanced_isolation.py',
    'src/timepilot/static/feature-advanced-ui.js',
    'tests/test_featurelab30_advanced.py','tests/test_featurelab30_acceptance_contract.py',
    'tests/test_featurelab30_optional_engines.py',
    'scripts/featurelab30_e2e.py',
    'requirements-featurelab-advanced.txt',

    # v0.29.0: fold-only feature quality, model contribution, drift, search and review
    'src/timepilot/feature_search.py', 'src/timepilot/feature_stability.py',
    'tests/test_featurelab29_selection_and_search.py',
    'tests/test_featurelab29_review_and_schema.py',
    'scripts/featurelab29_benchmark.py',

    'src/timepilot/projects.py',
    'scripts/inspect_catalog.py', 'scripts/accept_catalog_v0261.py',
    'tests/test_catalog_bootstrap_v0261.py', 
    # v0.25.7-v0.26.0 independent-audit repairs and Viewer receipts
    'src/timepilot/feature_artifact_policy.py',
    'src/timepilot/feature_label_contract.py',
    'tests/test_featurelab4_security_v0257.py',
    'tests/test_featurelab4_industrial_v0259.py',
    'tests/test_featurelab4_agent_receipts_v0260.py',
    'tests/test_featurelab4_real_duckdb_v0258.py',
    'scripts/accept_featurelab4_stages.py',
    'scripts/accept_featurelab4_ui_v0260.py',

    # v0.25.3-v0.25.6 audited feature safety, preview, comparison and Agent
    'src/timepilot/feature_safety.py', 'src/timepilot/feature_viewer_state.py',
    'src/timepilot/static/feature-perspective-bridge.js',
    'scripts/accept_featurelab3_stages.py', 'scripts/accept_featurelab3_ui_v0255.py',
    'tests/test_featurelab3_safety_v0253.py',
    'tests/test_featurelab3_preview_v0254.py',
    'tests/test_featurelab3_versions_v0255.py',
    'tests/test_featurelab3_agent_v0256.py',
    'tests/test_featurelab3_real_duckdb_v0254.py',

    # v0.24.7-v0.25.2 FeatureLab 2.0 contracts, profiling, execution, evaluation, registry and Agent
    'src/timepilot/feature_contracts.py','src/timepilot/feature_semantics.py',
    'src/timepilot/feature_operator_registry.py','src/timepilot/feature_dag.py',
    'src/timepilot/feature_compiler.py','src/timepilot/feature_execution.py',
    'src/timepilot/feature_profiler.py','src/timepilot/feature_temporal_profile.py',
    'src/timepilot/feature_evaluation.py','src/timepilot/feature_split_protocol.py',
    'src/timepilot/feature_selection.py','src/timepilot/feature_registry.py',
    'src/timepilot/feature_monitor.py','src/timepilot/feature_tool_manifest.py',
    'src/timepilot/feature_agent.py','src/timepilot/feature_lab_v2_api.py',
    'src/timepilot/static/feature-shell.js','src/timepilot/static/feature-lab2.css',
    'src/timepilot/static/feature-profile-ui.js','src/timepilot/static/feature-builder-ui.js',
    'src/timepilot/static/feature-evaluation-ui.js','src/timepilot/static/feature-catalog-ui.js',
    'scripts/accept_featurelab2_stages.py','scripts/accept_featurelab2_ui_v0248.py',
    'scripts/export_featurelab_schemas.py',
    'tests/test_featurelab2_contract_registry_v0247.py',
    'tests/test_featurelab2_temporal_and_evaluation_v0250.py',
    'tests/test_featurelab2_monitor_and_pit_v0251.py',
    'tests/test_featurelab2_agent_workflows_v0252.py',
    'tests/test_featurelab2_real_duckdb_v0249.py',



    'contracts/featurelab/data_contract.schema.json',
    'contracts/featurelab/feature_spec_v2.schema.json',
    'examples/featurelab/equipment_wide.csv',
    # v0.24.6 interactive BI source/UI and verification
    'src/timepilot/static/bi-dialogs.js','src/timepilot/static/bi-dialogs.css',
    'src/timepilot/static/bi-help.js','src/timepilot/static/bi-help.css',
    'frontend/native-bi/src/series-preservation.mjs',
    'frontend/native-bi/tests/series-preservation-v0246.test.mjs',
    'tests/test_bi_ux_preferences_v0246.py','tests/test_bi_ux_static_v0246.py','scripts/accept_bi_ux_v0246.py',

    # v0.24.1-v0.24.5: recoverable summaries, source contracts, causal
    # FeatureLab, single-viewer tool patches and bounded reasoning.
    'src/timepilot/import_data_contract.py',
    'src/timepilot/asset_references.py',
    'src/timepilot/feature_lab.py','src/timepilot/feature_lab_api.py',
    'src/timepilot/bi_nl_math.py','src/timepilot/bi_context_builder.py',
    'src/timepilot/bi_execution_observer.py',
    'src/timepilot/static/feature-lab-ui.js','src/timepilot/static/feature-lab-ui.css',
    'frontend/native-bi/tests/agent-manual-merge-v0243.test.mjs',
    'tests/test_import_contract_and_jobs_v0242.py',
    'tests/test_feature_lab_v0244.py','tests/test_bi_math_and_context_v0245.py',
    'scripts/accept_bi_stages_v0245.py',

    # v0.23.6-v0.24.0: asset lifecycle, single-viewer bridge, bounded planner and QA
    'src/timepilot/asset_lifecycle.py',
    'src/timepilot/bi_perspective_workspace.py',
    'src/timepilot/bi_tool_manifest.py',
    'src/timepilot/perspective_capabilities.py',
    'src/timepilot/bi_reasoning_planner.py',
    'src/timepilot/static/asset-catalog-ui.js',
    'frontend/native-bi/src/workspace-bridge.mjs',
    'frontend/native-bi/src/viewer-events.mjs',
    'frontend/native-bi/tests/workspace-bridge-v0237.test.mjs',
    'scripts/accept_bi_stages_v0240.py',
    'tests/test_asset_lifecycle_v0236.py',
    'tests/test_bi_simple_intents_v0236.py',
    'tests/test_perspective_workspace_v0237_v0239.py',
    'tests/test_bi_tool_manifest_v0239.py',
    'tests/test_bi_reasoning_v0240.py',
    'tests/test_bi_reasoning_effort_v0240.py',
    'benchmarks/perspective_capability_matrix.json',

    # v0.23.3-v0.23.5 source delivery: core APIs, static UI, real-engine acceptance gates
    'src/timepilot/project_migrations.py', 'src/timepilot/bi_ui_preferences.py',
    'src/timepilot/import_summary.py', 'src/timepilot/bi_intent_resolver.py',
    'src/timepilot/bi_feasibility.py', 'src/timepilot/bi_analysis_plan.py',
    'src/timepilot/bi_statistics.py',
    'src/timepilot/static/bi-workspace-layout.js', 'src/timepilot/static/bi-workspace-layout.css',
    'src/timepilot/static/bi-assistant-fab.js', 'src/timepilot/static/bi-assistant-fab.css',
    'src/timepilot/static/bi-plan-card.js', 'src/timepilot/static/bi-plan-card.css',
    'src/timepilot/static/correlation-heatmap.js',
    'tests/test_import_summary_v0234.py', 'tests/test_import_summary_llm_fallback_v0234.py',
    'tests/test_bi_analysis_plans_v0235.py', 'tests/test_bi_correlation_duckdb_v0235.py',
    'tests/test_bi_feasibility_security_v0235.py', 'tests/test_bi_fuzzy_v0235.py',
    'scripts/accept_bi_workspace_ui_v0233.py', 'scripts/accept_import_summary_v0234.py',
    'scripts/accept_bi_fuzzy_live_v0235.py', 'scripts/evaluate_bi_fuzzy_v0235.py',
    'benchmarks/bi_nl/v2_fuzzy_cases.jsonl', 'benchmarks/bi_nl/annotation_schema.json',

    # v0.23.2: immutable approved derivations, fixed BI evaluation, industrial real integration gates
    'src/timepilot/derived_assets.py','src/timepilot/derived_assets_api.py',
    'src/timepilot/bi_nl_evaluation.py',
    'tests/test_derived_and_nl_v0232.py',
    'scripts/accept_derived_real_v0232.py',
    'scripts/accept_industrial_bi_v0232.py',
    'scripts/evaluate_bi_nl_v0232.py',
    'benchmarks/bi_nl/v1_fixed_cases.jsonl',


    # v0.23.0 and v0.23.1: scoped agent tools, immutable BI workspaces and live acceptance
    'src/timepilot/bi_tool_registry.py', 'src/timepilot/bi_query_engine.py',
    'src/timepilot/bi_agent_service.py', 'src/timepilot/bi_agent_api.py',
    'src/timepilot/static/bi-conversation.js', 'src/timepilot/static/bi-conversation.css',
    'tests/test_conversational_bi_v0231.py',
    'frontend/native-bi/tests/analytical-dashboard-v0231.test.mjs',
    'scripts/accept_conversational_bi_v0231.py',
    'scripts/accept_bi_conversation_browser_v0231.py',

    'src/timepilot/enterprise_security.py', 'src/timepilot/physical_store.py',
    'src/timepilot/industrial_bi.py',
    'src/timepilot/static/login.html', 'src/timepilot/static/identity.html',
    'src/timepilot/static/security-client.js', 'src/timepilot/static/identity.js',
    'scripts/manage_identity.py', 'scripts/dedup_native_bi.py',
    'scripts/accept_enterprise_browser.py', 'scripts/accept_production_recovery.py',
    'scripts/benchmark_native_bi.py', 'scripts/system_chrome.py',
    'tests/test_enterprise_security_v021.py', 'tests/test_physical_store_v021.py',
    'tests/test_industrial_bi_v021.py', 'tests/test_industrial_duckdb_v021.py',

    # v0.22.1 universal source scanner, region directory and one-click batch
    'src/timepilot/table_region_scanner.py',
    'src/timepilot/project_region_catalog.py',
    'src/timepilot/import_tool_registry.py',
    'src/timepilot/import_semantics.py',
    'src/timepilot/project_publish_batches.py',
    'tests/test_universal_import_v0221.py',
    'scripts/accept_universal_import_v0221.py',


    '.dockerignore', '.env.example', '.gitignore', '.github/workflows/ci.yml',
    '.python-version', 'pyproject.toml', 'requirements.txt',
    'src/timepilot/__init__.py', 'src/timepilot/sdk.py',
    'src/timepilot/api.py', 'src/timepilot/cli.py',
    'src/timepilot/native_bi.py', 'src/timepilot/native_bi_api.py',
    'src/timepilot/native_bi_bundle.py', 'src/timepilot/static/app.js',
    'src/timepilot/static/native-bi.js',
    'src/timepilot/modeling_workflow.py', 'src/timepilot/modeling_api.py',
    'src/timepilot/modeling_adapters.py', 'src/timepilot/industrial_plugins.py',
    'src/timepilot/static/modeling-ui.js', 'src/timepilot/static/modeling-ui.css',
    'frontend/native-bi/package.json', 'frontend/native-bi/src/main.js',
    'src/timepilot/enterprise_security.py', 'src/timepilot/physical_store.py',
    'src/timepilot/industrial_bi.py', 'src/timepilot/static/security-client.js',
    'src/timepilot/static/identity.js', 'src/timepilot/static/login.html',
    'src/timepilot/static/identity.html',
    'src/timepilot/data_schema.py', 'src/timepilot/generic_assets.py',
    'src/timepilot/data_platform.py', 'src/timepilot/project_publication.py',
    'src/timepilot/generic_publish_checkpoint.py', 'src/timepilot/build_lock.py',
    'src/timepilot/runtime_backup.py',
    'scripts/preflight_schema.py', 'scripts/backup_runtime.py',

    'tests/test_data_governance_v020.py', 'tests/test_project_publication_jobs_v020.py',
     'tests/test_generic_data_workflow_v016.py',

     'tests/test_industrial_modeling_v018.py',
    'tests/test_modeling_workflow_v017.py', 'tests/test_modeling_browser_v017.py',
    'src/timepilot/smart_import.py', 'src/timepilot/smart_import_api.py',
    'src/timepilot/static/smart-import-ui.js', 'src/timepilot/static/smart-import-ui.css',
    'src/timepilot/smart_workbench.py', 'src/timepilot/smart_workbench_api.py',
    'src/timepilot/static/smart-workbench-ui.js', 'src/timepilot/static/smart-workbench-ui.css',
    'scripts/accept_workbench_browser.py', 'tests/test_smart_workbench_v070.py',
    'src/timepilot/data_understanding.py', 'src/timepilot/data_understanding_api.py',
    'scripts/accept_data_agent_browser.py', 'tests/test_data_understanding_v080.py',


    'src/timepilot/data_assets.py', 'src/timepilot/data_assets_api.py',
    'src/timepilot/static/data-assets-ui.js', 'tests/test_p0_data_assets_v090.py',
    'scripts/accept_native_bi_live.py', 'scripts/build_native_bi.py',
    'scripts/release_integrity.py', 'scripts/package_timepilot.py',
    'scripts/verify_installation.py', 'scripts/repair_installation.py',
    'scripts/restore_hidden.py',
    'TIMEPILOT.sh', 'TIMEPILOT.bat', 'scripts/launcher.py',
    'src/timepilot/agent_tools.py', 'src/timepilot/agent_executor.py',
    'src/timepilot/agent_api.py', 'src/timepilot/static/agent-ui.js',
    'tests/test_unified_agent_v100.py', 
    'skills/data-understanding/SKILL.md', 'skills/data-quality/SKILL.md',
    'skills/bi-analysis/SKILL.md', 'skills/feature-engineering/SKILL.md',
    'skills/forecast-preparation/SKILL.md',
    'skills/semantic-evaluation/SKILL.md',
    'skills/autonomous-modeling/SKILL.md',
    'skills/mechanism-learning/SKILL.md',
    'src/timepilot/semantic_benchmark.py',
    'tests/test_research_stage4_v0120.py',
    'src/timepilot/auto_experiment.py',
    'src/timepilot/mechanisms/identification.py',
    'src/timepilot/research_api.py',
    'src/timepilot/static/research-ui.js',
    'src/timepilot/table_region_scanner.py', 'src/timepilot/project_region_catalog.py',
    'src/timepilot/import_tool_registry.py', 'src/timepilot/import_semantics.py',
    'src/timepilot/project_publish_batches.py',
    'src/timepilot/projects.py', 'src/timepilot/projects_api.py',
    'src/timepilot/workbook_intelligence.py',
    'src/timepilot/project_import_jobs.py',
    'src/timepilot/import_checkpoints.py',
    'src/timepilot/static/project-bi-ui.js', 'src/timepilot/static/project-bi-ui.css',
    'tests/test_project_bi_recovery_v015.py', 
    'src/timepilot/static/project-ui.js', 'src/timepilot/static/project-ui.css',
    'scripts/ensure_native_bi.py', 'tests/test_projects_v013.py',
    'tests/test_project_layout_v013.py', 
    'tests/test_project_async_import_v014.py',
    'tests/test_project_profile_v014.py',
    'tests/test_model_semantic_proposals_v014.py',

    'tests/test_research_stage4_v0110.py',

    'scripts/accept_research_browser.py',

)


# Only files actually loaded by a local service belong to startup validation.
# CI settings, Docker config, docs and frontend build inputs are release artifacts,
# so their absence must not make a working service unstartable.
RUNTIME_REQUIRED = (
    'src/timepilot/data_foundation/actual_revisions.py',
    'contracts/data_foundation/forecast_actual_revision.schema.json',
    'src/timepilot/data_foundation/forecast_comparison.py',
    'src/timepilot/data_foundation/source_capture.py',
    'src/timepilot/data_foundation/classification_operating_point.py',
    'src/timepilot/data_foundation/maintenance_review.py',
    'contracts/data_foundation/forecast_maintenance_review.schema.json',
    'contracts/data_foundation/forecast_comparison_request.schema.json',
    'src/timepilot/data_foundation/domain_evaluation.py',
    'src/timepilot/data_foundation/business_templates.py',
    'src/timepilot/data_foundation/forecast_cycles.py',
    'src/timepilot/data_foundation/forecast_monitoring.py',
    'src/timepilot/data_foundation/forecast_workbench.py',
    'contracts/data_foundation/forecast_model_use.schema.json',
    'contracts/data_foundation/forecast_business_actuals.schema.json',
    'tests/test_release_v04228.py',
    'scripts/accept_forecast_workbench.py',
    'scripts/accept_forecast_workbench_browser.py',
    'frontend/native-bi/tests/data_foundation_forecast_workbench.test.mjs',
    'src/timepilot/data_foundation/partition_forecasts.py',
    'src/timepilot/data_foundation/partition_agent.py',
    'contracts/data_foundation/partition_forecast_request.schema.json',
    'contracts/data_foundation/partition_forecast_actuals.schema.json',
    'contracts/data_foundation/partition_agent_plan.schema.json',
    'src/timepilot/data_foundation/partition_statistics.py',
    'src/timepilot/data_foundation/partition_validation.py',
    'src/timepilot/data_foundation/partition_training.py',
    'src/timepilot/data_foundation/relation_audit.py',
    'contracts/data_foundation/partition_train_request.schema.json',
    'contracts/data_foundation/partition_train_final.schema.json',
    'scripts/accept_partition_training.py',
    'tests/test_release_v04223.py',
    'src/timepilot/data_foundation/auto_study.py',
    'contracts/data_foundation/auto_study_request.schema.json',
    'contracts/data_foundation/auto_study_submission.schema.json',
    'src/timepilot/data_foundation/raw_frozen.py',
    'src/timepilot/data_foundation/external_evaluation.py',
    'contracts/data_foundation/raw_source_review.schema.json',
    'contracts/data_foundation/raw_frozen_input.schema.json',
    'contracts/data_foundation/external_plan_input.schema.json',
    'contracts/data_foundation/external_deposit.schema.json',
    'contracts/data_foundation/external_open.schema.json',
    'contracts/data_foundation/external_approval.schema.json',
    'src/timepilot/data_foundation/deployments.py',
    'src/timepilot/data_foundation/frozen_study.py',
    'src/timepilot/model_adapters/frozen_tabular.py',
    'contracts/data_foundation/validate_frozen.schema.json',
    'contracts/data_foundation/approve_frozen.schema.json',
    'contracts/data_foundation/change_deployment.schema.json',
    'contracts/data_foundation/deployment_batch.schema.json',
    'contracts/data_foundation/monitor_input.schema.json',
    'contracts/data_foundation/frozen_study_input.schema.json',
    'src/timepilot/data_foundation/method_contracts.py',
    'src/timepilot/data_foundation/task_index.py',
    'src/timepilot/model_adapters/preprocessing.py',
    'src/timepilot/distribution_profile.py',
    'src/timepilot/data_foundation/distributions.py',
    'src/timepilot/data_foundation/feature_experiments.py',
    'src/timepilot/data_foundation/feature_studies.py',
    'contracts/data_foundation/feature_study_request.schema.json',
    'contracts/data_foundation/feature_study_submission.schema.json',
    'contracts/data_foundation/feature_study_final.schema.json',
    'tests/test_feature_studies.py',
    'src/timepilot/static/distribution-profile-ui.js',

    # v0.42.3 contract-driven feature proposals and fixed-horizon regression
    'src/timepilot/data_foundation/feature_proposals.py',
    'contracts/data_foundation/feature_proposal_input.schema.json',
    'tests/test_feature_proposals_v0423.py',
    'tests/test_fixed_horizon_v0423.py',
    'tests/test_browser_feature_candidates_v0423.py',

    'src/timepilot/enterprise_contract/visibility.py',
    # v0.41.12 independent enterprise standard, signed, project-scoped manual review
    'scripts/release_gate_v04112.py',
    'src/timepilot/enterprise_contract/catalog.py',
    'src/timepilot/enterprise_contract/profile.py',
    'src/timepilot/enterprise_contract/templates/material_master.contract.json',
    'src/timepilot/enterprise_contract/schemas/sc_dataset_contract.v1_2.schema.json',
    'tests/test_enterprise_contract_v04112.py',
    'frontend/native-bi/tests/enterprise_protocol_v04112.test.mjs',

    # v0.41.5 signed paired evaluation with per-sample provenance
    'src/timepilot/data_foundation/evaluation.py',
    'contracts/data_foundation/paired_evaluation.schema.json',
    'tests/test_data_foundation_v0415.py',
    'frontend/native-bi/tests/data_foundation_evaluation_v0415.test.mjs',
    'scripts/release_gate_v0415.py',

    # v0.40.5 deterministic industrial synthetic QA and real browser contract
    'src/timepilot/synthetic_industrial.py',
    'scripts/accept_synthetic_industrial_v0405.py',
    'scripts/accept_prediction_browser_contract_v0405.py',
    'tests/test_synthetic_industrial_v0405.py',
    'scripts/release_gate_v0405.py',

    # v0.40.4 million-row query budgets, native prediction-row identity and
    # target-only physical performance acceptance
    'frontend/native-bi/src/prediction-selection.mjs',
    'frontend/native-bi/tests/model_prediction_scale_v0404.test.mjs',
    'tests/test_model_prediction_scale_v0404.py',
    'scripts/accept_prediction_scale_v0404.py',
    'scripts/release_gate_v0404.py',

    # v0.40.3 signed tabular lineage, forecast history edges and scoped BI query
    'src/timepilot/model_tabular_lineage.py',
    'src/timepilot/model_prediction_query.py',
    'tests/test_model_prediction_query_lineage_v0403.py',
    'frontend/native-bi/tests/model_prediction_query_v0403.test.mjs',
    'scripts/release_gate_v0403.py',

    'src/timepilot/model_task_temporal_bridge.py',
    'src/timepilot/model_task_spec.py',
    'src/timepilot/model_task_store.py',
    'src/timepilot/model_task_execution.py',
    'src/timepilot/model_task_api.py',
    'src/timepilot/model_task_execution.py',
    'scripts/release_gate_v0391.py',
    'tests/test_model_task_execution_v0391.py',

    'src/timepilot/model_task_execution.py',
    'tests/test_model_task_execution_v0391.py',
    'scripts/release_gate_v0391.py',

    'src/timepilot/model_task_spec.py',
    'src/timepilot/model_task_store.py',
    'src/timepilot/model_task_api.py',
    'tests/test_model_task_contract_v0390.py',
    'tests/test_model_task_api_integration_v0390.py',
    'frontend/native-bi/tests/model_task_contract_v0390.test.mjs',
    'scripts/release_gate_v0390.py',

    'scripts/target_mac_acceptance_v03810.py',
    'scripts/release_gate_v03810.py',
    'tests/test_v03810_mac_release_acceptance.py',

    # v0.38.8 hash-verified source-to-ZIP parity and fail-closed offline gating
    'bootstrap/visible_hidden_config_backup/github_workflows_offline_release.yml',
    'scripts/repair_macos_workflows_v0388.py',
    'tests/test_v0388_macos_workflows_fix.py',
    'scripts/verify_offline_archive_v0388.py',
    'scripts/accept_offline_zip_runtime_v0388.py',
    'scripts/release_gate_v0388.py',
    'tests/test_v0388_archive_gate.py',

    # v0.38.7 independent registered asset integrity & strict filesystem audit
    'scripts/release_gate_v0387.py',
    'scripts/v0387_physical_integrity_acceptance.py',
    'tests/test_v0387_integrity_audit.py',

    # v0.38.1 worker processes and selected execution entrypoints
    'src/timepilot/worker_supervisor.py',
    'src/timepilot/startup_guard.py',
    'scripts/worker_pool.py',
    'scripts/release_gate_v0381.py',
    # v0.38.0 task-first lazy workbench, pinned statistical selection and regressions
    'scripts/release_gate_v0380.py',
    'scripts/featurelab380_chromium_dom_qa.py',
    'tests/test_featurelab380_field_scope.py',
    'frontend/native-bi/tests/featurelab380_task_scope.test.mjs',

    # v0.37.8 contract and physical release gates
    'src/timepilot/dashboard_metrics_contract.py',
    'contracts/featurelab/dashboard_metrics.schema.json',
    'tests/test_featurelab378_contract_and_cache.py',
    'tests/test_featurelab378_physical.py',
    'tests/test_featurelab378_logging_readiness.py',
    'frontend/native-bi/tests/featurelab378_metric_contract.test.mjs',
    'scripts/release_gate_v0378.py',

    # v0.37.5-7 dashboard SQL, truthful statistics, independent verification
    'src/timepilot/feature_dashboard_sql.py',
    'tests/test_featurelab377_dashboard_regression.py',
    'tests/test_featurelab377_real_duckdb.py',
    'frontend/native-bi/tests/featurelab377_chart_race.test.mjs',
    'scripts/featurelab377_dashboard_acceptance.py',
    'scripts/featurelab377_dashboard_performance.py',

    'tests/test_featurelab374_dashboard_diagnostics.py',
    'frontend/native-bi/tests/featurelab374_dashboard_ui.test.mjs',

    'src/timepilot/feature_evidence_v0373.py',
    # v0.37.2: parameterized DuckDB overview, charts, real SQL parity and UI recovery
    'src/timepilot/feature_dashboard_v0372.py',
    'src/timepilot/static/data-dashboard-v0372.js',
    'src/timepilot/static/data-dashboard-v0372.css',
    'benchmarks/featurelab_v0372/FIXED_DASHBOARD.csv',
    'benchmarks/featurelab_v0372/MANIFEST.json',
    'scripts/featurelab372_dashboard_acceptance.py',
    'tests/test_featurelab372_dashboard_contract.py',
    'tests/test_featurelab372_real_duckdb.py',
    'frontend/native-bi/tests/featurelab372_dashboard_ui.test.mjs',

    # v0.37.1: singleton ESM, audited WebSocket, tested feature BI and 30 real Chrome transitions
    'src/timepilot/static/perspective-loader.js',
    'frontend/native-bi/src/connection-diagnostics.mjs',
    'frontend/native-bi/tests/connection-diagnostics-v0371.test.mjs',
    'scripts/featurelab371_chrome_cycles.py',
    'tests/test_v0371_bi_repair.py',

    # v0.36.1 deterministic data-driven QA (not a production certification)
    'src/timepilot/featurelab361_fixtures.py',
    'src/timepilot/featurelab361_public.py',
    'scripts/featurelab361_data.py',
    'scripts/featurelab361_acceptance.py',
    'scripts/featurelab361_public_data.py',
    'tests/test_featurelab361_fixtures.py',
    'tests/test_featurelab361_public.py',

    # v0.35.6 integrated hand-built features, native BI, immutable report delivery
    'src/timepilot/static/analysis-delivery-ui.js',
    'src/timepilot/static/analysis-delivery-ui.css',
    'src/timepilot/static/feature-integrated-bi-ui.js',
    'tests/test_featurelab356_delivery_contract.py',
    'frontend/native-bi/tests/featurelab356_unified_tools.test.mjs',
    'scripts/featurelab356_acceptance.py',

    # v0.35.5 evidence-only automatic judgement and model comparison
    'src/timepilot/feature_insights.py',
    'src/timepilot/static/analysis-insights-ui.js',
    'src/timepilot/static/analysis-insights.css',
    'tests/test_featurelab355_evidence.py',
    'tests/test_featurelab355_api.py',
    'frontend/native-bi/tests/featurelab355_insight_ui.test.mjs',
    'scripts/featurelab355_acceptance.py',

    # v0.35.2: human-attested maintenance resets, regime epochs and heldout-transfer evidence
    'src/timepilot/feature_industrial.py',
    'src/timepilot/feature_industrial_transfer.py',
    # v0.34.4—v0.35.1 trusted charts, search evidence, ablation, advanced handoff and QA
    'src/timepilot/feature_chart_semantics.py',
    'src/timepilot/feature_search_orchestrator.py',
    'src/timepilot/feature_ablation.py',
    'tests/test_featurelab344_351_integration.py',
    'tests/test_featurelab344_real_duckdb.py',
    'frontend/native-bi/tests/featurelab351_integrated_ui.test.mjs',
    'scripts/featurelab351_acceptance.py',

    # v0.33.3 server-side continuation, bounded AI modes and delivery resilience
    'src/timepilot/feature_auto_coordinator.py',
    'tests/test_featurelab333_resilience.py',
    'frontend/native-bi/tests/featurelab333_resilience_ui.test.mjs',

    # v0.32.2 supervised handoff, immutable artifact report and updated user docs
    'src/timepilot/feature_auto_delivery.py',
    'tests/test_featurelab322_same_artifact.py',
    'frontend/native-bi/tests/featurelab322_delivery_ui.test.mjs',




    # v0.31.0 macOS/OneDrive deployment repair entry points
    'scripts/setup_native_bi.py',
    'tests/test_mac_source_repair_v0310.py',

    'src/timepilot/projects.py',
    'scripts/inspect_catalog.py', 'scripts/accept_catalog_v0261.py',
    'tests/test_catalog_bootstrap_v0261.py', 
    'src/timepilot/asset_lifecycle.py',
    'src/timepilot/bi_perspective_workspace.py',
    'src/timepilot/bi_tool_manifest.py',
    'src/timepilot/perspective_capabilities.py',
    'src/timepilot/bi_reasoning_planner.py',
    'src/timepilot/static/asset-catalog-ui.js',
    'src/timepilot/project_migrations.py', 'src/timepilot/bi_ui_preferences.py',
    'src/timepilot/import_summary.py', 'src/timepilot/bi_intent_resolver.py',
    'src/timepilot/bi_feasibility.py', 'src/timepilot/bi_analysis_plan.py',
    'src/timepilot/bi_statistics.py',
    'src/timepilot/static/bi-workspace-layout.js', 'src/timepilot/static/bi-workspace-layout.css',
    'src/timepilot/static/bi-assistant-fab.js', 'src/timepilot/static/bi-assistant-fab.css',
    'src/timepilot/static/bi-plan-card.js', 'src/timepilot/static/bi-plan-card.css',
    'src/timepilot/static/correlation-heatmap.js',
    'src/timepilot/derived_assets.py','src/timepilot/derived_assets_api.py',
    'src/timepilot/bi_nl_evaluation.py',

    'src/timepilot/bi_tool_registry.py', 'src/timepilot/bi_query_engine.py',
    'src/timepilot/bi_agent_service.py', 'src/timepilot/bi_agent_api.py',
    'src/timepilot/static/bi-conversation.js', 'src/timepilot/static/bi-conversation.css',
    # v0.23.0 and v0.23.1: scoped agent tools, immutable BI workspaces and live acceptance
    'src/timepilot/bi_tool_registry.py', 'src/timepilot/bi_query_engine.py',
    'src/timepilot/bi_agent_service.py', 'src/timepilot/bi_agent_api.py',
    'src/timepilot/static/bi-conversation.js', 'src/timepilot/static/bi-conversation.css',
    'tests/test_conversational_bi_v0231.py',
    'frontend/native-bi/tests/analytical-dashboard-v0231.test.mjs',
    'scripts/accept_conversational_bi_v0231.py',
    'scripts/accept_bi_conversation_browser_v0231.py',

    'pyproject.toml',
    'src/timepilot/__init__.py', 'src/timepilot/__main__.py',
    'src/timepilot/sdk.py', 'src/timepilot/api.py', 'src/timepilot/cli.py',
    'src/timepilot/config.py', 'src/timepilot/db.py',
    'src/timepilot/native_bi.py', 'src/timepilot/native_bi_api.py',
    'src/timepilot/static/index.html', 'src/timepilot/static/app.js',
    'src/timepilot/static/native-bi.js',
    'src/timepilot/modeling_workflow.py', 'src/timepilot/modeling_api.py',
    'src/timepilot/modeling_adapters.py', 'src/timepilot/industrial_plugins.py',
    'src/timepilot/static/modeling-ui.js', 'src/timepilot/static/modeling-ui.css',
    'src/timepilot/enterprise_security.py', 'src/timepilot/physical_store.py',
    'src/timepilot/industrial_bi.py', 'src/timepilot/static/security-client.js',
    'src/timepilot/static/identity.js', 'src/timepilot/static/login.html',
    'src/timepilot/static/identity.html',
    'src/timepilot/data_schema.py', 'src/timepilot/generic_assets.py',
    'src/timepilot/data_platform.py', 'src/timepilot/project_publication.py',
    'src/timepilot/generic_publish_checkpoint.py', 'src/timepilot/build_lock.py',
    'src/timepilot/runtime_backup.py',
    'scripts/preflight_schema.py', 'scripts/backup_runtime.py',
    'src/timepilot/smart_import.py', 'src/timepilot/smart_import_api.py',
    'src/timepilot/data_understanding.py', 'src/timepilot/data_understanding_api.py',
    'src/timepilot/static/smart-import-ui.js',
    'src/timepilot/smart_workbench.py', 'src/timepilot/smart_workbench_api.py',
    'src/timepilot/static/smart-workbench-ui.js', 'src/timepilot/static/smart-workbench-ui.css',
    'src/timepilot/data_assets.py', 'src/timepilot/data_assets_api.py',
    'src/timepilot/static/data-assets-ui.js',
    'src/timepilot/agent_tools.py', 'src/timepilot/agent_executor.py',
    'src/timepilot/agent_api.py', 'src/timepilot/static/agent-ui.js',
    'src/timepilot/semantic_benchmark.py',
    'src/timepilot/auto_experiment.py',
    'src/timepilot/research_api.py',
    'src/timepilot/mechanisms/identification.py',
    'src/timepilot/static/research-ui.js',
    'src/timepilot/projects.py', 'src/timepilot/projects_api.py',
    'src/timepilot/workbook_intelligence.py',
    'src/timepilot/project_import_jobs.py', 'src/timepilot/import_checkpoints.py',
    'src/timepilot/static/project-bi-ui.js', 'src/timepilot/static/project-bi-ui.css',
    'src/timepilot/static/project-ui.js', 'src/timepilot/static/project-ui.css',
    'scripts/ensure_native_bi.py',
    'scripts/node_toolchain.py',
    'scripts/npm_runtime.py',
)


def check_runtime_tree(root: Path) -> tuple[list[str], list[str], dict | None]:
    """Categorize source issues as fatal runtime faults or release-only warnings.

    Runtime does not require a release manifest or development dotfiles; source
    archive verification still uses the strict full-tree contract unchanged.
    """
    all_issues, manifest = check_tree(root)
    # Startup must never fail merely because source-distribution QA files,
    # historical reports, test fixtures or frontend test sources were excluded
    # from an installed app. They remain strictly required by check_tree().
    # Executable Python and the actual launch/setup entrypoints are fatal.
    runtime_scripts = {
        'launcher.py', 'verify_installation.py', 'release_integrity.py',
        'ensure_native_bi.py', 'setup_native_bi.py', 'build_native_bi.py',
        'node_toolchain.py', 'npm_runtime.py', 'npm_lock_health.py',
        'sync_requirements.py', 'repair_installation.py', 'restore_hidden.py',
        'backup_runtime.py', 'preflight_schema.py',
    }
    critical = {name for name in RUNTIME_REQUIRED
                if name.startswith('src/timepilot/')
                or name in {'pyproject.toml', 'TIMEPILOT.bat', 'TIMEPILOT.sh'}
                or (name.startswith('scripts/') and name[8:] in runtime_scripts)}
    errors: list[str] = []
    warnings: list[str] = []
    for filename in sorted(critical):
        if not (root / filename).is_file():
            errors.append(f'MISSING RUNTIME FILE: {filename}')
    for issue in all_issues:
        if issue.startswith('MIXED VERSION:'):
            errors.append(issue)
        elif issue.startswith('MISSING FILE:'):
            filename = issue[len('MISSING FILE:'):].strip()
            # An ordinary installed app may intentionally omit developer files.
            if filename not in critical:
                warnings.append('RELEASE-ONLY: ' + issue)
        elif issue.startswith('CHANGED OR DAMAGED FILE:'):
            filename = issue.split(':', 1)[1].strip()
            if filename in critical:
                errors.append(issue)
            else:
                warnings.append('RELEASE-ONLY: ' + issue)
        else:
            warnings.append('RELEASE-ONLY: ' + issue)
    return sorted(set(errors)), sorted(set(warnings)), manifest


def file_sha256(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            sha.update(block)
    return sha.hexdigest()


def valid_relative_path(value: str) -> bool:
    if not isinstance(value, str) or not value or '\\' in value or '\x00' in value:
        return False
    if any(ord(c) < 32 for c in value) or ':' in value:
        return False
    path = PurePosixPath(value)
    return (not path.is_absolute() and path.as_posix() == value and
            all(part not in {'', '.', '..'} for part in path.parts))


def tracked_path(root: Path, path: Path) -> bool:
    if not path.is_file() or path.is_symlink():
        return False
    relative = path.relative_to(root)
    parts = relative.parts
    if any(part in SKIP_DIRS or part.startswith(('.native-bi-staging-', '.timepilot-staging-'))
           for part in parts):
        return False
    if relative.as_posix().startswith('src/timepilot/static/native-bi/'):
        return False
    # A genuine npm lock, once generated and reviewed, is part of the release.
    if path.name in SKIP_FILES or path.suffix.lower() in SKIP_SUFFIXES:
        return False
    return True


def source_files(root: Path) -> dict[str, Path]:
    """Walk tracked source ONLY; do not enumerate huge runtime/node_modules trees."""
    output: dict[str, Path] = {}
    for folder, directories, names in os.walk(root, followlinks=False):
        current = Path(folder)
        directories[:] = [name for name in directories
                          if name not in SKIP_DIRS
                          and not name.startswith(('.native-bi-staging-', '.timepilot-staging-'))
                          and not (current == root / 'src/timepilot/static' and name == 'native-bi')
                          and not (current / name).is_symlink()]
        for name in names:
            path = current / name
            if tracked_path(root, path):
                output[path.relative_to(root).as_posix()] = path
    return dict(sorted(output.items()))


def project_version(root: Path) -> str:
    payload = tomllib.loads((root / 'pyproject.toml').read_text(encoding='utf-8'))
    return payload['project']['version']


def build_manifest(root: Path) -> dict:
    problems = recovery_pair_issues(root)
    if problems:
        raise ValueError('; '.join(problems))
    files = source_files(root)
    missing = sorted(set(REQUIRED) - files.keys())
    if missing:
        raise ValueError('Incomplete source tree, missing: ' + ', '.join(missing))
    version = project_version(root)
    payload = {
        'format': FORMAT,
        'version': version,
        'native_bi_release_status': 'source-only-requires-local-build',
        'files': {name: {'sha256': file_sha256(path), 'bytes': path.stat().st_size}
                  for name, path in files.items()},
    }
    return payload


def write_manifest(root: Path) -> dict:
    payload = build_manifest(root)
    target = root / MANIFEST_NAME
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + '.tmp')
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    os.replace(temp, target)
    return payload


def validate_manifest(root: Path, payload: object, *, detect_extra: bool = True) -> list[str]:
    if not isinstance(payload, dict) or payload.get('format') != FORMAT:
        return ['Invalid release manifest format; restore the complete current source archive.']
    files = payload.get('files')
    if not isinstance(files, dict):
        return ['Release manifest is missing its file map.']
    issues: list[str] = []
    try:
        version = project_version(root)
        if payload.get('version') != version:
            issues.append(f'MIXED VERSION: manifest={payload.get("version")}, Python={version}')
        init_text = (root / 'src/timepilot/__init__.py').read_text(encoding='utf-8')
        match = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', init_text, re.M)
        if not match or match.group(1) != version:
            issues.append('MIXED VERSION: timepilot.__version__ differs from pyproject.toml')
        for name in ('src/timepilot/api.py', 'src/timepilot/static/index.html'):
            if not (root / name).is_file():
                issues.append(f'MISSING FILE: {name}')
    except (OSError, KeyError, ValueError, tomllib.TOMLDecodeError) as exc:
        issues.append(f'Cannot read Python package version: {exc}')
    missing = sorted(set(REQUIRED) - set(files))
    if missing:
        issues.append('RELEASE INCOMPLETE: manifest omits ' + ', '.join(missing))
    for name, meta in sorted(files.items()):
        if not valid_relative_path(name):
            issues.append(f'UNSAFE PATH: {name!r}')
            continue
        target = root.joinpath(*PurePosixPath(name).parts)
        if not target.resolve().is_relative_to(root.resolve()):
            issues.append(f'UNSAFE SYMLINK: {name}')
            continue
        if target.is_symlink() or not target.is_file():
            issues.append(f'MISSING FILE: {name}')
            continue
        if not isinstance(meta, dict) or type(meta.get('bytes')) is not int or not isinstance(meta.get('sha256'), str):
            issues.append(f'BAD MANIFEST ENTRY: {name}')
            continue
        if target.stat().st_size != meta['bytes'] or file_sha256(target) != meta['sha256']:
            issues.append(f'CHANGED OR DAMAGED FILE: {name}')
    issues.extend(recovery_pair_issues(root))
    if detect_extra:
        extra = set(source_files(root)) - set(files)
        if extra:
            issues.append('EXTRA SOURCE FILES (possible mixed release): ' + ', '.join(sorted(extra)[:30]))
    return issues


def check_tree(root: Path, *, detect_extra: bool = False) -> tuple[list[str], dict | None]:
    try:
        payload = json.loads((root / MANIFEST_NAME).read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        return [f'Release manifest missing or invalid: {exc}'], None
    return validate_manifest(root, payload, detect_extra=detect_extra), payload


def check_target_source(root: Path) -> tuple[list[str], dict | None, str | None]:
    """Strict source check with one explicit, validated local build artifact.

    A generated npm lock is allowed on a target host, not promoted to signed
    source. A signed lock still has to match its manifest. No other extra
    tracked source file is exempted.
    """
    issues, manifest = check_tree(root, detect_extra=False)
    if not isinstance(manifest, dict) or not isinstance(manifest.get('files'), dict):
        return issues, manifest, None
    name = 'frontend/native-bi/package-lock.json'
    extras = set(source_files(root)) - set(manifest['files'])
    local_hash = None
    lock = root / name
    if lock.is_symlink():
        issues.append('UNSAFE LOCAL NPM LOCK: symlink')
    elif lock.is_file():
        try:
            from npm_lock_health import lock_issues
        except ImportError:
            from scripts.npm_lock_health import lock_issues
        problems = lock_issues(lock.parent)
        issues.extend(problems)
        if name in extras and not problems:
            local_hash = file_sha256(lock)
            extras.remove(name)
    if extras:
        issues.append('EXTRA SOURCE FILES (possible mixed release): ' + ', '.join(sorted(extras)[:30]))
    return issues, manifest, local_hash
