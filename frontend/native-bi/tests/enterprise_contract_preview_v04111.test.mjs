import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';

const src=fs.readFileSync(new URL('../../../src/timepilot/static/data-foundation-ui.js',import.meta.url),'utf8');

test('enterprise protocol preview is an optional manual-review action in data preparation',()=>{
  assert.match(src,/tp-df-enterprise-json/);
  assert.match(src,/data-df="enterprise-preview"/);
  assert.match(src,/api\('\/enterprise-contracts\/preview'/);
  assert.match(src,/source_columns|source_sha256|entity_key_hint/);
  assert.match(src,/h\(enterpriseContractText\)/);
  assert.match(src,/enterprisePreview\.status==='blocked'/);
  assert.match(src,/enterpriseContractText\.length>200000/);
  assert.doesNotMatch(src,/enterprisePreview\.semantic_proposal.*(?:register_semantic|confirm_semantics|auto_confirm)/);
});

test('source-selection resets preview and review does not mutate published model state',()=>{
  assert.match(src,/if\(el\?\.id==='tp-df-asset'\)\{enterprisePreview=null;/);
  assert.match(src,/未自动确认|can_auto_confirm/);
});
