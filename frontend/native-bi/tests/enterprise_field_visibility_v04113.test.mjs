import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
const src=fs.readFileSync(new URL('../../../src/timepilot/static/data-foundation-ui.js',import.meta.url),'utf8');
test('business feature availability audit requires explicit decision time and feature choice',()=>{
  assert.match(src,/data-df="enterprise-pit"/);
  assert.match(src,/tp-df-enterprise-decision/);
  assert.match(src,/data-df-enterprise-x/);
  assert.match(src,/请选择预测决策时间列/);
  assert.match(src,/请明确勾选至少一个业务特征字段/);
  assert.match(src,/api\('\/enterprise-contracts\/visibility-preview'/);
  assert.match(src,/enterpriseAudit\.features/);
  assert.match(src,/不自动确认、不生成训练特征/);
});
test('switching asset or template clears previous availability evidence',()=>{
  assert.match(src,/if\(el\?\.id==='tp-df-asset'\).*enterpriseAudit=null/);
  assert.match(src,/if\(el\?\.id==='tp-df-enterprise-template'\).*enterpriseAudit=null/);
});
test('decision time and checked features persist across a result rerender',()=>{
  assert.match(src,/enterpriseDecisionColumn=decision;enterprisePickedFeatures=fields\.slice\(\)/);
  assert.match(src,/enterpriseDecisionColumn===c\?'selected':''/);
  assert.match(src,/enterprisePickedFeatures\.includes\(f\.name\)\?'checked':''/);
  assert.match(src,/enterpriseDecisionColumn='';enterprisePickedFeatures=\[\]/);
});
