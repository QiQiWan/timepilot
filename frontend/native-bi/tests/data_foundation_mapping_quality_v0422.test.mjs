import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
const df=fs.readFileSync(new URL('../../../src/timepilot/static/data-foundation-ui.js',import.meta.url),'utf8');
const project=fs.readFileSync(new URL('../../../src/timepilot/static/project-ui.js',import.meta.url),'utf8');
test('mapping UI supplies review fields and loads registered versions',()=>{
  assert.match(df,/api\('\/entity-mappings',\{name:/);
  for(const field of ['approval_ref','source_namespace','canonical_namespace','review_note','confirm'])assert.ok(df.includes(field));
  assert.match(df,/tp-df-mapping-confirm/);
  assert.match(df,/mappingSets.filter/);
});
test('selected mapping survives task draft and independent samples exclude it',()=>{
  assert.match(df,/crosswalk_id\?\{crosswalk_id\}/);
  assert.match(df,/x\.crosswalk_id\?\{crosswalk_id:x\.crosswalk_id\}/);
  assert.match(df,/independent&&\(r\.temporal_join!=='current'\|\|r\.crosswalk_id\)/);
  assert.match(df,/mapping_evidence/);
});
test('quality review uses both preview IDs, confirmation and persisted result',()=>{
  assert.match(project,/before_job_id:value\('before'\),after_job_id:value\('after'\)/);
  assert.match(project,/data-quality-confirm/);
  assert.match(project,/identity_comparison/);
  assert.match(project,/recheck_passed_scope_changed/);
});
test('published standard data has exact preview and signed export',()=>{
  assert.match(project,/standard-exact-preview/);
  assert.match(project,/\/standardizations\/\$\{u\(own.run_id\)\}\/download/);
  assert.match(project,/原始精度和前导零/);
});
