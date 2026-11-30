import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
const source=fs.readFileSync(new URL('../../../src/timepilot/static/data-foundation-ui.js',import.meta.url),'utf8');

test('quick model validation chooser exposes real device and month holdout separately',()=>{
  assert.match(source,/\['leave_device_out','跨设备留出/);
  assert.match(source,/\['leave_month_out','跨月份留出/);
  assert.match(source,/\['rolling_origin','滚动多折/);
  assert.match(source,/验证方案/);
});

test('workflow keeps explicit confirmation and rejection across page restore',()=>{
  assert.match(source,/confirm_target/);
  assert.match(source,/confirm_availability/);
  assert.match(source,/confirm_split/);
  assert.match(source,/draftRevision/);
  assert.match(source,/人工审批状态不会在刷新后自动恢复/);
});
