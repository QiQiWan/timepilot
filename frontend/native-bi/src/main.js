/** TimePilot Perspective 5.6.1: official native datagrid, pivot, chart and workspace.
 *  Online full-data mode uses Perspective's official DuckDB Virtual Server.
 *  Arrow local mode is explicitly a bounded preview/fallback.
 */
import perspective from '@perspective-dev/client';
import viewerModule from '@perspective-dev/viewer';
import '@perspective-dev/viewer-datagrid';
import '@perspective-dev/viewer-charts';
import '@perspective-dev/viewer/dist/css/themes.css';
import SERVER_WASM from '@perspective-dev/server/dist/wasm/perspective-server.wasm?url';
import VIEWER_WASM from '@perspective-dev/viewer/dist/wasm/perspective-viewer.wasm?url';
import {ROOT_TABLE, rebindWorkspaceBase} from './workspace-state.mjs';
import {gridConfig, presetConfig, loadNamedClient, analyticalChartConfig} from './viewer-contract.mjs';
import {openHostedTable} from './hosted-table.mjs';
import {releasePerspectiveResources} from './session-lifecycle.mjs';
import {createWorkspaceLifecycle,boundedResource} from './workspace-lifecycle.mjs';
import {compileAgentViewerState,ensureSameTable,mergeAgentPanelConfig} from './workspace-bridge.mjs';
import {observeViewer} from './viewer-events.mjs';
import {createSeriesPreserver} from './series-preservation.mjs';
import {withTrace, newTrace, explainConnectionFailure} from './connection-diagnostics.mjs';
import {predictionIdFromCell} from './prediction-selection.mjs';

let initialized, worker, viewer, table, socket, localTable = false, resizeObserver;
const lifecycle=createWorkspaceLifecycle(releaseWorkspace);
let changeListener=null,stopObserving=null,seriesKeeper=null;

// A WebSocket that never answers open_table(), or WASM that never initializes,
// must not leave the whole TimePilot page permanently in "loading" state.
function bounded(promise, label, ms = 15000) {
  let timer;
  return Promise.race([
    Promise.resolve(promise),
    new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error(`${label} 超过 ${ms / 1000} 秒未完成，请检查浏览器控制台、WebSocket 与 Perspective 运行状态`)), ms);
    }),
  ]).finally(() => clearTimeout(timer));
}

async function initialize() {
  if (!initialized) initialized = Promise.all([
    perspective.init_server(fetch(SERVER_WASM)),
    viewerModule.init_client(fetch(VIEWER_WASM)),
  ]);
  try {
    await bounded(initialized, "Perspective WASM 初始化", 15000);
  } catch (err) {
    // A transient initialization failure must not poison subsequent retries.
    initialized = null;
    throw err;
  }
}

async function attachViewer(container, client, tableRef, check, onCell = null) {
  check();
  container.replaceChildren();
  const elem = document.createElement('perspective-viewer');
  elem.setAttribute('theme', 'Pro Light');
  elem.style.cssText = 'display:block;width:100%;height:100%;min-height:0';
  container.appendChild(elem);
  if (typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(() => {
      if (typeof elem.notifyResize === 'function') Promise.resolve(elem.notifyResize()).catch(() => {});
    });
    resizeObserver.observe(container);
  }
  if(stopObserving){stopObserving();stopObserving=null;}
  if(changeListener)stopObserving=observeViewer(elem,changeListener);
  viewer = elem; // Retain it early so a failed mount is also correctly disposed.
  // Perspective v5: load the hosting Client, then choose a named Table via restore().
  // A Table-only load may render in compatibility mode but has no stable workspace
  // root, and restore({plugin}) without a table can leave the workspace blank.
  const step=async(promise,label,ms)=>{const value=await bounded(promise,label,ms);check();return value;};
  const bound=await loadNamedClient(elem, client, tableRef, step);
  check();
  seriesKeeper=createSeriesPreserver(elem,bound.schema,{onNotice:message=>{
    const status=document.getElementById('tp-bi-shell-status');if(status)status.textContent=message;
  }});
  await step(seriesKeeper.initialize(),'初始化工作区系列',8000);
  if (onCell) elem.addEventListener('perspective-click', async (event) => {
    const detail = event.detail || {};
    try {
      const workspace = await elem.saveWorkspace();
      if(viewer!==elem)return;
      const panel = workspace.panels?.[detail.panel] || Object.values(workspace.panels || {})[0];
      const rowId=predictionIdFromCell(detail,panel);
      if (rowId === null) return;
      const row=detail.row || {};
      const col=(detail.column_names || []).find(name => name !== '__tp_rowid' &&
        name !== 'prediction_row_id' && Object.prototype.hasOwnProperty.call(row,name));
      onCell({row_id:rowId,column:col || null,value:col ? row[col] : null});
    } catch { /* a chart or derived aggregation is not an editable cell */ }
  });
  return elem;
}

