import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {createHash,webcrypto} from 'node:crypto';
const code=fs.readFileSync(new URL('../../../src/timepilot/static/data-foundation-ui.js',import.meta.url),'utf8');
const context={window:{},URL,TextDecoder,Uint8Array,crypto:webcrypto};vm.runInNewContext(code,context);
const {sourceConfig,capturedReceipt}=context.window.TimePilotDataFoundation;
const base={kind:'directory',path:'C:/drop',pattern:'*.csv',mapping:'entity_id=code\nvalue=amount\nwatermark=seq',keys:'entity_id',initial:'0',cursor:'seq',table:'measurements',url:'https://example.invalid/feed',token:'SOURCE_TOKEN'};
const normalize=x=>JSON.parse(JSON.stringify(x));
test('local config wizard exports ordered mappings and no secret values',()=>{
 assert.deepEqual(normalize(sourceConfig(base)),{kind:'directory',columns:{entity_id:'code',value:'amount',watermark:'seq'},primary_key:['entity_id'],path:'C:/drop',pattern:'*.csv'});
 assert.equal(sourceConfig({...base,kind:'sqlite'}).cursor_field,'seq');assert.equal(sourceConfig({...base,kind:'http'}).token_env,'SOURCE_TOKEN');
 assert.equal(sourceConfig({...base,kind:'http'}).path,undefined);
 for(const bad of [{mapping:'x=x\nx=y'},{mapping:'x=x\ny=x'},{mapping:'__proto__=code'},{keys:'missing'},{pattern:'../*.csv'},{kind:'http',url:'https://user:pass@example.invalid/feed'},{kind:'http',url:'http://example.invalid/feed'},{kind:'http',url:'https://example.invalid/feed?secret=x'},{kind:'http',token:'actual-token!'},{kind:'sqlite',table:'obs; DROP TABLE obs'},{kind:'sqlite',initial:'9007199254740992'},{kind:'sqlite',initial:''}])assert.throws(()=>sourceConfig({...base,...bad}));
});
test('capture receipt importer hashes exact original bytes and rejects malformed inputs',async()=>{
 const doc={format:'source-candidate-v1',kind:'directory',status:'awaiting_import_and_semantic_review',output_rows:120,data_sha256:'1'.repeat(64)};
 const raw=Buffer.from(JSON.stringify(doc)+'\n');const file={size:raw.length,arrayBuffer:async()=>raw.buffer.slice(raw.byteOffset,raw.byteOffset+raw.byteLength)};
 const claim=await capturedReceipt(file);assert.deepEqual(normalize(claim.receipt),doc);assert.equal(claim.connector_receipt_sha256,createHash('sha256').update(raw).digest('hex'));
 await assert.rejects(()=>capturedReceipt({...file,size:1024*1024+1}));
 const bad=Buffer.from('{"format":"wrong"}');await assert.rejects(()=>capturedReceipt({size:bad.length,arrayBuffer:async()=>bad.buffer.slice(bad.byteOffset,bad.byteOffset+bad.byteLength)}));
});
test('workbench links evidence revision and explicit calibrated inference',()=>{
 assert.match(code,/comparison_sha256:rep.comparison_sha256/);assert.match(code,/expected_revision:Number\(slot.dataset.revision\)/);assert.match(code,/rep.request.evaluation_as_of!==value\('compare-asof'\)/);
 assert.match(code,/expected_policy_sha256:policy/);assert.match(code,/meta.state_sha256!==stateSha/);assert.match(code,/data-study-raw-policy/);assert.match(code,/predicted_label/);
});
