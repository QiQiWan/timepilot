import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
const src = fs.readFileSync(new URL('../../../src/timepilot/static/data-foundation-ui.js',import.meta.url),'utf8');
test('business users can choose, map and inspect enterprise contract drafts',()=>{
  assert.match(src,/tp-df-enterprise-template/);
  assert.match(src,/data-df-map/);
  assert.match(src,/data-df="enterprise-recommend"/);
  assert.match(src,/data-df="enterprise-load"/);
  assert.match(src,/data-df="enterprise-preview"/);
  assert.match(src,/data-df="enterprise-profile"/);
  assert.match(src,/api\('\/enterprise-contracts\/data-profile'/);
  assert.match(src,/sample_rows/);
  assert.match(src,/source_rows/);
});
test('switching asset/template clears stale approvals and sample-quality evidence',()=>{
  assert.match(src,/if\(el\?\.id==='tp-df-asset'\)\{enterprisePreview=null;enterpriseProfile=null;/);
  assert.match(src,/if\(el\?\.id==='tp-df-enterprise-template'\)\{enterpriseTemplateId=el\.value;enterprisePreview=null;enterpriseProfile=null;/);
  assert.match(src,/draftRevision=0;enterprisePreview=null;enterpriseProfile=null;/);
  assert.match(src,/未自动确认、未自动发布/);
  assert.doesNotMatch(src,/enterpriseProfile\..*register_semantic/);
});