async function openLocal(container,arrowBuffer,check){
  await initialize();check();
  if(!worker)worker=await bounded(perspective.worker(),'Perspective 本地 Worker',12000);
  check();
  table=await boundedResource(worker.table(new Uint8Array(arrowBuffer),{name:ROOT_TABLE}),bounded,
    'Arrow 数据表创建',12000,t=>t.delete());
  localTable=true;check();
  return attachViewer(container,worker,table,check);
}
function ownedCheck(container,options,check){
  return ()=>{check();options.ownerCheck?.();if(container.isConnected===false){const e=new Error('Perspective 容器已移除');e.name='StaleWorkspaceError';throw e;}};
}
export function mountPerspective(container,arrowBuffer,options={}){
  const before=ownedCheck(container,options,()=>{});before();
  return lifecycle.replace(async check=>{const guard=ownedCheck(container,options,check);guard();return openLocal(container,arrowBuffer,guard);});
}
async function openRemote(container,url,options,check){
  await initialize();check();
  const trace=newTrace(),tracedUrl=withTrace(url,trace);
  try{
    socket=await boundedResource(perspective.websocket(tracedUrl),bounded,
      'Perspective WebSocket 握手',10000,s=>s.close());check();
  }catch(error){if(error.name==='StaleWorkspaceError')throw error;throw await explainConnectionFailure(trace,'WebSocket 握手',error);}
  try{
    const opened=await openHostedTable(socket,options.tableName||ROOT_TABLE,bounded);
    table=opened.table;localTable=false;check();
    return await attachViewer(container,socket,table,check,options.onCell);
  }catch(error){if(error.name==='StaleWorkspaceError')throw error;throw await explainConnectionFailure(trace,'远程表发现或 Viewer 渲染',error);}
}
export function mountPerspectiveRemote(container,url,options={}){
  const before=ownedCheck(container,options,()=>{});before();
  return lifecycle.replace(async check=>{const guard=ownedCheck(container,options,check);guard();return openRemote(container,url,options,guard);});
}

/** Mount source and an immutable feature result as two panels of ONE Viewer.
 * Both tables are hosted by the same server-side DuckDB Virtual Server.
 */
export async function mountFeatureComparison(container, url, previousWorkspace = null, options={}) {
  ownedCheck(container,options,()=>{})();
  const result=await lifecycle.replace(async generationCheck=>{
  const check=ownedCheck(container,options,generationCheck);check();
  await openRemote(container,url,{},check);check();
  if (previousWorkspace) {
    try { await restorePerspectiveStateImpl(previousWorkspace);check(); }
    catch (error) {
      // An incompatible saved token must not replace the live immutable data.
      check();console.warn('旧图表配置无法在当前特征结果中恢复：',error);
    }
  }
  try {
    check();const output=await openHostedTable(socket,'timepilot_feature_artifact',bounded);check();
    const resultName=await bounded(output.table.get_name(),'特征表名称',8000);check();
    const schema=await bounded(output.table.schema(),'特征表字段',10000);check();
    const config=gridConfig(schema,resultName);
    await bounded(viewer.restore(config,{panel:'tp-feature-result'}),'显示特征结果面板',12000);
    check();const sourceName=await bounded(table.get_name(),'来源表名称',8000);check();
    const actual=await bounded(viewer.saveWorkspace(),'核对双表绑定',7000);
    const boundTables=Object.values(actual.panels||{}).map(panel=>panel.table).filter(Boolean);
    if(!boundTables.includes(sourceName)||!boundTables.includes(resultName)||
       !Object.keys(schema).some(name=>name!=='__tp_rowid'))
      throw new Error('源表与正式特征结果未同时绑定到两个有效面板');
    return {source_table:sourceName,result_table:resultName,
      feature_fields:Object.keys(schema).filter(name=>name!=='__tp_rowid'),
      panel_count:boundTables.length};
  } catch(error) {
    // Keep the source viewer only while this generation still owns it.
    check();return {error:'原始数据已加载，附加特征面板失败：'+error.message};
  }});
  if(result.error){const error=new Error(result.error);error.name='PartialWorkspaceError';error.sourceRetained=true;throw error;}return result;
}

/** Keep the original chart/view while displaying the traced prediction row.
 * Does not modify the signed dataset or any existing user's chart filter.
 */
