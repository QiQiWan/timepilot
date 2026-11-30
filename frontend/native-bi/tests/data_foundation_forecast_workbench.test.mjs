import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const code=fs.readFileSync(new URL('../../../src/timepilot/static/data-foundation-ui.js',import.meta.url),'utf8');
const context={window:{}};vm.runInNewContext(code,context);
const parse=context.window.TimePilotDataFoundation.parseBusinessActualCsv;
const header='entity_id,target_at,actual,available_at,business_key,decision_at';
test('actual CSV retains leading zeros and quoted keys, handles BOM and CRLF',()=>{
 const rows=parse('\uFEFF'+header+'\r\n0007,2025-01-01T00:00:00Z,1.25,2025-01-02T00:00:00Z,"A,""B""",\r\n');
 assert.equal(rows.length,1);assert.equal(rows[0].entity_id,'0007');assert.equal(rows[0].business_key,'A,"B"');assert.equal(rows[0].actual,1.25);assert.equal(rows[0].decision_at,undefined);
});
test('actual CSV rejects unknown columns, malformed quotes, empty or invalid numeric values, oversized batches',()=>{
 for(const bad of [header+',extra\n',header+'\nA,t,,a,k,d',header+'\nA,t,NaN,a,k,d',header+'\n"A,t,1,a,k,d',header+'\n"A"x,t,1,a,k,d',header+'\nA,t,1,a,k',header+'\n'+Array(5001).fill('A,t,1,a,k,d').join('\n')])assert.throws(()=>parse(bad));
});
test('workbench stages, verified deep links, signed native aggregate and stale-preview checks',()=>{
 assert.match(code,/workspaceAreas=\[\['build'/);assert.match(code,/forecast_model_sha/);assert.match(code,/forecast_manifest_sha/);assert.match(code,/X-Trend-SHA256/);assert.match(code,/checked\?\.signature!==signature/);assert.match(code,/preview_rows/);
});
test('quantity trend carries aggregation mode and separates paired from full sums',()=>{
 assert.match(code,/name="trend-aggregation"/);assert.match(code,/option value="mean"/);assert.match(code,/option value="sum"/);
 assert.match(code,/\['sum_prediction','sum_paired_prediction','sum_actual'\]/);
 assert.match(code,/\['entity','start','end','axis','bucket','aggregation'\]/);
});
test('reviewed identity and intermittent-demand controls reach registered inputs',()=>{
 const smart=fs.readFileSync(new URL('../../../src/timepilot/static/smart-import-ui.js',import.meta.url),'utf8');
 const sequence=fs.readFileSync(new URL('../../../src/timepilot/static/sequence-forecast-ui.js',import.meta.url),'utf8');
 assert.match(smart,/agent-canonical-identity/);assert.match(smart,/canonical_entity_identity:canonical/);assert.match(smart,/canonical&&!series/);
 assert.match(sequence,/croston_sba/);assert.match(sequence,/panel_totals/);
});
test('periodic forecast registration, pinned model and revisioned pause are connected',()=>{
 assert.match(code,/function cyclePanel/);assert.match(code,/api\('\/forecast-cycles'/);assert.match(code,/model_sha256:model\(\)\.dataset\.sha/);assert.match(code,/min_rows_per_slot:Number/);assert.match(code,/expected_revision:Number\(btn\.dataset\.revision\)/);assert.match(code,/\/bundles'/);assert.match(code,/\/history'/);
});
test('monitoring requires explicit cutoff and presents review-only recommendation',()=>{
 assert.match(code,/function monitorResult/);assert.match(code,/slot_from:value\('cycle-mon-first'\)/);assert.match(code,/evaluation_as_of:value\('cycle-mon-asof'\)/);assert.match(code,/insufficient_cycle_slots/);assert.match(code,/review_retraining/);assert.match(code,/monitor_sha256/);
});
test('reviewed business suggestions retain explicit confirmation and no submit',()=>{
 const seq=fs.readFileSync(new URL('../../../src/timepilot/static/sequence-forecast-ui.js',import.meta.url),'utf8');
 assert.match(code,/data-task-business-template/);assert.match(code,/semantic_sha256:b.semantic_sha256/);assert.match(code,/if\(f.column===t.mapping.target\)el.checked=false/);
 assert.match(seq,/data-seq-template-apply/);assert.match(seq,/q\('confirm'\).checked=false/);assert.match(seq,/t.sequence_defaults/);
});
test('future domain study configuration retains group-only codes and explicit review',()=>{
 assert.match(code,/domain_holdout:\{kind:'entity',entities\}/);assert.match(code,/domain_holdout:\{kind:'condition',condition_feature:feature,condition_values:values\}/);assert.match(code,/工况分组字段仅用于评价/);assert.match(code,/classification_evidence/);
});

test('captured source receipts and paired comparison reach reviewed APIs',()=>{
 assert.match(code,/capture_receipts:JSON.parse/);assert.match(code,/api\('\/forecast-comparison'/);assert.match(code,/reference_manifest_sha256:a.dataset.sha/);assert.match(code,/candidate_manifest_sha256:b.dataset.sha/);
});
test('optional classification threshold and calibration preserve original evidence',()=>{
 assert.match(code,/operating_point:\{false_negative_cost:fn,false_positive_cost:fp/);assert.match(code,/d.classification_operating_point/);assert.match(code,/s.final\?\.classification_evidence/);assert.match(code,/s.final\?\.classification_operating_point/);
});
