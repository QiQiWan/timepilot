/* FeatureLab: preserve one real Perspective Viewer and its workspace token. */
(() => {
  'use strict';
  const u=encodeURIComponent;
  let module=null,activeKey=null,ready=false,generation=0,viewerRevision=0;
  let workspaceSet=null,sourceSha=null,lastError=null,lastComparison=null;
  const wsUrl=(pid,aid,vid,artifact)=>{
    const base=`${location.protocol==='https:'?'wss':'ws'}://${location.host}/api/v1/native-bi/assets/${u(aid)}/versions/${u(vid)}`;
    return base+(artifact?`/feature-artifacts/${u(artifact)}/ws`:'/ws')+`?project_id=${u(pid)}`;
  };
  const status=(message)=>{const el=document.getElementById('tp-fl2-viewer-status');if(el)el.textContent=message;};
  async function dispose(){
    generation++;ready=false;activeKey=null;workspaceSet=null;sourceSha=null;lastComparison=null;
    const previous=module;module=null;
    if(previous){try{await previous.disposePerspective()}catch{}}
  }
  async function mount({pid,aid,vid='base',artifact=null,setId=null,sha=null,api}){
    const slot=document.getElementById('tp-fl2-perspective');
    if(!slot)throw Error('当前页面未建立 Perspective 显示容器');
    const key=[pid,aid,vid,artifact||'source'].join('|');
    if(ready&&module?.isCurrent()&&key===activeKey&&slot.querySelector('perspective-viewer'))return;
    const prevReady=ready,prevKey=activeKey;
    const previous=module;
    const priorTask=prevReady&&previous&&prevKey?.split('|').slice(0,3).join('|')===key.split('|').slice(0,3).join('|')
      ? (async()=>{try{return await previous.savePerspectiveState()}catch{return null}})():Promise.resolve(null);
    const g=++generation; ready=false;lastError=null;lastComparison=null;
    const lease=window.TimePilotPerspectiveLoader.claim(slot,()=>g===generation);
    status('正在加载原生 Perspective 工作区…');
    try {
      const prior=await priorTask;if(!lease.isCurrent())return;
      const loaded=await lease.load();if(!lease.isCurrent())return;
      module=loaded;
      const saved=setId?await api('/sets/'+u(setId)+'/viewer-state'):null;
      if(!lease.isCurrent())return;
      const wanted=saved?.status==='ready'&&saved.workspace?saved.workspace:prior;
      if(artifact){const comparison=await loaded.mountFeatureComparison(slot,wsUrl(pid,aid,vid,artifact),wanted);
        if(!lease.isCurrent())return;lastComparison=comparison;
        if(Number(lastComparison?.panel_count)<2)throw Error('正式特征面板未建立，无法确认源表与结果表同时显示');
      }
      else {
        await loaded.mountPerspectiveRemote(slot,wsUrl(pid,aid,vid));
        if(!lease.isCurrent())return;
        if(wanted)await loaded.restorePerspectiveState(wanted);
      }
      if(!lease.isCurrent())return;
      activeKey=key;ready=true;viewerRevision=saved?.viewer_revision||0;
      workspaceSet=setId;sourceSha=sha;
      status(artifact?'已加载完整源表与正式特征结果':'已加载固定版本原始数据');
    } catch(e){if(!lease.isCurrent()||e?.name==='StaleWorkspaceError')return;ready=false;lastError=e?.message||String(e||'未知错误');status('工作区加载失败：'+lastError);throw e;}
  }
  async function save(api){
    if(!ready||!module||!workspaceSet||!sourceSha)throw Error('先加载特征结果和特征集');
    const workspace=await module.savePerspectiveState();
    const result=await api('/sets/'+u(workspaceSet)+'/viewer-state',{
      method:'PATCH',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({workspace,expected_revision:viewerRevision,source_sha256:sourceSha})});
    viewerRevision=result.viewer_revision;status('图表布局已保存 · 修订 '+viewerRevision);
    return result;
  }
  async function captureReceipt(){
    if(!ready||!module||!lastComparison||!activeKey||!activeKey.split('|')[3])
      throw Error('请先在 Perspective 中成功加载原始表与特征结果');
    const workspace=await module.savePerspectiveState();
    const savedPanels=Object.keys(workspace?.panels||{}).length;
    const panelCount=Math.min(Number(lastComparison.panel_count)||0,savedPanels);
    const tables=Object.values(workspace?.panels||{}).map(panel=>panel.table);
    if(panelCount<2 || !tables.includes(lastComparison.source_table) ||
       !tables.includes(lastComparison.result_table) ||
       lastComparison.source_table===lastComparison.result_table)
       throw Error('未同时确认原始表和正式特征结果的真实绑定');
    return {viewer_version:'5.6.1',workspace,panel_count:panelCount};
  }
  window.TimePilotFeaturePerspective={mount,save,captureReceipt,dispose,
    getState:()=>({ready,activeKey,viewerRevision,sourceSha,lastError})};
})();
