import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source=fs.readFileSync(new URL('../../../src/timepilot/static/data-foundation-ui.js',import.meta.url),'utf8');
const dataAsset=id=>({kind:'generic_table',asset_id:id,version_id:'v1',name:id+' data',missing:false});
const columns=['row_id','join_key','value','result'];
const form=(id,values,selected=[])=>({
  id, elements:Object.fromEntries(Object.entries(values).map(([key,value])=>[key,{value,checked:value===true}])),
  querySelector(q){
    if(q.startsWith('[data-df-semantic='))return {value:'measurement'};
    if(q==='[type=submit]')return {disabled:false};
    return null;
  },
  querySelectorAll(q){
    if(q==='[data-df-x]:checked')return selected.map(i=>({dataset:{dfX:String(i)}}));
    if(q==='[data-df-model-x]:checked')return selected.map(i=>({value:i}));
    return [];
  }
});
function setup(options={}){
  const root={isConnected:true,innerHTML:'',selected:'alpha|v1',querySelector(q){
    if(q==='#tp-df-asset')return {value:root.selected};
    if(q==='#tp-df-message')return {textContent:'',className:''};
    return null;
  }};
  const calls=[];
  const context={root,toast(){},req:async(url,opts={})=>{
    calls.push({url,opts});
    if(url.endsWith('/data-catalog'))return {assets:[dataAsset('alpha'),dataAsset('beta')]};
    if(url.endsWith('/inspect'))return {asset_id:url.includes('alpha')?'alpha':'beta',version_id:'v1',row_count:120,
      suggestions:{raw_columns:columns,fields:columns.map(name=>({name,physical_type:name==='value'||name==='result'?'float':'text'})),
        shapes:{proposals:[{shape:'table',confidence:'high'}],time_candidates:[],entity_candidates:[]}}};
    if(url.endsWith('/semantics'))return {semantic_sha256:'a'.repeat(64),checked_rows:120};
    if(url.endsWith('/workflow-draft'))return opts.method==='POST'?{revision:calls.length,status:'saved'}:{status:'none'};
    if(url.endsWith('/relations/preview'))return {status:'ready',checked_source_rows:240,relations:[]};
    if(url.endsWith('/bundles'))return {bundle_id:'b'.repeat(24),assets:2,relations:0};
    if(url.endsWith('/task-views/preview'))return {row_count:120,columns:['sample_id','value','result'],sample_rows:[],issues:{}};
    if(url.endsWith('/task-views/materialize'))return {view_id:'v'.repeat(24),row_count:120};
    if(url.endsWith('/model-task/preview'))return {anchor_kind:'row_independent',row_count:120,numeric_features:['f1'],
      repeated_entity_groups:!!options.repeated,group_key_confirmed:!!options.repeated,
      recommendation:{task_kind:'tabular_regression',validation_kind:options.repeated?'group_kfold':'kfold',numeric_features:['f1']}};
    if(url.endsWith('/model-task'))return {model_task_id:'model_1',status:'ready',preflight:{ready:true},
      run:{run_id:'run1',effective_state:'succeeded',result:{primary_metric:'mae',best_observed_model:'linear',
        summary:{baseline:{mae:0.7},linear:{mae:0.4},forest:{mae:0.5}}}}};
    throw Error('Unknown route: '+url);
  }};
  const window={};vm.runInNewContext(source,{window,document:{},URL,Date,encodeURIComponent,console});
  return {root,context,window,calls};
}
const click=(fx,action)=>fx.window.TimePilotDataFoundation.click({target:{closest(){return {dataset:{df:action},disabled:false}}},preventDefault(){}});
const submit=(fx,f,operation)=>fx.window.TimePilotDataFoundation.submit({target:f,preventDefault(){},submitter:{disabled:false,value:operation}});
async function review(fx){
  await click(fx,'inspect');
  await submit(fx,form('tp-df-semantic',{
    shape:'table',grain:'one batch',entity_namespace:'',primary_key:'row_id',entity_key:'',time_zone:'',
    event_time:'',known_at:'',label_mature_at:'',valid_from:'',valid_to:'',
    review_note:'Raw values were collected before the final inspection result.',confirmed:true
  }),'preview');
}
async function publishStatic(fx){
  await click(fx,'freeze-bundle');
  assert.match(fx.root.innerHTML,/独立样本（每行一条）/);
  assert.doesNotMatch(fx.root.innerHTML,/name="training_cutoff"/);
  assert.doesNotMatch(fx.root.innerHTML,/name="decision_at"/);
  await submit(fx,form('tp-df-task',{anchor_alias:'a1',anchor_kind:'row_independent',anchor_id:'row_id',
    target_column:'result',availability_review:'All measured features predate final inspection.',
    confirm:true,history_column:'',category_column:'',compile_backend:'python'},[0]),'publish');
}

