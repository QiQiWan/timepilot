import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {createWorkspaceLifecycle} from '../src/workspace-lifecycle.mjs';
const code=fs.readFileSync(new URL('../../../src/timepilot/static/perspective-loader.js',import.meta.url),'utf8').replace('import(ENTRY)','mockImport(ENTRY)');
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b});return {promise,resolve,reject};};
const tick=()=>new Promise(resolve=>setImmediate(resolve));
function harness(){
  let active=null,opens=0,releases=0,fetchWait=null,mountWait=null,fail=false,partial=false,observer=null;
  const lifecycle=createWorkspaceLifecycle(async()=>{if(active){releases++;active=null;}});
  const events=[];
  const raw={
    mountPerspective(host,bytes,opts={}){return lifecycle.replace(async check=>{
      const guard=()=>{check();opts.ownerCheck?.();};guard();
      if(mountWait){const p=mountWait;mountWait=null;await p;guard();}
      active=host;opens++;events.push(['mount',host.name,bytes]);
      if(fail){fail=false;throw Error('physical mount failed');}
      return host;
    });},
    mountPerspectiveRemote(host,url,opts){return raw.mountPerspective(host,url,opts);},
    async mountFeatureComparison(host,url,_workspace,opts){const result=await raw.mountPerspective(host,url,opts);if(partial){partial=false;const e=Error('feature panel failed; source retained');e.sourceRetained=true;throw e;}return result;},
    disposePerspective(){return lifecycle.clear();},
    savePerspectiveState(){return lifecycle.use(()=>active.name);},
    setPerspectiveChangeListener(){},
  };
  const location={pathname:'/project/a',search:''},window={};
  const document={documentElement:{},querySelector:()=>null,createElement:()=>({dataset:{}}),head:{appendChild(){}}};
  vm.runInNewContext(code,{window,document,location,MutationObserver:class{constructor(cb){observer=cb;}observe(){}},fetch:async()=>{if(fetchWait){const p=fetchWait;fetchWait=null;await p;}return {ok:true,json:async()=>({files:{'perspective-entry.js':{sha256:'a'.repeat(64)}}})};},mockImport:async()=>raw});
  return {loader:window.TimePilotPerspectiveLoader,location,events,get active(){return active;},get opens(){return opens;},get releases(){return releases;},holdFetch(p){fetchWait=p},holdMount(p){mountWait=p},fail(){fail=true},partial(){partial=true},observe(){observer();}};
}
const host=name=>({name,isConnected:true});
test('slow manifest request cannot mount after a different workbench owns the singleton',async()=>{
 const h=harness(),a=host('features'),b=host('prediction'),gate=deferred();h.holdFetch(gate.promise);
 const old=h.loader.claim(a),pending=old.load(),stale=assert.rejects(pending,{name:'StaleWorkspaceError'});
 const next=h.loader.claim(b),m=await next.load();await m.mountPerspectiveRemote(b,'next');gate.resolve();await stale;
 assert.equal(h.active,b);assert.equal(h.opens,1);await old.dispose();assert.equal(h.active,b);
});
test('old disposal and saved-state action cannot touch a newer active owner',async()=>{
 const h=harness(),a=host('project'),b=host('result');const x=h.loader.claim(a),xm=await x.load();await xm.mountPerspectiveRemote(a,'a');
 const y=h.loader.claim(b),ym=await y.load();await ym.mountPerspective(b,'b');await xm.disposePerspective();
 await assert.rejects(xm.savePerspectiveState(),{name:'StaleWorkspaceError'});assert.equal(await ym.savePerspectiveState(),'result');assert.equal(h.releases,1);
});
test('old queued mount stops when a newer claim arrives before native mount completes',async()=>{
 const h=harness(),a=host('asset'),b=host('model'),gate=deferred();h.holdMount(gate.promise);
 const x=h.loader.claim(a),xm=await x.load();const p=xm.mountPerspectiveRemote(a,'old');const stale=assert.rejects(p,{name:'StaleWorkspaceError'});await tick();
 const y=h.loader.claim(b),ym=await y.load();const q=ym.mountPerspectiveRemote(b,'new');gate.resolve();await Promise.all([stale,q]);await xm.disposePerspective();assert.equal(h.active,b);assert.equal(h.opens,1);
});
test('route identity and render epoch invalidate a pending lease before DOM removal',async()=>{
 const h=harness(),a=host('project'),x=h.loader.claim(a),xm=await x.load(),page=h.loader.capturePage();h.location.search='?version=next';
 assert.equal(page(),false);await assert.rejects(xm.mountPerspective(a,'old'),{name:'StaleWorkspaceError'});
 const y=h.loader.claim(a),ym=await y.load();await ym.mountPerspective(a,'new');const nextPage=h.loader.capturePage();await h.loader.retireAll();assert.equal(nextPage(),false);assert.equal(h.active,null);
});
test('same host replacement prevents stale cleanup from clearing newer DOM',async()=>{
 const h=harness(),a=host('shared'),x=h.loader.claim(a),xm=await x.load();await xm.mountPerspective(a,'old');const y=h.loader.claim(a),ym=await y.load();await ym.mountPerspective(a,'new');
 assert.equal(x.canClearHost(),false);await x.dispose();assert.equal(h.active,a);assert.equal(y.canClearHost(),true);
});
test('detached modal releases its resources, but only its own resources',async()=>{
 const h=harness(),a=host('modal'),x=h.loader.claim(a),xm=await x.load();await xm.mountPerspective(a,'a');a.isConnected=false;h.observe();await tick();assert.equal(h.active,null);assert.equal(h.releases,1);
});
test('real mount failures remain visible and partial resources are retired',async()=>{
 const h=harness(),a=host('features'),x=h.loader.claim(a),xm=await x.load();h.fail();await assert.rejects(xm.mountPerspective(a,'bad'),/physical mount failed/);assert.equal(h.active,null);assert.equal(x.isCurrent(),true);assert.equal(h.releases,1);
});
test('30 alternating workspace mounts release exactly 30 simulated resources',async()=>{
 const h=harness();for(let i=0;i<30;i++){const a=host(['native','project','asset','feature','model','result'][i%6]);const x=h.loader.claim(a),m=await x.load();await m.mountPerspective(a,i);assert.equal(h.active,a);}
 await h.loader.retireAll();assert.equal(h.opens,30);assert.equal(h.releases,30);
});
test('all six application BI modules use scoped ownership instead of raw module import',()=>{
 for(const name of ['native-bi','project-bi-ui','data-assets-ui','feature-perspective-bridge','modeling-ui','result-workbench-ui']){
  const source=fs.readFileSync(new URL('../../../src/timepilot/static/'+name+'.js',import.meta.url),'utf8');assert.match(source,/TimePilotPerspectiveLoader\.claim\(/,name);assert.doesNotMatch(source,/TimePilotPerspectiveLoader\.load\(/,name);
 }
});

test('feature panel failure retains the valid source viewer until its owner is retired',async()=>{
 const h=harness(),a=host('source'),b=host('prediction'),x=h.loader.claim(a),xm=await x.load();h.partial();
 await assert.rejects(xm.mountFeatureComparison(a,'source',null),/source retained/);assert.equal(h.active,a);assert.equal(x.isCurrent(),true);
 const y=h.loader.claim(b),ym=await y.load();await ym.mountPerspective(b,'new');await x.dispose();assert.equal(h.active,b);assert.equal(h.releases,1);
});