async function focusPredictionRowImpl(rowId) {
  if (!viewer || !table || !Number.isSafeInteger(rowId) || rowId<0 || rowId>=1000000) return false;
  const schema=await bounded(table.schema(),'Prediction schema',8000);
  if (!Object.prototype.hasOwnProperty.call(schema,'prediction_row_id')) return false;
  const tableName=await bounded(table.get_name(),'Prediction table name',8000);
  const config=gridConfig(schema,tableName);
  config.filter=[['prediction_row_id','==',rowId]];
  await bounded(viewer.restore(config,{panel:'tp-prediction-detail'}),
    'Prediction detail panel',10000);
  return true;
}

async function getActiveTableNameImpl() {
  if (!table) throw new Error('Perspective 数据表尚未加载');
  return bounded(table.get_name(),'读取当前数据表名称',8000);
}

async function setPerspectivePresetImpl(preset) {
  if (!viewer || !table) throw new Error('请先加载数据');
  const schema = await bounded(table.schema(), 'Perspective 字段读取', 10000);
  const name = await bounded(table.get_name(), 'Perspective 数据表名称', 8000);
  if (preset === 'dashboard') {
    // In Perspective v5 every viewer is a workspace. Restoring to named panels
    // creates them via the official upsert API. Let its native layout UI place
    // and resize panels; v4 split-layout tokens are no longer compatible.
    const chart = presetConfig('bar', schema, name);
    const grid = gridConfig(schema, name);
    const snapshot = await bounded(viewer.saveWorkspace(), '读取仪表盘布局', 6000);
    const existing = Object.keys(snapshot.panels || {})[0];
    if (existing) await bounded(viewer.restore(chart, {panel: existing}), '仪表盘图表', 12000);
    else await bounded(viewer.restore(chart), '仪表盘图表', 12000);
    await bounded(viewer.restore(grid, {panel: 'tp-grid'}), '仪表盘明细', 12000);
    return viewer;
  }
  const token=await bounded(viewer.save(), '读取当前数据系列',6000);
  const patch=presetConfig(preset,schema,name);
  if(token?.columns?.length&&patch.plugin!==token.plugin){
    const numeric=token.columns.filter(col=>['integer','float','number','double','decimal'].includes(String(schema[col]).toLowerCase()));
    if(numeric.length)patch.columns=numeric;
  }
  return bounded(viewer.restore(patch), 'Perspective 原生视图切换', 12000);
}

/** Apply server-validated chart panels to the currently mounted Arrow table. */
async function configurePerspectiveDashboardImpl(panels) {
  if (!viewer || !table) throw new Error('Perspective 数据尚未加载');
  if (!Array.isArray(panels) || !panels.length || panels.length > 8) {
    throw new Error('一个工作区需要 1–8 个有效图表');
  }
  const schema=await bounded(table.schema(), '读取分析表字段', 10000);
  const name=await bounded(table.get_name(), '查询表名', 8000);
  const configs=panels.map(panel=>analyticalChartConfig(panel,schema,name));
  for(let i=0;i<configs.length;i++){
    const options=i===0?{}:{panel:`tp-agent-${i}`};
    await bounded(viewer.restore(configs[i],options), '更新 BI 分析面板', 12000);
  }
  return viewer;
}

/** Apply an Agent presentation patch to the LIVE, fully bound source table.
 * No Arrow preview request, viewer.delete(), websocket close or table remount.
 */
async function applyAgentWorkspaceStateImpl(state, options={}) {
  if (!viewer || !table || localTable) {
    throw new Error('请先加载完整的 Perspective 远端数据版本；有限样本不可替代全量分析');
  }
  const name=await bounded(table.get_name(),'读取当前来源表',8000);
  const schema=await bounded(table.schema(),'读取当前来源字段',8000);
  const before=await bounded(viewer.saveWorkspace(),'读取当前布局',7000);
  if(options.expectedToken && JSON.stringify(before)!==JSON.stringify(options.expectedToken))
    throw new Error('用户手动调整了 Perspective 配置，请重新确认后应用 Agent 操作');

  // dashboard already includes the main chart. Applying both the main
  // chart and the first dashboard entry would silently duplicate a panel.
  const changes=(state.dashboard?.length?state.dashboard:[state.chart]).filter(Boolean);
  const root=Object.keys(before.panels||{})[0];
  if(!root)throw new Error('当前 Perspective 工作区未创建主面板');
  let result;
  for(let i=0;i<changes.length;i++){
    const config=compileAgentViewerState({...state,chart:changes[i]},schema,name);
    const theme=state.viewer?.theme;
    if(theme==='Pro Light'||theme==='Pro Dark')viewer.setAttribute('theme',theme);
    const panel=i===0?root:`tp-agent-${i}`;
    const active=before.panels?.[panel];
    const toolNames=(options.actions||[]).map(a=>a.tool||a);
    const patch=active?mergeAgentPanelConfig(active,config,toolNames):config;
    await bounded(viewer.restore(patch,{panel}),`更新分析面板 ${panel}`,12000);
    result={panel,plugin:patch.plugin,table:name};
  }
  const after=await bounded(viewer.saveWorkspace(),'核验工作区状态',7000);
  ensureSameTable(before,after,name);
  return {status:'rendered',panel_count:Object.keys(after.panels||{}).length,
    active_table:name,receipt:result,workspace:after};
}

