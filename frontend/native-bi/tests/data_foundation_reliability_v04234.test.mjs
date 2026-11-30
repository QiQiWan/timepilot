import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
const code=fs.readFileSync(new URL('../../../src/timepilot/static/data-foundation-ui.js',import.meta.url),'utf8');
test('runtime view reads persisted queue counts without claiming live resource metrics',()=>{
 assert.match(code,/api\('\/forecast-runtime-status'\)/);assert.match(code,/r.active_due_slots/);assert.match(code,/x.waiting_for_capacity/);
});
test('actual correction uses a loaded, pinned revision digest and human confirmation',()=>{
 assert.match(code,/expected_record_sha256:snap.record/);assert.match(code,/snap.sid!==sid/);assert.match(code,/snap.sha!==sha/);assert.match(code,/data-df="forecast-revision-submit"[^>]*disabled/);assert.match(code,/\/actual-revisions/);assert.match(code,/window.confirm\('确认追加历史修订/);
});
