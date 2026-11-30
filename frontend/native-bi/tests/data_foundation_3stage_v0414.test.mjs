import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const src=fs.readFileSync(new URL('../../../src/timepilot/static/data-foundation-ui.js',import.meta.url),'utf8');
function setup(backend){
  const root={isConnected:true,innerHTML:'',message:{textContent:'',className:''},querySelector(id){
    if(id==='#tp-df-message')return this.message;
    return null;
  }};
  const window={};vm.runInNewContext(src,{window,Date,URL,Promise,encodeURIComponent,console});
  return {root,app:window.TimePilotDataFoundation,ctx:{root,req:backend,toast(){}}};
}
function btn(which,step){return {target:{closest(){return {dataset:{df:which,step},disabled:false};}},preventDefault(){}};}
const ref=[{binding:{alias:'orders',asset_id:'orders',version_id:'v1',semantic_sha256:'a'.repeat(64)},label:'Shopfloor',semantic:{
  fields:[{source_column:'id',physical_type:'string'}, {source_column:'decision_at',physical_type:'datetime'},
    {source_column:'defect',physical_type:'integer'},{source_column:'load',physical_type:'float'}],
  primary_key:['id'],event_time:'decision_at',known_at:'known_at'}}];

test('signed stage three restores suggested classification without automatic approval',async()=>{
  let revision=2, stageWritten=null;
  const backend=async(url,opts={})=>{
    if(url.endsWith('/data-catalog'))return {assets:[]};
    if(url.endsWith('/workflow-draft')&&opts.method==='POST'){
      const record=JSON.parse(opts.body);assert.equal(record.expected_revision,revision);
      stageWritten=record;revision++;return {revision,status:'saved'};
    }
    if(url.endsWith('/workflow-draft'))return {status:'restored',reviewed:ref,relations:[],revision:2,
      bundle_id:'b'.repeat(24),view_id:'c'.repeat(24),stage:3,model:null,
      task:{anchor_alias:'orders',anchor_id:'id',decision_at:'decision_at',
        target_column:'defect',training_cutoff:'2026-11-20T00:00:00Z',features:[],confirmed:true}};
    if(url.endsWith('/bundles/'+'b'.repeat(24)))return {bundle_id:'b'.repeat(24),assets:ref.map(x=>x.binding),relations:[]};
    if(url.endsWith('/task-views/'+'c'.repeat(24)))return {view_id:'c'.repeat(24),bundle_id:'b'.repeat(24),row_count:100};
    if(url.endsWith('/model-task/latest'))return {model_task_id:'m001',status:'approved',run:{run_id:'r001',state:'succeeded',effective_state:'succeeded',
      primary_metric:'average_precision',best_observed_model:'linear',
      summary:{baseline:{average_precision:0.45},linear:{average_precision:0.67},forest:{average_precision:0.59}}}};
    if(url.endsWith('/model-task/preview'))return {numeric_features:['load','constant'],target_values:['0','1'],
      recommendation:{task_kind:'tabular_classification',numeric_features:['load'],
        positive_values:['1'],negative_values:['0'],reason:'Two classes',warnings:[],validation_kind:'temporal_holdout'},
      numeric_feature_profile:[{name:'load',missing_rate:0,constant:false},{name:'constant',missing_rate:0,constant:true}]};
    throw Error('unexpected URL '+url);
  };
  const ui=setup(backend);await ui.app.render(ui.ctx,'proj');
  assert.match(ui.root.innerHTML,/aria-label="快速建模三个阶段"/);
  assert.match(ui.root.innerHTML,/data-stage-pane="3" >/);
  assert.match(ui.root.innerHTML,/option value="tabular_classification" selected/);
  assert.match(ui.root.innerHTML,/value="load" checked/);
  assert.match(ui.root.innerHTML,/value="constant" > constant <small>常数列/);
  assert.match(ui.root.innerHTML,/name="positive_values" value="1"/);
  assert.match(ui.root.innerHTML,/name="confirm_target" required>/);
  assert.match(ui.root.innerHTML,/平均精确率/);
  assert.match(ui.root.innerHTML,/0\.6700/);
  assert.match(ui.root.innerHTML,/data-df="refresh-model"/);
  await ui.app.click(btn('refresh-model'));
  assert.match(ui.root.message.textContent,/模型状态已更新/);
  assert.match(ui.root.innerHTML,/name="confirm" type="checkbox" required>/);
  assert.doesNotMatch(ui.root.innerHTML,/name="queue_after_approval" checked/);
  await ui.app.click(btn('go-step','2'));
  assert.ok(stageWritten);assert.equal(stageWritten.stage,2);
  assert.equal(stageWritten.model,null);
  assert.match(ui.root.innerHTML,/data-stage-pane="2" >/);
  await ui.app.click(btn('go-step','3'));
  assert.equal(stageWritten.stage,3);
});

test('data-shape proposal defaults to a selected review suggestion, not automatic approval',async()=>{
  const backend=async url=>{
    if(url.endsWith('/data-catalog'))return {assets:[{asset_id:'x',version_id:'v1',kind:'generic_table',name:'Edges'}]};
    if(url.endsWith('/workflow-draft'))return {status:'empty',revision:0};
    if(url.endsWith('/inspect'))return {asset_id:'x',version_id:'v1',row_count:10,label:'Edges',suggestions:{
      raw_columns:['src','dst','record_id'],fields:[],shapes:{proposals:[{shape:'table',confidence:'high'},
        {shape:'edge',confidence:'review'}]}}};
    throw Error(url);
  };
  const ui=setup(backend);await ui.app.render(ui.ctx,'proj');
  // Fake select is only used by click-handler; the code retains explicit submit/confirmation.
  ui.root.querySelector=key=>key==='#tp-df-asset'?{value:'x|v1'}:{textContent:'',className:''};
  await ui.app.click(btn('inspect'));
  assert.match(ui.root.innerHTML,/option value="edge" selected/);
  assert.match(ui.root.innerHTML,/name="confirmed" type="checkbox" required/);
  assert.doesNotMatch(ui.root.innerHTML,/数据集合已冻结/);
});
