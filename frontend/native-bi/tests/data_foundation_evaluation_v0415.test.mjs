import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const code=fs.readFileSync(new URL('../../../src/timepilot/static/data-foundation-ui.js',import.meta.url),'utf8');
const sid='b'.repeat(32);
const view='c'.repeat(24);
const bundle='d'.repeat(24);
const asset='e'.repeat(64);
const refs=[{binding:{alias:'orders',asset_id:'orders',version_id:'v1',semantic_sha256:asset},label:'Quality',semantic:{
  fields:[{source_column:'order_id',physical_type:'text'},
    {source_column:'target',physical_type:'number'},
    {source_column:'load',physical_type:'number'}],
  primary_key:['order_id'],event_time:'known_at'}}];
function makeBackend(failEvidence=false){
  const requests=[];
  const fetch=async (url,opts={})=>{
    requests.push({url,options:opts});
    if(url.endsWith('/data-catalog'))return {assets:[]};
    if(url.endsWith('/workflow-draft'))return {status:'restored',reviewed:refs,
      relations:[],revision:0,bundle_id:bundle,view_id:view,stage:3,
      task:{anchor_alias:'orders',anchor_id:'order_id',target_column:'target',features:[]},model:null};
    if(url.endsWith('/bundles/'+bundle))return {bundle_id:bundle,assets:refs.map(x=>x.binding),relations:[]};
    if(url.endsWith('/task-views/'+view))return {view_id:view,bundle_id:bundle,row_count:96};
    if(url.endsWith('/model-task/preview'))return {numeric_features:['load'],recommendation:{task_kind:'tabular_regression',numeric_features:['load'],validation_kind:'temporal_holdout'}};
    if(url.endsWith('/model-task/latest'))return {model_task_id:'model',status:'approved',run:{
      run_id:'run',state:'succeeded',effective_state:'succeeded',primary_metric:'mae',
      summary:{baseline:{mae:1.3},linear:{mae:0.9},forest:{mae:1.0}}}};
    if(url.includes('/model-task/evaluation?')){
      if(failEvidence)throw Error('Independent evidence integrity failure');
      const offset=Number(new URL(url,'http://local').searchParams.get('offset')||0);
      return {status:'verified',view_id:view,fold_count:1,paired_validation_rows:32,unique_sample_count:32,
        primary_metric:'mae',paired_loss_name:'absolute_error',source_sha256:asset,evaluation_sha256:'f'.repeat(64),
        cross_device_holdout:false,cross_month_holdout:false,slice_diagnostics:{month:[{value:'2026-01',validation_positions:32,improvement_vs_baseline:{linear:0.4,forest:0.3}}]},
        fold_comparisons:[{fold:1,train_rows:64,validation_rows:32,
          primary_metric:{baseline:1.3,linear:0.9,forest:1.0},
          paired_loss:{linear:{mean_loss_improvement_vs_baseline:0.4},forest:{mean_loss_improvement_vs_baseline:0.3}}}],
        samples:{offset,limit:12,total:20,items:[{sample_id:sid,fold:1,actual:3,
          predictions:{baseline:2,linear:3.1,forest:3.4},
          absolute_errors:{baseline:1,linear:0.1,forest:0.4}}],
          next_offset:offset?null:12}};
    }
    if(url.endsWith('/task-views/'+view+'?sample_id='+sid))return {
      sample_lineage:{sample_id:sid,source_rows:[{alias:'orders',source_row:1,source_sha256:asset}]}};
    throw Error('Unexpected URL: '+url);
  };
  return {fetch,requests};
}
function appFor(fetch){
  const root={isConnected:true,innerHTML:'',querySelector(id){return id==='#tp-df-message'?this.message:null;},
    message:{textContent:'',className:''}};
  const window={};vm.runInNewContext(code,{window,Date,URL,Promise,encodeURIComponent,console});
  return {root,app:window.TimePilotDataFoundation,ctx:{root,req:fetch,toast(){}}};
}
const click=(action,sampleId)=>({target:{closest(){return {dataset:{df:action,sampleId},disabled:false};}},preventDefault(){}});

test('read signed same-fold evidence, paginate samples, open true TaskView lineage',async()=>{
  const backend=makeBackend();const ui=appFor(backend.fetch);
  await ui.app.render(ui.ctx,'p');
  assert.match(ui.root.innerHTML,/同折实验对照与样本追溯/);
  assert.match(ui.root.innerHTML,/MAE 误差变化/);
  assert.match(ui.root.innerHTML,/0\.4000/);
  assert.match(ui.root.innerHTML,/按设备与月份查看误差变化/);
  assert.match(ui.root.innerHTML,/未执行跨设备留出/);
  assert.match(ui.root.innerHTML,new RegExp(sid));
  await ui.app.click(click('sample-lineage',sid));
  assert.match(ui.root.innerHTML,/关联原始记录 1 条/);
  assert.match(ui.root.innerHTML,/第 1 行/);
  await ui.app.click(click('next-evaluation'));
  assert.ok(backend.requests.some(x=>x.url.includes('offset=12&limit=12')));
  assert.match(ui.root.innerHTML,/当前 13–13 \/ 20 条/);
  assert.doesNotMatch(ui.root.innerHTML,/关联原始记录 1 条/);
});

test('failed comparison integrity never displays fake validation benefits',async()=>{
  const backend=makeBackend(true);const ui=appFor(backend.fetch);
  await ui.app.render(ui.ctx,'p');
  assert.match(ui.root.innerHTML,/对照证据未通过校验/);
  assert.match(ui.root.innerHTML,/Independent evidence integrity failure/);
  assert.doesNotMatch(ui.root.innerHTML,/同折实验对照与样本追溯/);
  await ui.app.click(click('refresh-model'));
  assert.match(ui.root.message.textContent,/评价证据校验失败/);
});
