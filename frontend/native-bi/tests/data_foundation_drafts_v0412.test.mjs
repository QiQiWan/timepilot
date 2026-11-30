import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../../../src/timepilot/static/data-foundation-ui.js',import.meta.url),'utf8');
function makeUI(backend){
 const root={isConnected:true,innerHTML:'',querySelector(q){
  if(q==='#tp-df-message')return {textContent:'',className:''};
  if(q==='#tp-df-asset')return {value:'orders|v1'};
  return null;
 }};
 const context={root,toast(){},req:(url,opts={})=>backend(url,opts)};
 const window={};
 vm.runInNewContext(source,{window,Date,URL,Promise,encodeURIComponent,console});
 return {window,context,root};
}
function click(ui,which){return ui.window.TimePilotDataFoundation.click({
 target:{closest(){return {dataset:{df:which},disabled:false};}},preventDefault(){}});}
function mockForm(){return {
 id:'tp-df-semantic',elements:Object.fromEntries(Object.entries({
  shape:'table',grain:'one order',entity_namespace:'equipment',primary_key:'order_id',
  entity_key:'device_id',event_time:'observed_at',known_at:'known_at',
  time_zone:'UTC',review_note:'Reviewed source asset with process owner'
 }).map(([k,v])=>[k,{value:v,checked:false}])),
 querySelector(q){return q.startsWith('[data-df-semantic=')?{value:'measurement'}:null;}
};}
test('confirmed semantics and frozen references persist across page reload; explicit clearing does not delete source',async()=>{
 let persisted=null;let revision=0;let deletes=0;
 const calls=[];
 const backend=async(url,opts={})=>{
  calls.push(url);
  if(url.endsWith('/data-catalog'))return {assets:[{asset_id:'orders',version_id:'v1',kind:'generic_table',name:'Orders',missing:false}]};
  if(url.endsWith('/workflow-draft')){
   if(opts.method==='DELETE'){persisted=null;revision=0;deletes++;return {status:'cleared'};}
   if(opts.method==='POST'){
    const data=JSON.parse(opts.body);
    assert.equal(data.expected_revision,revision);
    persisted=data;revision++;return {revision,status:'saved'};
   }
   return !persisted?{status:'empty',revision:0}:{status:'restored',revision,
     reviewed:persisted.reviewed.map(x=>({...x,semantic:{fields:[
       {source_column:'order_id',physical_type:'string'},
       {source_column:'device_id',physical_type:'string'},
       {source_column:'observed_at',physical_type:'datetime'},
       {source_column:'known_at',physical_type:'datetime'},
       {source_column:'load',physical_type:'float'},
       {source_column:'target',physical_type:'float'}],
       primary_key:['order_id'],event_time:'observed_at',known_at:'known_at',
       entity_key:'device_id'}})),relations:persisted.relations,
     task:persisted.task,bundle_id:persisted.bundle_id,view_id:persisted.view_id};
  }
  if(url.endsWith('/inspect'))return {asset_id:'orders',version_id:'v1',row_count:96,
    suggestions:{raw_columns:['order_id','device_id','observed_at','known_at','load','target'],
    fields:[{name:'load',physical_type:'float'}],shapes:{proposals:[{shape:'table',confidence:'high'}]}}};
  if(url.endsWith('/semantics'))return {semantic_sha256:'a'.repeat(64),checked_rows:96};
  if(url.endsWith('/relations/preview'))return {status:'review_required',checked_source_rows:96,relations:[],writes_performed:0};
  if(url.endsWith('/bundles')&&opts.method==='POST')return {bundle_id:'b'.repeat(24),assets:1,relations:0};
  throw Error('Unexpected route: '+url);
 };
 const first=makeUI(backend);
 await first.window.TimePilotDataFoundation.render(first.context,'p1');
 await click(first,'inspect');
 await first.window.TimePilotDataFoundation.submit({target:mockForm(),preventDefault(){},submitter:null});
 assert.equal(persisted.reviewed.length,1);
 assert.equal(persisted.reviewed[0].binding.asset_id,'orders');
 const second=makeUI(backend);
 await second.window.TimePilotDataFoundation.render(second.context,'p1');
 assert.match(second.root.innerHTML,/已审核/);
 assert.match(second.root.innerHTML,/a1/);
 await click(second,'freeze-bundle');
 assert.ok(persisted.bundle_id);
 assert.match(second.root.innerHTML,/name="history_column"/);
 assert.match(second.root.innerHTML,/name="category_column"/);
 await click(second,'clear-draft');
 assert.equal(deletes,1);
 assert.equal(persisted,null);
 assert.doesNotMatch(second.root.innerHTML,/数据集合已冻结/);
 assert.ok(calls.some(x=>x.endsWith('/workflow-draft')));
});

test('frontend declares fixed vocabulary and bounded strictly-past window configuration',()=>{
 assert.match(source,/operation:'history_mean'/);
 assert.match(source,/lookback_seconds:hours\*3600/);
 assert.match(source,/operation:'category_onehot'/);
 assert.match(source,/categories:values,unknown_policy:'other'/);
 assert.match(source,/new Set\(values\)\.size!==values\.length/);
 assert.match(source,/compile_backend/);
});
