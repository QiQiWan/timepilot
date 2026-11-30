import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source=fs.readFileSync(new URL('../../../src/timepilot/static/data-foundation-ui.js',import.meta.url),'utf8');
const mkFields=(defs)=>defs.map(([source_column,physical_type,semantic_type])=>({source_column,physical_type,semantic_type}));
const reviewed=[
 {binding:{alias:'orders',asset_id:'orders',version_id:'v1',semantic_sha256:'a'.repeat(64)},label:'工单',semantic:{
  fields:mkFields([['id','string','identifier'],['device_id','string','identifier'],['decision_at','datetime','time'],['target_at','datetime','time'],['known_at','datetime','time'],['y','float','label'],['load','float','measurement']]),
  entity_key:'device_id',event_time:'decision_at',known_at:'known_at',label_mature_at:'label_at',primary_key:['id']}},
 {binding:{alias:'edges',asset_id:'edges',version_id:'v1',semantic_sha256:'b'.repeat(64)},label:'设备关系',semantic:{
  fields:mkFields([['src','string','identifier'],['dst','string','identifier']]),edge_source:'src',edge_target:'dst'}},
 {binding:{alias:'events',asset_id:'events',version_id:'v1',semantic_sha256:'c'.repeat(64)},label:'停线事件',semantic:{
  fields:mkFields([['device_id','string','identifier']]),valid_from:'start',valid_to:'end'}},
 {binding:{alias:'weather',asset_id:'weather',version_id:'v1',semantic_sha256:'d'.repeat(64)},label:'天气预测',semantic:{
  fields:mkFields([['device_id','string','identifier'],['temp','float','measurement']])}}
];
const relations=[
 {name:'e_out',left_alias:'orders',right_alias:'edges',left_key:'device_id',right_key:'src',cardinality:'one_to_many_graph',temporal_join:'graph_snapshot',selected:true},
 {name:'events_window',left_alias:'orders',right_alias:'events',left_key:'device_id',right_key:'device_id',cardinality:'one_to_many_event_count',temporal_join:'lookback_event_count',selected:true},
 {name:'forecast',left_alias:'orders',right_alias:'weather',left_key:'device_id',right_key:'device_id',cardinality:'one_to_many_external',temporal_join:'asof_external',selected:true}
];

test('new user flow exposes graph, event interval and forecast target time; serializes reviewed operators',async()=>{
 let taskRequest=null;
 const root={isConnected:true,innerHTML:'',querySelector(q){return q==='#tp-df-message'?{textContent:'',className:''}:null;}};
 const req=async(url,opts={})=>{
  if(url.endsWith('/data-catalog'))return {assets:[]};
  if(url.endsWith('/workflow-draft'))return {status:'restored',revision:1,reviewed,relations,
    bundle_id:'b'.repeat(24),task:{anchor_alias:'orders',anchor_id:'id',decision_at:'decision_at',
    target_at:'target_at',target_column:'y',training_cutoff:'2026-01-20T00:00:00Z',confirmed:true,features:[]}};
  if(url.endsWith('/bundles/'+'b'.repeat(24)))return {bundle_id:'b'.repeat(24),assets:reviewed.map(x=>x.binding),relations};
  if(url.endsWith('/task-views/preview')){taskRequest=JSON.parse(opts.body);return {row_count:80,columns:[],sample_rows:[],issues:{}};}
  throw Error('Unexpected URL '+url);
 };
 const window={};vm.runInNewContext(source,{window,Date,URL,Promise,encodeURIComponent,console});
 await window.TimePilotDataFoundation.render({root,req,toast(){}},'a');
 assert.match(root.innerHTML,/有效下游节点数/);
 assert.match(root.innerHTML,/事件累计持续秒数/);
 assert.match(root.innerHTML,/目标时间 temp/);
 assert.match(root.innerHTML,/name="target_at"/);
 const form={id:'tp-df-task',elements:Object.fromEntries(Object.entries({
  anchor_alias:'orders',anchor_id:'id',decision_at:'decision_at',target_at:'target_at',target_column:'y',
  training_cutoff:'2026-01-20T00:00:00Z',compile_backend:'python',confirm:true
 }).map(([k,v])=>[k,{value:v,checked:v===true}])),
 querySelectorAll(selector){return selector==='[data-df-x]:checked'?[
  {dataset:{dfX:'1'}},{dataset:{dfX:'3'}},{dataset:{dfX:'4'}}]:[];}};
 await window.TimePilotDataFoundation.submit({target:form,preventDefault(){},submitter:{value:'preview',disabled:false}});
 assert.equal(taskRequest.target_at,'target_at');
 assert.deepEqual(Array.from(taskRequest.features.map(x=>x.operation)),[
  'graph_out_degree','event_active_count','event_interval_seconds']);
 assert.ok(root.innerHTML.includes('预览 80 条样本'));
});
