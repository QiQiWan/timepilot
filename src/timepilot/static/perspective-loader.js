/* TimePilot v0.37.1: one canonical ESM identity per browser document.
 * NEVER add a cache-busting query to perspective-entry.js: it executes customElements.define().
 * A rebuilt native bundle requires a full browser refresh, not a second import.
 */
(() => {
  'use strict';
  let digest=null, loading=null, cssDigest=null;
  const ENTRY='/assets/native-bi/perspective-entry.js';
  const SHA=/^[0-9a-f]{64}$/;
  const REQUIRED=['mountPerspectiveRemote','mountFeatureComparison','disposePerspective'];
  async function load(){
    const response=await fetch('/assets/native-bi/perspective-build.json',{cache:'no-store'});
    if(!response.ok)throw new Error('Perspective 构建清单不可用 (HTTP '+response.status+')。请检查原生 BI 构建。');
    const manifest=await response.json();
    const sha=manifest?.files?.['perspective-entry.js']?.sha256;
    if(typeof sha!=='string'||!SHA.test(sha))throw new Error('Perspective 构建 SHA256 缺失，请重新构建。');
    if(digest&&digest!==sha)throw new Error('Perspective 资源已更新。请刷新整个页面后再打开 BI，避免重复注册组件。');
    if(!digest)digest=sha;
    if(!loading){
      loading=import(ENTRY).then(mod=>{
        const absent=REQUIRED.filter(key=>typeof mod[key]!=='function');
        if(absent.length)throw new Error('Perspective 构建缺少导出：'+absent.join(', ')+'；请重新执行原生 BI 构建。');
        return mod;
      }).catch(error=>{loading=null;digest=null;throw error;});
    }
    const mod=await loading;
    if(cssDigest!==sha){
      let css=document.querySelector('[data-perspective-css]');
      if(!css){css=document.createElement('link');css.rel='stylesheet';css.dataset.perspectiveCss='1';document.head.appendChild(css);}
      css.href='/assets/native-bi/perspective-entry.css?v='+sha.slice(0,16);
      cssDigest=sha;
    }
    return mod;
  }
  // Reserve at user intent time, before network/Arrow awaits. Only the scoped
  // owner may mount, mutate or retire the shared native workspace.
  let desired=null,active=null,pageEpoch=0;
  const route=()=>typeof location==='undefined'?'':location.pathname+location.search;
  function capturePage(){const epoch=pageEpoch,path=route();return ()=>pageEpoch===epoch&&route()===path;}
  const stale=()=>{const e=new Error('Perspective 页面或请求已失效');e.name='StaleWorkspaceError';return e;};
  function claim(host,valid=()=>true){
    if(!host||host.isConnected===false||!valid())throw stale();
    const page=capturePage(),token={host,raw:null};desired=token;
    const current=()=>desired===token&&host.isConnected!==false&&page()&&valid();
    const check=()=>{if(!current())throw stale();};
    const releaseOwned=async()=>{
      if(active!==token)return;
      active=null;
      token.raw?.setPerspectiveChangeListener?.(null);
      await token.raw?.disposePerspective();
    };
    const dispose=async()=>{if(desired===token)desired=null;await releaseOwned();};
    token.dispose=dispose;
    const canClearHost=()=>!(active&&active!==token&&active.host===host)&&!(desired&&desired!==token&&desired.host===host);
    const scopedLoad=async()=>{
      check();let raw;try{raw=await load();}catch(error){check();throw error;}check();token.raw=raw;
      const scoped={};
      for(const name of Object.keys(raw)){
        if(typeof raw[name]!=='function')continue;
        const invoke=(...args)=>{check();if(active!==token)throw stale();return raw[name](...args);};
        scoped[name]=name==='setPerspectiveChangeListener'?invoke:async(...args)=>invoke(...args);
      }
      async function mount(name,container,args){
        check();if(container!==host)throw stale();
        active=token;raw.setPerspectiveChangeListener?.(null);
        try{const result=await raw[name](host,...args);check();return result;}
        catch(error){if(active===token&&!(error?.sourceRetained===true&&current())){try{await releaseOwned();}catch{} }check();throw error;}
      }
      scoped.mountPerspective=(container,bytes)=>mount('mountPerspective',container,[bytes,{ownerCheck:check}]);
      scoped.mountPerspectiveRemote=(container,url,options={})=>mount('mountPerspectiveRemote',container,[url,{...options,ownerCheck:check}]);
      scoped.mountFeatureComparison=(container,url,workspace)=>mount('mountFeatureComparison',container,[url,workspace,{ownerCheck:check}]);
      scoped.disposePerspective=dispose;
      scoped.isCurrent=current;scoped.canClearHost=canClearHost;
      return Object.freeze(scoped);
    };
    return Object.freeze({load:scopedLoad,dispose,isCurrent:current,canClearHost});
  }
  async function retireAll(){
    pageEpoch++;desired=null;const old=active;active=null;
    if(old){old.raw?.setPerspectiveChangeListener?.(null);await old.raw?.disposePerspective();}
  }
  // Modal replacement and other DOM-only transitions do not necessarily call
  // the router. Retire a disconnected owner without touching a newer lease.
  if(typeof MutationObserver!=='undefined'&&document.documentElement){
    new MutationObserver(()=>{const owner=active;if(owner&&owner.host.isConnected===false)void owner.dispose().catch(()=>{});})
      .observe(document.documentElement,{childList:true,subtree:true});
  }
  window.TimePilotPerspectiveLoader=Object.freeze({load,claim,retireAll,capturePage,getState:()=>({digest,loaded:!!loading,cssDigest})});
})();