/** Genuine runtime plugin discovery, not optimistic hard-coded features. */
async function inspectPerspectiveCapabilitiesImpl() {
  if(!viewer || !table)throw new Error('Perspective 尚未就绪');
  const plugins=typeof viewer.getAllPlugins==='function'?await bounded(viewer.getAllPlugins(),'读取原生图表插件',8000):[];
  const schema=await bounded(table.schema(),'读取数据字段',8000);
  return {viewer_version:'5.6.1',schema,plugins,
    remote_full_data:!localTable,active_table:await getActiveTableNameImpl()};
}

export function setPerspectiveChangeListener(listener){
  if(listener!==null && typeof listener!=='function')throw new Error('无效的工作区变化监听器');
  changeListener=listener;
  if(stopObserving){stopObserving();stopObserving=null;}
  if(viewer && changeListener)stopObserving=observeViewer(viewer,changeListener);
}

async function getPerspectiveSelectedSeriesImpl(){
  if(!viewer||!table)return {fields:[],all:[]};
  const token=await bounded(viewer.saveWorkspace(),'读取当前图表字段',6000);
  const panel=token.panels?.[token.active]||Object.values(token.panels||{})[0]||{};
  const schema=await bounded(table.schema(),'读取当前表字段',8000);
  const all=Object.keys(schema).filter(x=>x!=='__tp_rowid');
  return {fields:(panel.columns||[]).filter(x=>all.includes(x)),all,plugin:panel.plugin||'Datagrid'};
}

async function savePerspectiveStateImpl() {
  if (!viewer) throw new Error('尚未打开 Perspective 工作区');
  return bounded(viewer.saveWorkspace(), '保存 Perspective 工作区', 6000);
}

async function restorePerspectiveStateImpl(workspace, previousRootName = ROOT_TABLE) {
  if (!viewer || !table) throw new Error('尚未打开 Perspective 工作区');
  const actual = await getActiveTableNameImpl();
  return bounded(viewer.restoreWorkspace(rebindWorkspaceBase(workspace, previousRootName, actual)),
    '恢复 Perspective 工作区', 12000);
}

async function releaseWorkspace() {
  // Retire references immediately: an in-flight UI action must never reuse a
  // session that is about to be closed. Remote WebSocket is closed FIRST, so
  // viewer.delete() cannot send late schema requests to a deleted Rust view.
  if (stopObserving){stopObserving();stopObserving=null;}
  if(seriesKeeper){seriesKeeper.dispose();seriesKeeper=null;}
  if (resizeObserver) {resizeObserver.disconnect();resizeObserver = null;}
  const previous = {viewer, table, socket, localTable};
  viewer = null;
  table = null;
  socket = null;
  localTable = false;
  await releasePerspectiveResources(previous,bounded);
}

// All public workspace actions share the same ownership queue.
export async function focusPredictionRow(rowId){return lifecycle.use(()=>focusPredictionRowImpl(rowId));}
export function getActiveTableName(...args){return lifecycle.use(()=>getActiveTableNameImpl(...args));}
export function setPerspectivePreset(...args){return lifecycle.use(()=>setPerspectivePresetImpl(...args));}
export function configurePerspectiveDashboard(...args){return lifecycle.use(()=>configurePerspectiveDashboardImpl(...args));}
export function applyAgentWorkspaceState(...args){return lifecycle.use(()=>applyAgentWorkspaceStateImpl(...args));}
export function inspectPerspectiveCapabilities(...args){return lifecycle.use(()=>inspectPerspectiveCapabilitiesImpl(...args));}
export function getPerspectiveSelectedSeries(...args){return lifecycle.ready()?lifecycle.use(()=>getPerspectiveSelectedSeriesImpl(...args)):Promise.resolve({fields:[],all:[]});}
export function savePerspectiveState(...args){return lifecycle.use(()=>savePerspectiveStateImpl(...args));}
export function restorePerspectiveState(...args){return lifecycle.use(()=>restorePerspectiveStateImpl(...args));}
export function disposePerspective(){return lifecycle.clear();}
