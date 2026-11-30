import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
const code=fs.readFileSync(new URL('../../../src/timepilot/static/data-foundation-ui.js',import.meta.url),'utf8');
test('large training and small promotion are separate; clocks and feature selection exposed',()=>{
  assert.match(code,/partitionTrainForm\(detail,catalog\)/);assert.match(code,/detail\.rows<=20000/);
  assert.match(code,/name="large-x"/);assert.match(code,/large-train-before/);assert.match(code,/large-final-from/);
  assert.match(code,/partitioned-task-views\/.*\/training/);assert.match(code,/不会再选择参数/);
});
test('owner-scoped queue progress and separate final confirmation are visible',()=>{
  assert.match(code,/api\('\/partition-training'\)/);assert.match(code,/development_sha256:btn\.dataset\.sha/);
  assert.match(code,/final_queued/);assert.match(code,/embargo_train\+j\.development\.membership\.embargo_validation/);
  assert.match(code,/resuming:'复用已核验分区'/);
});
test('automatic modeling exposes bounded fitting, diagnostics and same-validation gains',()=>{
  assert.match(code,/name="large-mode"/);assert.match(code,/value="auto"/);assert.match(code,/value="ridge"/);
  assert.match(code,/train_profile:'训练集缺失诊断'/);assert.match(code,/diagnostic_sample_rows/);
  assert.match(code,/imputed_pearson_with_target/);assert.match(code,/selected_minus_full_mae/);
  assert.match(code,/c\.model\.fit_rows/);assert.match(code,/受限样本决策树/);
});
test('optional model advice is consent-gated and never submits development',()=>{
  const advice=code.slice(code.indexOf("if(action==='partition-train-plan'){"),code.indexOf("if(!window.confirm('确认训练配置和最终留出边界？"));
  assert.match(advice,/window\.confirm/);assert.match(advice,/training-plan/);assert.match(advice,/use_llm:true/);
  assert.match(advice,/plan\.request\.mode/);assert.match(advice,/return true/);
  assert.doesNotMatch(advice,/confirm:true/);assert.doesNotMatch(advice,/\/training'[,)]/);
});
test('partition result has a bounded query, group pages and original sample evidence',()=>{
  assert.match(code,/prediction-asset/);assert.match(code,/group_offset:String\(groupOffset\)/);
  assert.match(code,/partition-result-lineage/);assert.match(code,/residual/);assert.match(code,/q\.histogram/);
  assert.match(code,/partition_job_id/);assert.match(code,/partition_result_sha/);assert.match(code,/partitionResultRequest/);
  assert.match(code,/下载冻结数值模型 JSON/);assert.match(code,/下载评价报告/);
  const rw=fs.readFileSync(new URL('../../../src/timepilot/static/result-workbench-ui.js',import.meta.url),'utf8');
  assert.match(rw,/d\.reader==='partition_prediction_asset'/);assert.match(rw,/openPartition\(r\.reference,d\.choices\[0\]\.evidence_sha256\)/);
});
test('advanced split configuration, local membership preflight, and separate evidence are exposed',()=>{
  for(const field of ['large-strategy','large-rolling','large-holdout-entities'])assert.ok(code.includes(field));
  assert.match(code,/membership_preview/);assert.match(code,/max_candidate_evaluations/);
  assert.match(code,/p_holm_nominal/);assert.match(code,/permutation_mae_increase/);assert.match(code,/strategy_comparison/);
  assert.match(code,/pooled_mae/);assert.match(code,/worst_fold_mae/);assert.match(code,/selection_validation\.rows/);
  assert.match(code,/advanced\?\{use_llm:false\}:\{use_llm:true\}/);
});
test('bounded agent is read-only with explicit external-data consent and no submission',()=>{
  const agent=code.slice(code.indexOf("if(action==='partition-train-agent'){"),code.indexOf("if(action==='partition-train-plan'){"));
  assert.match(agent,/window\.confirm/);assert.match(agent,/training-agent-plan/);assert.match(agent,/max_candidate_evaluations/);assert.match(agent,/plan\.trace/);assert.match(agent,/return true/);
  assert.doesNotMatch(agent,/confirm:true/);assert.doesNotMatch(agent,/\/training'[,)]/);
});
test('pinned forecast workflow exposes source review, preflight, due tasks and actual evidence',()=>{
  for(const action of ['forecast-review','forecast-preflight','forecast-submit','forecast-actual','forecast-retry','forecast-cancel'])assert.ok(code.includes(action));
  assert.match(code,/model_sha256/);assert.match(code,/replacement_reviews/);assert.match(code,/\/partition-forecasts\/preflight/);assert.match(code,/evaluation_as_of/);assert.match(code,/manifest_sha256:btn\.dataset\.sha/);
});
