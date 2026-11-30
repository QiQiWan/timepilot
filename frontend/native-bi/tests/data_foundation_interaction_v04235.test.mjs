import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const resultCode=fs.readFileSync(new URL('../../../src/timepilot/static/result-workbench-ui.js',import.meta.url),'utf8');
const foundationCode=fs.readFileSync(new URL('../../../src/timepilot/static/data-foundation-ui.js',import.meta.url),'utf8');
const turn=()=>new Promise(resolve=>setImmediate(resolve));
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b});return {promise,resolve,reject};};
function host(){return {isConnected:true,style:{},clears:0,replaceChildren(){this.clears++;}};}
function resultRuntime(mod){const window={TimePilotPerspectiveLoader:{load:async()=>mod,claim(_host,valid){return {load:async()=>mod,isCurrent:valid,canClearHost:()=>true};}}};vm.runInNewContext(resultCode,{window,AbortController,setTimeout,clearTimeout,Promise});return window.TimePilotResultWorkbench;}
test('native trend cancellation happens immediately, before queued cleanup',async()=>{
 const oldHost=host(),newHost=host();const events=[];const rt=resultRuntime({mountPerspective:async(el)=>events.push(el),disposePerspective:async()=>events.push('dispose')});let signal;
 const first=rt.mountTrendNative(oldHost,s=>{signal=s;return new Promise((_,reject)=>s.addEventListener('abort',()=>reject(Error('cancelled')),{once:true}));});
 await turn();assert.equal(signal.aborted,false);
 const second=rt.mountTrendNative(newHost,async()=>new ArrayBuffer(1));assert.equal(signal.aborted,true);
 await Promise.all([first,second]);assert.deepEqual(events,[newHost]);assert.equal(oldHost.clears,1);await rt.dispose();assert.deepEqual(events,[newHost,'dispose']);
});
test('native trend disposal serializes mount completion and releases exactly once',async()=>{
 const a=host(),b=host(),pending=deferred(),events=[];const rt=resultRuntime({mountPerspective:async(el)=>{events.push(el===a?'mount-a':'mount-b');if(el===a)await pending.promise;},disposePerspective:async()=>events.push('dispose')});
 const first=rt.mountTrendNative(a,async()=>new ArrayBuffer(1));await turn();
 const second=rt.mountTrendNative(b,async()=>new ArrayBuffer(1));await turn();assert.deepEqual(events,['mount-a']);pending.resolve();await Promise.all([first,second]);assert.deepEqual(events,['mount-a','dispose','mount-b']);await rt.dispose();assert.deepEqual(events,['mount-a','dispose','mount-b','dispose']);
});
test('native trend actual loading errors remain visible and release resources',async()=>{
 const rt=resultRuntime({mountPerspective:async()=>{throw Error('native mount failed');},disposePerspective:async()=>{}});const a=host();await assert.rejects(rt.mountTrendNative(a,async()=>new ArrayBuffer(1)),/native mount failed/);assert.equal(a.clears,1);
});
function foundationRuntime(){
 // Expose private functions only in this test VM; application exports unchanged.
 const code=foundationCode.replace('window.TimePilotDataFoundation={','window.__test={loadTrend,setContext:(c,p)=>{ctx=c;pid=p;},navigate:()=>{trendContext++;}};window.TimePilotDataFoundation={');
 const window={};vm.runInNewContext(code,{window,URLSearchParams,Promise});return {...window.__test,change:window.TimePilotDataFoundation.change};
}
function trendForm(){const out={isConnected:true,textContent:'',innerHTML:''};const values={entity:'',start:'',end:'',axis:'target',bucket:'month',aggregation:'mean'};const form={isConnected:true,querySelector(s){if(s==='[data-trend-output]')return out;const key=s.match(/trend-([^\"]+)/)?.[1];return {value:values[key]};}};const button={dataset:{sha:'asset'},closest:()=>form};return {out,values,form,button};}
const response=label=>({manifest_sha256:'asset',trend_sha256:'trend-'+label,aggregation:'mean',summary:{rows:1,matched:0,mae:null,rmse:null,wape:null},missing_clock_rows:0,items:[]});
test('slow trend response cannot overwrite a newer filter request',async()=>{
 const rt=foundationRuntime(),a=deferred(),b=deferred();let calls=0;rt.setContext({req:()=>++calls===1?a.promise:b.promise},'p');const {out,values,button}=trendForm();
 const first=rt.loadTrend(button,'/asset');await turn();values.entity='new';const second=rt.loadTrend(button,'/asset');await turn();b.resolve(response('new'));await second;assert.match(out.innerHTML,/trend-new/);a.resolve(response('old'));await first;assert.match(out.innerHTML,/trend-new/);assert.doesNotMatch(out.innerHTML,/trend-old/);
});
test('navigation invalidates a pending trend even if its form stays attached',async()=>{
 const rt=foundationRuntime(),a=deferred();rt.setContext({req:()=>a.promise},'p');const {out,button}=trendForm();const first=rt.loadTrend(button,'/asset');await turn();rt.navigate();a.resolve(response('old'));await first;assert.equal(out.innerHTML,'');
});
