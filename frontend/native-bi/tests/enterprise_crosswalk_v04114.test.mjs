import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
const src=fs.readFileSync(new URL('../../../src/timepilot/static/data-foundation-ui.js',import.meta.url),'utf8');
test('source-specific material mapping audit has editable identity/time column selectors',()=>{
  assert.match(src,/data-df-crosswalk-column/);
  assert.match(src,/tp-df-crosswalk-json/);
  for(const field of ['source_system','source_namespace','source_id','valid_at','decision_at'])
    assert.ok(src.includes(field));
});
test('material mapping is read-only and explains limitations to business users',()=>{
  assert.match(src,/data-df="enterprise-crosswalk"/);
  assert.match(src,/api\('\/enterprise-contracts\/crosswalk-preview'/);
  assert.match(src,/enterpriseCrosswalkAudit\.truncated/);
  assert.match(src,/不具备企业审批权限/);
  assert.match(src,/未执行任何映射写入/);
});
