import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
const content = fs.readFileSync(new URL('../../../src/timepilot/static/data-foundation-ui.js',import.meta.url),'utf8');

test('clear model-screen explanation for source publication after decision',()=>{
  assert.match(content, /Anchor X publication is later than decision_at/);
  assert.match(content, /存在未来信息泄漏/);
  assert.match(content, /请选择当时已知的字段/);
});
test('bounded task-view rejection has a non-truncating user explanation',()=>{
  assert.match(content, /Anchor source exceeds TaskView max_rows/);
  assert.match(content, /20,000 行上限/);
  assert.match(content, /不会自动截断/);
});
