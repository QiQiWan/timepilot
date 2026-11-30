import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
const src=fs.readFileSync(new URL('../../../src/timepilot/static/data-foundation-ui.js',import.meta.url),'utf8');
test('business users can preview contract changes without automatic approval',()=>{
  assert.match(src,/data-df="enterprise-impact"/);
  assert.match(src,/tp-df-enterprise-new-json/);
  assert.match(src,/api\('\/enterprise-contracts\/change-impact'/);
  assert.match(src,/enterpriseImpact\.affected_views/);
  assert.match(src,/不改变审批或训练/);
});
test('signed feature evidence is accessible in model result provenance',()=>{
  assert.match(src,/sample_lineage\?\.feature_evidence/);
  assert.match(src,/effective_known_at/);
  assert.match(src,/field_visibility_contract/);
});
