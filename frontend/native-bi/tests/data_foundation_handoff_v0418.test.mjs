import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source=fs.readFileSync(new URL('../../../src/timepilot/static/data-foundation-ui.js',import.meta.url),'utf8');
const projectSource=fs.readFileSync(new URL('../../../src/timepilot/static/project-ui.js',import.meta.url),'utf8');
const generic=(id,importId)=>({kind:'generic_table',asset_id:id,version_id:'v1',import_id:importId,name:id,missing:false});
const legacyId='si_'+'a'.repeat(32);
const series={kind:'forecast_series',asset_id:legacyId,version_id:'f'.repeat(24),name:'Existing monthly series',missing:false};
const legacyColumns=['series_id','entity_id','timestamp','available_at','target','statistical_scope'];
function setup(assets,search,options={}){
  const calls=[];
  const root={isConnected:true,innerHTML:'',selected:options.selected||'',querySelector(q){
    if(q==='#tp-df-asset')return {value:root.selected};
    if(q==='#tp-df-message')return {textContent:'',className:''};
    return null;
  }};
  const context={root,toast(){},req:async(url,opts={})=>{
    calls.push({url,opts});
    if(url.endsWith('/data-catalog'))return {assets};
    if(url.endsWith('/inspect'))return {
      asset_id:'series:'+legacyId,version_id:series.version_id,source_sha256:'a'.repeat(64),
      row_count:115,legacy_series:{publication_missing_rows:options.missing||0,model_view_row_limit_exceeded:!!options.overLimit,read_only:true},
      suggestions:{raw_columns:legacyColumns,fields:legacyColumns.map(name=>({name,physical_type:name==='target'?'number':'text'})),
        shapes:{proposals:[{shape:'table',confidence:'high'}],entity_candidates:[],time_candidates:[]}}};
    if(url.endsWith('/semantics'))return {semantic_sha256:'b'.repeat(64),checked_rows:115};
    if(url.endsWith('/workflow-draft'))return opts.method==='POST'?{revision:calls.length,status:'saved'}:{status:'none'};
    if(url.endsWith('/relations/preview'))return {status:'ready',relations:[]};
    if(url.endsWith('/bundles'))return {bundle_id:'c'.repeat(24),assets:1,relations:0};
    if(url.endsWith('/task-views/preview'))return {row_count:115,columns:['sample_id','past_target'],sample_rows:[],issues:{}};
    if(url.endsWith('/task-views/materialize'))return {view_id:'d'.repeat(24),row_count:115};
    if(url.endsWith('/model-task/preview'))return {anchor_kind:'temporal',numeric_features:['window_mean_1'],row_count:115,
      recommendation:{task_kind:'tabular_regression',validation_kind:'temporal_holdout',numeric_features:['window_mean_1']}};
    throw Error('Unexpected route '+url);
  }};
  const window={};
  vm.runInNewContext(source,{window,location:{search},URLSearchParams,URL,Date,encodeURIComponent,console});
  return {root,context,window,calls};
}
function form(id,values){
  return {id,elements:Object.fromEntries(Object.entries(values).map(([name,value])=>[name,{value,checked:value===true}])),
    querySelector(q){if(q.startsWith('[data-df-semantic=')){
      const index=Number(q.match(/\d+/)?.[0]);const column=legacyColumns[index];
      return {value:column==='target'?'label':column==='timestamp'||column==='available_at'?'time':'identifier'};
    }
    if(q==='[type=submit]')return {disabled:false};
    return null;},
    querySelectorAll(q){if(q==='[data-df-x]:checked')return [];return [];}};
}
async function click(fx,action){
  return fx.window.TimePilotDataFoundation.click({preventDefault(){},target:{closest(){return {dataset:{df:action},disabled:false}}}});
}
async function submit(fx,f,operation='preview'){
  return fx.window.TimePilotDataFoundation.submit({preventDefault(){},target:f,submitter:{value:operation,disabled:false}});
}

test('newly published one-table import is selected by trusted project catalog reference',async()=>{
  const fx=setup([generic('old','older'),generic('new_data','fresh')],'?import_id=fresh');
  await fx.window.TimePilotDataFoundation.render(fx.context,'p1');
  assert.match(fx.root.innerHTML,/已找到刚才发布的数据/);
  assert.match(fx.root.innerHTML,/<option value="new_data\|v1" selected>/);
  assert.doesNotMatch(fx.root.innerHTML,/<option value="old\|v1" selected>/);
  assert.ok(!fx.calls.some(c=>c.url.includes('/semantics')),'navigation does not review/approve any asset');
});