test('row-independent samples compile without invented time columns and offer only compatible validation',async()=>{
  const fx=setup();await fx.window.TimePilotDataFoundation.render(fx.context,'project');await review(fx);await publishStatic(fx);
  const req=fx.calls.find(x=>x.url.endsWith('/task-views/materialize'));
  assert.ok(req,'TaskView materialization was requested');
  const body=JSON.parse(req.opts.body);
  assert.equal(body.anchor_kind,'row_independent');
  assert.equal(body.decision_at,null);
  assert.equal(body.training_cutoff,null);
  assert.equal(body.compile_backend,'python');
  assert.match(fx.root.innerHTML,/独立样本 K 折/);
  assert.doesNotMatch(fx.root.innerHTML,/按时间前向留出/);
});

test('edited join keys appear in quality preflight and invalidate prior audit evidence',async()=>{
  const fx=setup();await fx.window.TimePilotDataFoundation.render(fx.context,'project');
  await review(fx);fx.root.selected='beta|v1';await review(fx);
  await click(fx,'add-relation');
  assert.match(fx.root.innerHTML,/data-df-rel-field="right_key"/);
  const change={target:{dataset:{dfRel:'0',dfRelField:'right_key'},value:'join_key',matches:s=>s==='[data-df-rel-field]'}};
  assert.equal(fx.window.TimePilotDataFoundation.change(change),true);
  await click(fx,'audit-relations');
  const requests=fx.calls.filter(x=>x.url.endsWith('/relations/preview'));
  assert.equal(requests.length,1);
  assert.equal(JSON.parse(requests[0].opts.body).relations[0].right_key,'join_key');
});

test('prediction result is rendered before advanced configuration and approvals are explicit',async()=>{
  const fx=setup();await fx.window.TimePilotDataFoundation.render(fx.context,'project');await review(fx);await publishStatic(fx);
  await submit(fx,form('tp-df-model',{name:'batch pass',task_kind:'tabular_regression',validation_kind:'kfold',folds:'3',
    positive_values:'',negative_values:'',confirm_target:true,confirm_availability:true,confirm_split:true,queue_after_approval:true},['f1']),'preview');
  const content=fx.root.innerHTML;
  assert.ok(content.indexOf('class="tp-df-result"')>=0,'result pane is displayed');
  assert.ok(content.indexOf('class="tp-df-result"')<content.indexOf('class="tp-df-model-config"'),'result is above the setup form');
  assert.match(content,/0\.4000/);
  assert.match(content,/查看实验记录/);
  assert.equal(JSON.parse(fx.calls.find(x=>x.url.endsWith('/model-task')).opts.body).confirm_availability,true);
});


test('repeated entities expose only group-isolated validation in quick modeling',async()=>{
  const fx=setup({repeated:true});await fx.window.TimePilotDataFoundation.render(fx.context,'project');
  await review(fx);await publishStatic(fx);
  assert.match(fx.root.innerHTML,/group_kfold/);
  assert.match(fx.root.innerHTML,/同设备不可跨折/);
  assert.doesNotMatch(fx.root.innerHTML,/<option value="kfold"/);
  assert.doesNotMatch(fx.root.innerHTML,/<option value="stratified_kfold"/);
});
