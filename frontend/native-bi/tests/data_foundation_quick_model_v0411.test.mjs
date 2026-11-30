import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../../../src/timepilot/static/data-foundation-ui.js',import.meta.url),'utf8');
const mockForm = (id, values) => ({
  id,
  elements:Object.fromEntries(Object.entries(values).map(([key,value])=>[key,{value,checked:value===true}])),
  querySelector(selector){
    if(selector.startsWith('[data-df-semantic='))return {value:'measurement'};
    if(selector==='[type=submit]')return {disabled:false};
    return null;
  }
});
const asset = (id) => ({kind:'generic_table',asset_id:id,version_id:'v1',name:`${id} original`,missing:false});
function fixture(){
  const root={isConnected:true,innerHTML:'',querySelector(selector){
    if(selector==='#tp-df-message')return {textContent:'',className:''};
    if(selector==='#tp-df-asset')return {value:root.selected};
    return null;
  },selected:'alpha|v1'};
  const calls=[];
  const context={root,toast(){},req:async(url,opts={})=>{
    calls.push({url,opts});
    if(url.endsWith('/data-catalog'))return {assets:[asset('alpha'),asset('beta'),{kind:'forecast_series',source:'specialized',name:'Old series',asset_id:'old',version_id:'v1'}]};
    if(url.endsWith('/inspect'))return {asset_id:url.includes('/alpha/')?'alpha':'beta',version_id:'v1',row_count:110,
      suggestions:{raw_columns:['row_id','device_id','observed_at','known_at','target','load'],
      fields:[{name:'load',physical_type:'float'}],shapes:{proposals:[{shape:'table',confidence:'high'}],entity_candidates:['device_id'],time_candidates:['observed_at']}}};
    if(url.endsWith('/semantics'))return {semantic_sha256:'a'.repeat(64),checked_rows:110};
    if(url.endsWith('/relations/preview'))return {status:'review_required',checked_source_rows:220,relations:[],writes_performed:0};
    if(url.endsWith('/bundles'))return {bundle_id:'b'.repeat(24),assets:2,relations:0};
    if(url.endsWith('/task-views/preview'))return {row_count:110,columns:['sample_id','decision_at'],sample_rows:[],issues:{}};
    throw Error(`Unexpected route ${url}`);
  }};
  const window={};
  vm.runInNewContext(source,{window,document:{},URL,Date,encodeURIComponent,console});
  return {window,context,root,calls};
}
function click(window,what){const btn={dataset:{df:what},disabled:false};return window.TimePilotDataFoundation.click({target:{closest(){return btn}},preventDefault(){}});}
async function review(fx){
  const fields={shape:'table',grain:'One decision row',entity_namespace:'equipment',primary_key:'row_id',entity_key:'device_id',
    time_zone:'UTC',event_time:'observed_at',known_at:'known_at',label_mature_at:null,valid_from:null,valid_to:null,
    review_note:'Reviewed with a factory engineer',confirmed:true};
  const form=mockForm('tp-df-semantic',fields);
  await fx.window.TimePilotDataFoundation.submit({target:form,preventDefault(){},submitter:null});
}
test('project quick-model page uses published assets and does not approve suggestions implicitly', async()=>{
  const fx=fixture();
  await fx.window.TimePilotDataFoundation.render(fx.context,'p1');
  assert.match(fx.root.innerHTML,/创建预测任务/);
  assert.match(fx.root.innerHTML,/alpha original/);
  assert.match(fx.root.innerHTML,/\[时序\] Old series/); // v0.41.8: old signed series shares the new creation entry
  assert.doesNotMatch(fx.root.innerHTML,/数据集合已冻结/);
  await click(fx.window,'inspect');
  assert.match(fx.root.innerHTML,/字段语义/);
  assert.match(fx.root.innerHTML,/label_mature_at/);
  assert.match(fx.root.innerHTML,/name="edge_source"/);
  assert.match(fx.root.innerHTML,/name="record_mode"/);
  await review(fx);
  assert.match(fx.root.innerHTML,/a1/);
  assert.doesNotMatch(fx.root.innerHTML,/关联为建议.*已审核/);
});
test('anchor switching updates the selected prediction table and target/time options',async()=>{
  const fx=fixture();
  await fx.window.TimePilotDataFoundation.render(fx.context,'p1');
  await click(fx.window,'inspect');
  await review(fx);
  fx.root.selected='beta|v1';
  await click(fx.window,'inspect');
  await review(fx);
  await click(fx.window,'freeze-bundle');
  assert.match(fx.root.innerHTML,/value="a1" selected/);
  const evt={target:{value:'a2',matches:s=>s==='[data-df-anchor]',closest:()=>null}};
  assert.equal(fx.window.TimePilotDataFoundation.change(evt),true);
  assert.match(fx.root.innerHTML,/value="a2" selected/);
  assert.match(fx.root.innerHTML,/2026-11-20T23:59:59\+08:00/);
  assert.match(source,/Date\.parse\(cutoff\)/);
  assert.match(source,/targetColumn/);
});

test('preview preserves reviewed sample key, clock and target for the subsequent materialization',async()=>{
  const fx=fixture();await fx.window.TimePilotDataFoundation.render(fx.context,'p1');
  await click(fx.window,'inspect');await review(fx);await click(fx.window,'freeze-bundle');
  const form=mockForm('tp-df-task',{anchor_alias:'a1',anchor_id:'device_id',
    decision_at:'known_at',target_column:'target',
    training_cutoff:'2026-11-20T23:59:59+08:00',confirm:true});
  form.querySelectorAll=selector=>selector==='[data-df-x]:checked' ? [
    {dataset:{dfX:'0'}}] : [];
  await fx.window.TimePilotDataFoundation.submit({target:form,preventDefault(){},
    submitter:{value:'preview',disabled:false}});
  assert.match(fx.root.innerHTML,/<option value="device_id" selected>device_id<\/option>/);
  assert.match(fx.root.innerHTML,/<option value="known_at" selected>known_at<\/option>/);
  assert.match(fx.root.innerHTML,/2026-11-20T23:59:59\+08:00/);
  const call=fx.calls.find(x=>x.url.endsWith('/task-views/preview'));
  assert.ok(call);
  assert.equal(JSON.parse(call.opts.body).anchor_id,'device_id');
  assert.equal(JSON.parse(call.opts.body).decision_at,'known_at');
});