test('multiple-table import requires explicit selection; stale/unowned hint cannot select a source',async()=>{
  const all=[generic('a','batch'),generic('b','batch'),generic('old','old')];
  const multi=setup(all,'?import_id=batch');
  await multi.window.TimePilotDataFoundation.render(multi.context,'p1');
  assert.match(multi.root.innerHTML,/包含 2 个可用资产/);
  assert.doesNotMatch(multi.root.innerHTML,/<option value="a\|v1" selected>/);
  const absent=setup(all,'?asset_id=unowned&version_id=v1');
  await absent.window.TimePilotDataFoundation.render(absent.context,'p1');
  assert.match(absent.root.innerHTML,/未找到本次来源/);
  assert.doesNotMatch(absent.root.innerHTML,/value="a\|v1" selected/);
});

test('legacy series reuses signed version and offers strict historical target window; no approval on landing',async()=>{
  const fx=setup([series],'?asset_id='+legacyId+'&version_id='+series.version_id,
    {selected:'series:'+legacyId+'|'+series.version_id});
  await fx.window.TimePilotDataFoundation.render(fx.context,'p1');
  assert.match(fx.root.innerHTML,/\[时序\] Existing monthly series/);
  assert.match(fx.root.innerHTML,/value="series:si_/);
  await click(fx,'inspect');
  assert.match(fx.root.innerHTML,/原有时序数据直接使用已签名的原始版本/);
  assert.match(fx.root.innerHTML,/<option value="panel" selected>/);
  assert.match(fx.root.innerHTML,/<option value="available_at" selected>/);
  assert.equal(fx.calls.find(x=>x.url.endsWith('/inspect')).url.includes('series%3A'),true);
  await submit(fx,form('tp-df-semantic',{
    shape:'panel',grain:'one dated vehicle series row',primary_key:'',entity_key:'series_id',
    entity_namespace:'vehicle_market',time_zone:'UTC',event_time:'timestamp',
    known_at:'available_at',label_mature_at:'available_at',valid_from:'',valid_to:'',
    review_note:'Published time and series granularity checked'}));
  assert.match(fx.root.innerHTML,/已审核/);
  assert.equal(JSON.parse(fx.calls.find(x=>x.url.endsWith('/semantics')).opts.body).known_at,'available_at');
  await click(fx,'freeze-bundle');
  assert.match(fx.root.innerHTML,/name="history_column"/);
  assert.match(fx.root.innerHTML,/<option value="target" selected>/);
  await submit(fx,form('tp-df-task',{
    anchor_alias:'a1',anchor_kind:'temporal',target_column:'target',anchor_id:'series_id',
    decision_at:'timestamp',target_at:'',training_cutoff:'2026-01-01T00:00:00Z',
    history_column:'target',history_hours:'2160',category_column:'',category_values:'',
    compile_backend:'python',confirm:true
  }),'publish');
  const spec=JSON.parse(fx.calls.find(x=>x.url.endsWith('/task-views/materialize')).opts.body);
  assert.equal(spec.features.length,1);
  assert.equal(spec.features[0].operation,'history_mean');
  assert.equal(spec.features[0].column,'target');
  assert.equal(spec.features[0].lookback_seconds,2160*3600);
  assert.equal(spec.decision_at,'timestamp');
  assert.equal(spec.anchor_kind,'temporal');
  assert.ok(!fx.calls.some(x=>x.url.includes('/model-task')&&x.opts.method==='POST'),'landing never auto-starts training');
});

test('publication next action only appears after at least one successful item',()=>{
  assert.match(projectSource,/const canModel=batch\.succeeded>0/);
  assert.match(projectSource,/data-foundation\?import_id=/);
  assert.match(projectSource,/使用这些数据创建预测任务/);
  assert.doesNotMatch(projectSource,/data-foundation\?import_id=.*&confirm=true/);
});


test('large signed legacy history is explicitly disclosed and is never quietly truncated',async()=>{
  const fx=setup([series],'?asset_id='+legacyId+'&version_id='+series.version_id,{
    selected:'series:'+legacyId+'|'+series.version_id,overLimit:true
  });
  await fx.window.TimePilotDataFoundation.render(fx.context,'p1');
  await click(fx,'inspect');
  assert.match(fx.root.innerHTML,/超过当前统一任务视图 20,000 行上限/);
  assert.match(fx.root.innerHTML,/不会悄悄截断数据/);
});
