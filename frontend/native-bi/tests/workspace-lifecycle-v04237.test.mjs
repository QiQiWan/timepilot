import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {createWorkspaceLifecycle,boundedResource} from '../src/workspace-lifecycle.mjs';
import {createSeriesPreserver} from '../src/series-preservation.mjs';
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return {promise,resolve,reject};};

test('shared lifecycle performs 30 replacements with exactly one resource owner and balanced release',async()=>{
 let owner=null,opened=0,released=0;const lifecycle=createWorkspaceLifecycle(async()=>{if(owner!==null){owner=null;released++;}});
 for(let i=0;i<30;i++){
  await lifecycle.replace(async check=>{assert.equal(owner,null);check();owner=i;opened++;});
  await lifecycle.use(async()=>assert.equal(owner,i));
 }
 await lifecycle.clear();assert.equal(owner,null);assert.equal(opened,30);assert.equal(released,30);
});
test('slow old mount is retired before new mount; queued old chart never acts on new viewer',async()=>{
 const start=deferred(),events=[];let owner=null;const lifecycle=createWorkspaceLifecycle(async()=>{if(owner){events.push('release '+owner);owner=null;}});
 const old=lifecycle.replace(async check=>{owner='old';events.push('old');await start.promise;check();});const failed=assert.rejects(old,{name:'StaleWorkspaceError'});
 await tick();const oldChart=lifecycle.use(async()=>events.push('WRONG chart'));const chartRejected=assert.rejects(oldChart,{name:'StaleWorkspaceError'});
 const latest=lifecycle.replace(async()=>{assert.equal(owner,null);owner='new';events.push('new');});start.resolve();await Promise.all([failed,chartRejected,latest]);
 assert.deepEqual(events,['old','release old','new']);await lifecycle.clear();assert.equal(owner,null);
});
test('mount failure releases partially opened resource and next request recovers',async()=>{
 let owner=null;const lifecycle=createWorkspaceLifecycle(async()=>{owner=null;});
 await assert.rejects(lifecycle.replace(async()=>{owner='partial';throw Error('bad view');}),/bad view/);assert.equal(owner,null);
 await lifecycle.replace(async()=>{owner='next';});assert.equal(owner,'next');await lifecycle.clear();
});
test('timed-out creation releases exactly its own late object',async()=>{
 const pending=deferred(),retired=[];await assert.rejects(boundedResource(pending.promise,async()=>{throw Error('timeout');},'table',5,x=>retired.push(x)),/timeout/);
 pending.resolve('late-table');await tick();assert.deepEqual(retired,['late-table']);
 assert.equal(await boundedResource(Promise.resolve('current'),p=>p,'table',5,x=>retired.push(x)),'current');assert.deepEqual(retired,['late-table']);
});
test('series listener cannot issue a restore after its viewer has been retired',async()=>{
 let workspace={panels:{p:{table:'t',plugin:'Y Line',columns:['a','b']}}};let wait=null,calls=0;
 const viewer={addEventListener(){},removeEventListener(){},saveWorkspace(){return wait?wait.promise:Promise.resolve(structuredClone(workspace));},async restore(){calls++;},async save(){return {};}};
 const keeper=createSeriesPreserver(viewer,{a:'float',b:'float'});await keeper.initialize();wait=deferred();const pending=keeper.flush();keeper.dispose();wait.resolve({panels:{p:{table:'t',plugin:'Y Bar',columns:['a']}}});await pending;assert.equal(calls,0);
});
function uiRuntime(){
 const code=fs.readFileSync(new URL('../../../src/timepilot/static/native-bi.js',import.meta.url),'utf8').replace('window.TimePilotNativeBI={','window.__test={loadSample,loadServerQuery,displayArrow,loadVirtual,releaseWidget,set:()=>{current={asset_id:"A",row_count:10};selectedVersion="base";ctx={projectId:null};}};window.TimePilotNativeBI={');
 const requests=[],events=[];const slot={isConnected:true,dataset:{},innerHTML:''};
 const module={mountPerspective:async(_host,bytes)=>events.push('mount '+bytes),mountPerspectiveRemote:async()=>{},disposePerspective:async()=>events.push('release')};
 for(const k of ['getActiveTableName','setPerspectivePreset','configurePerspectiveDashboard','savePerspectiveState','restorePerspectiveState','applyAgentWorkspaceState','inspectPerspectiveCapabilities','setPerspectiveChangeListener','getPerspectiveSelectedSeries'])module[k]=()=>{};
 const window={TimePilotPerspectiveLoader:{load:async()=>module,claim(_host,valid){return {load:async()=>module,isCurrent:valid};}}};
 const context={window,document:{getElementById:id=>id==='tp-native-perspective'?slot:null},fetch:()=>{const d=deferred();requests.push(d);return d.promise;},console,location:{protocol:'http:',host:'localhost'}};
 vm.runInNewContext(code,context);window.__test.set();return {rt:window.__test,requests,events,module,slot};
}
const response=bytes=>({ok:true,headers:{get:()=> 'base'},arrayBuffer:async()=>bytes});
test('a late sample response cannot remount after a newer query',async()=>{
 const {rt,requests,events}=uiRuntime();const older=rt.loadSample();const newer=rt.loadServerQuery({version_id:'base'});
 requests[1].resolve(response('new'));await newer;requests[0].resolve(response('old'));await older;
 assert.deepEqual(events,['mount new']);
});
test('a stale completed mount cannot dispose a newer workspace',async()=>{
 const {rt,events,module}=uiRuntime();const slow=deferred();module.mountPerspective=async(_host,bytes)=>{events.push('mount '+bytes);if(bytes==='old')await slow.promise;};
 const older=rt.displayArrow('old',{kind:'sample',version_id:'base',limit:1});await tick();const newer=rt.displayArrow('new',{kind:'sample',version_id:'base',limit:1});await newer;slow.resolve();await older;
 assert.deepEqual(events,['mount old','mount new']);
});
