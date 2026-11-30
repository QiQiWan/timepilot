import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const src=fs.readFileSync(new URL('../../../src/timepilot/static/system-logs-ui.js',import.meta.url),'utf8');
function setup(){
  const elements={};const pending=[];
  const host={innerHTML:'',isConnected:true,addEventListener(_t,f){this.listener=f;},removeEventListener(){},querySelector(id){return elements[id]??(elements[id]={innerHTML:'',value:''});}};
  const window={};vm.runInNewContext(src,{window,document:{},URLSearchParams,Number,Object,Promise});
  const req=path=>path.startsWith('/system/logs')?Promise.resolve({items:[],matched:0}):new Promise(resolve=>pending.push(resolve));
  return {api:window.TimePilotSystemLogs,ctx:{root:host,req},host,elements,pending};
}
const report=(cpu,queued)=>({deployment:'external',online_count:0,required_count:5,roles:{},queues:{df_partition_forecasts:{available:true,counts:{queued}}},resources:{process:{cpu_percent:cpu,cpu_interval_seconds:1,rss_bytes:1048576,threads:2},host_memory:{available_bytes:1073741824},data_volume:{free_bytes:1073741824},as_of:'2025-01-01'}});
test('resource snapshot shows explicit scope, no fabricated zero for first sample',async()=>{
  const p=setup();const render=p.api.render(p.ctx);p.pending.shift()(report(null,3));await render;
  const text=p.elements['#tp-worker-rows'].innerHTML;
  assert.match(text,/等待有效采样/);assert.match(text,/RSS 1.0 MiB/);assert.match(text,/冻结预测：queued 3/);assert.match(text,/外部Worker资源未计入API进程/);
});
test('older worker response cannot overwrite newer refresh',async()=>{
  const p=setup();const initial=p.api.render(p.ctx);
  const newer=p.host.listener({target:{closest:()=>({dataset:{log:'refresh'}})}});
  assert.equal(p.pending.length,2);p.pending[1](report(25,7));await newer;p.pending[0](report(1,2));await initial;
  const text=p.elements['#tp-worker-rows'].innerHTML;
  assert.match(text,/CPU 25%/);assert.match(text,/queued 7/);assert.doesNotMatch(text,/queued 2/);
});
