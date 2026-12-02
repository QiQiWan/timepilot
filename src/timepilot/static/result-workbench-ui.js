/* Verified result inspection. No data upload, model fitting or implicit native fallback. */
(()=>{
  'use strict';
  const h=x=>String(x??'—').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const u=encodeURIComponent;
  const types={sequence:'序列预测',comparison:'模型比较',tabular:'表格训练',study_development:'特征实验·开发',study_final:'特征实验·最终',tabular_frozen:'表格冻结推理',model_hub_batch:'Model Hub 外部模型批量预测',partition_final:'大规模回归·最终评价',partition_forecast:'冻结预测·业务监测'};
  const number=v=>typeof v==='number'?h(Number(v.toPrecision(7))):h(v);
  function diagnostics(groups){
    return groups.filter(g=>g.diagnostics).map(g=>`<details><summary>${h(g.model)} · ${h(g.variant)} · ${h(g.horizon)} · ${g.diagnostics.kind==='probability_calibration'?'概率校准':'残差分布'}</summary><div class="tp-df-table"><table class="data-table"><thead><tr><th>区间</th><th>数量</th>${g.diagnostics.kind==='probability_calibration'?'<th>平均预测概率</th><th>实际正例比例</th>':''}</tr></thead><tbody>${g.diagnostics.bins.map(b=>`<tr><td>${number(b.lower)} ~ ${number(b.upper)}</td><td><div style="display:inline-block;background:#7294a3;height:8px;width:${Math.round(b.count/Math.max(1,g.scored)*100)}px"></div> ${b.count}</td>${g.diagnostics.kind==='probability_calibration'?`<td>${number(b.mean_probability)}</td><td>${number(b.positive_fraction)}</td>`:''}</tr>`).join('')}</tbody></table></div></details>`).join('');
  }
  let activeDispose=null,activeRetire=null,releaseChain=Promise.resolve();
  // Invalidate immediately, even if an older viewer is still releasing resources.
  // Otherwise a queued cleanup cannot abort an in-flight Arrow request promptly.
  function dispose(){const release=activeDispose,retire=activeRetire;activeDispose=null;activeRetire=null;if(retire)retire();if(release)releaseChain=releaseChain.catch(()=>{}).then(release);return releaseChain;}
  function mount(host,api,download,loadArrow,openPartition){
    if(!host)return;
    // The entire app uses one Perspective module per browser document. Wait
    // for the old result viewer before handing that singleton to a new one.
    const prior=dispose();let retired=false,epoch=0,nativeTask=null,nativeModule=null,arrowAbort=null,pendingInputCleanup=Promise.resolve();
    async function closeNative(){
      epoch++;if(arrowAbort){arrowAbort.abort();arrowAbort=null;}
      if(nativeTask){try{await nativeTask;}catch{}nativeTask=null;}
      const old=nativeModule;nativeModule=null;
      if(old)await old.disposePerspective();
      const slot=host.querySelector('[data-rw-perspective]');if(slot&&(!old||old.canClearHost())){slot.replaceChildren();slot.style.minHeight='0';}
    }
    activeRetire=()=>{retired=true;epoch++;arrowAbort?.abort();};
    activeDispose=async()=>{await prior.catch(()=>{});await pendingInputCleanup.catch(()=>{});await closeNative();};
    async function openNative(){
      const requestedSelection=selection,requestedCurrent=current;
      const slot=host.querySelector('[data-rw-perspective]');if(!slot)throw Error('原生 BI 容器不可用');
      const lease=window.TimePilotPerspectiveLoader.claim(slot,()=>!retired&&selection===requestedSelection&&current===requestedCurrent);
      await prior;await closeNative();
      if(retired||!host.isConnected||selection!==requestedSelection||current!==requestedCurrent)return;
      if(current?.backend!=='pyarrow_parquet_duckdb'||!current.native_receipt_sha256)throw Error('请先发布并核验原生列式快照');
      if(!loadArrow||!window.TimePilotPerspectiveLoader?.load)throw Error('原生 BI 加载入口不可用');
      const id=epoch;if(!lease.isCurrent())return;
      nativeTask=(async()=>{
        arrowAbort=new AbortController();
        const timer=setTimeout(()=>arrowAbort?.abort(),30000);
        let bytes;try{bytes=await loadArrow(selection,current.native_receipt_sha256,arrowAbort.signal);}finally{clearTimeout(timer);arrowAbort=null;}
        if(retired||id!==epoch||!lease.isCurrent())return;
        const mod=await lease.load();
        if(retired||id!==epoch||!lease.isCurrent())return;
        if(typeof mod.mountPerspective!=='function')throw Error('原生 BI 构建缺少 Arrow 加载接口');
        nativeModule=mod;slot.style.minHeight='500px';
        await mod.mountPerspective(slot,bytes);
      })();
      try{await nativeTask;}catch(error){
        const old=nativeModule;nativeModule=null;
        if(old)await old.disposePerspective();if(lease.canClearHost()){slot.replaceChildren();slot.style.minHeight='0';}if(error?.name!=='StaleWorkspaceError')throw error;
      }finally{nativeTask=null;}
    }
    let entries=[],options=[],selection=null,current=null,listingOffset=0,busy=false;
    host.innerHTML=`<details><summary>项目预测结果与分析报告</summary><p class="muted small">从已登记的结果中选择分析范围。逐次核验原始证据，普通分析最多扫描5000条预测位置；大规模回归结果进入独立全量筛选工作台。原生列式功能需要独立依赖。</p><div class="tp-df-line"><button class="button" data-rw="refresh">读取结果目录</button><button class="button" data-rw="older" disabled>较早结果</button></div><p data-rw-status role="status"></p><label class="field">预测结果<select data-rw-result><option value="">先读取目录</option></select></label><button class="button" data-rw="open">核验结果</button><label class="field">方案及验证折<select data-rw-choice></select></label><div class="grid grid-2"><label class="field">模型（可选）<input data-rw-model></label><label class="field">实体（可选）<input data-rw-entity></label><label class="field">跨度（可选）<input data-rw-horizon type="number" min="1" max="10000"></label><label class="field">评价范围（可选）<input data-rw-scope></label></div><button class="button button-primary" data-rw="analyze">分析所选结果</button><div data-rw-view></div></details><details><summary>外部独立评价（企业身份模式）</summary><p>模型提交人、标签保管人、证据审批人须为不同身份。标签存入独立库，仅返回聚合评价；不提供生产部署批准。</p><button class="button" data-rw="external-list">读取评价目录</button><label class="field">冻结预测类型<select data-rw-external-kind><option value="tabular_frozen">表格冻结预测</option><option value="sequence">序列冻结预测</option></select></label><label class="field">已登记冻结预测结果 ID<input data-rw-external-result></label><label class="field">外部测试批次说明<input data-rw-external-reference></label><label class="field">评价截止时间（时序必填）<input data-rw-external-cutoff placeholder="2026-11-27T00:00:00Z"></label><label class="field">主指标<select data-rw-external-metric><option value="mae">MAE 上限</option><option value="average_precision">AP 下限</option></select></label><label class="field">预设门槛<input data-rw-external-threshold type="number" min="0" step="any"></label><label class="check-row"><input type="checkbox" data-rw-external-plan-confirm> 确认冻结成员、权重及评价门槛</label><button class="button" data-rw="external-create">登记外部测试计划</button><label class="field">评价计划 ID<input data-rw-external-case></label><button class="button" data-rw="external-get">读取计划及状态</button><label class="field">独立标签来源说明<input data-rw-external-source></label><label class="field">保管人专用标签JSON（按计划 position_sha256 对齐，actual 为字符串，时序包含 available_at）<textarea data-rw-external-labels rows="4"></textarea></label><label class="check-row"><input type="checkbox" data-rw-external-custody-confirm> 确认标签独立来源，由本人负责保管</label><button class="button" data-rw="external-deposit">封存标签</button><label class="check-row"><input type="checkbox" data-rw-external-open-confirm> 确认消耗一次评价机会，失败不可重放</label><button class="button" data-rw="external-open">执行最终评价</button><label class="field">评价结果签名<input data-rw-external-sha></label><label class="field">第三人审阅说明<input data-rw-external-note></label><label class="check-row"><input type="checkbox" data-rw-external-approve-confirm> 确认只审阅评价证据</label><button class="button" data-rw="external-approve">登记独立审阅</button><pre data-rw-external-output style="white-space:pre-wrap;overflow-wrap:anywhere"></pre></details>`;
    const el=name=>host.querySelector(`[data-rw-${name}]`),status=el('status'),view=el('view');
    const query=async(native=false,offset=0)=>{
      if(!selection)throw Error('请先选择并核验分析范围');
      await closeNative();if(retired||!host.isConnected)return;
      const data=await api('/result-slice?offset='+offset+'&limit=20&native='+native,selection);
      if(retired||!host.isConnected)return;
      current=data;selection={...selection,expected_evidence_sha256:data.manifest.evidence_sha256,expected_slice_sha256:data.manifest.slice_sha256};
      view.innerHTML=`<p><b>已核验 ${h(data.manifest.rows)} 条预测位置</b> · ${data.backend==='pyarrow_parquet_duckdb'?'真实列式查询（源证据复核）':'有界证据读取（非原生BI）'} · <code>${h(data.manifest.slice_sha256)}</code></p><h4>分组评价</h4><div class="tp-df-table"><table class="data-table"><thead><tr><th>范围</th><th>模型/方案</th><th>跨度</th><th>有效/总数</th><th>指标</th></tr></thead><tbody>${data.groups.map(g=>`<tr><td>${h(g.scope)}</td><td>${h(g.model)} / ${h(g.variant)}</td><td>${h(g.horizon)}</td><td>${g.scored}/${g.rows}</td><td>${g.metrics?Object.entries(g.metrics).map(([k,v])=>h(k)+'='+number(v)).join('；'):'尚无真实值'}</td></tr>`).join('')}</tbody></table></div>${diagnostics(data.groups)}<h4>逐条预测</h4><div class="tp-df-table"><table class="data-table"><thead><tr><th>实体</th><th>模型</th><th>目标时点</th><th>跨度</th><th>实际</th><th>预测</th><th>来源</th></tr></thead><tbody>${data.items.map(r=>`<tr><td>${h(r.entity)}</td><td>${h(r.model)}</td><td>${h(r.target_at)}</td><td>${h(r.horizon)}</td><td>${number(r.actual)}</td><td>${number(r.prediction)}</td><td><button type="button" class="button button-small" data-rw="lineage" data-prediction="${h(r.prediction_id)}">证据</button></td></tr>`).join('')}</tbody></table></div><div class="tp-df-line"><button class="button" data-rw="prev" ${offset?'':'disabled'}>上一页</button><button class="button" data-rw="next" ${data.next_offset===null?'disabled':''}>下一页</button><button class="button" data-rw="report">生成报告</button><button class="button" data-rw="csv">导出CSV</button><button class="button" data-rw="md">导出Markdown</button><button class="button" data-rw="native">发布原生列式快照</button><button class="button" data-rw="native-query">原生查询</button><button class="button" data-rw="native-bi" ${data.backend==='pyarrow_parquet_duckdb'&&loadArrow?'':'disabled'}>打开原生 BI</button><button class="button" data-rw="native-line" ${data.backend==='pyarrow_parquet_duckdb'&&loadArrow&&data.groups.length===1&&data.groups[0].prediction_kind==='numeric_forecast'?'':'disabled'}>预测记录对照图</button><button class="button" data-rw="native-close">关闭 BI</button></div><p class="muted small">原生 BI 使用已核验切片的完整 Arrow 数据（最多5000条）；交互图表为探索分析，正式指标与报告保持原签名范围。对照图按预测记录位置显示，不冒充按时间聚合。</p><div data-rw-perspective></div><div data-rw-evidence></div>`;
    };
    host.onclick=async event=>{
      const b=event.target.closest('[data-rw]');if(retired||!b||b.disabled||busy)return;
      event.preventDefault();busy=true;const controls=[...host.querySelectorAll('input,select,textarea')].map(x=>[x,x.disabled]);controls.forEach(([x])=>x.disabled=true);b.disabled=true;status.textContent='正在核验证据…';
      try{
        await pendingInputCleanup;if(retired||!host.isConnected)return;
        const a=b.dataset.rw;
        if(a.startsWith('external-')){
          const get=k=>el('external-'+k),val=k=>get(k).value.trim(),yes=k=>get(k).checked,base='/external-evaluations',cid=val('case');let d;
          if(a==='external-list')d=await api(base);
          else if(a==='external-create'){
            if(!yes('plan-confirm')||!val('threshold'))throw Error('请确认计划和预设门槛');
            d=await api(base,{result_id:val('result'),result_kind:val('kind')||'tabular_frozen',reference:val('reference'),evaluation_as_of:val('cutoff')||null,primary_metric:val('metric'),threshold:Number(val('threshold')),confirm:true});
          }else{
            if(!cid)throw Error('请输入评价计划 ID');const endpoint=base+'/'+u(cid);
            if(a==='external-get')d=await api(endpoint);
            else if(a==='external-deposit'){
              if(!yes('custody-confirm'))throw Error('请确认独立标签来源');
              d=await api(endpoint+'/deposit',{plan_sha256:cid,source_reference:val('source'),labels:JSON.parse(val('labels')),attest_independent_source:true});
              if(get('labels').isConnected)get('labels').value='';
            }else if(a==='external-open'){
              if(!yes('open-confirm'))throw Error('请确认一次性评价');
              d=await api(endpoint+'/open',{plan_sha256:cid,confirm_once:true});
            }else if(a==='external-approve'){
              if(!yes('approve-confirm'))throw Error('请确认独立审阅');
              d=await api(endpoint+'/approve',{result_sha256:val('sha'),note:val('note'),confirm:true});
            }
          }
          if(retired||!host.isConnected)return;
          if(d?.case_id)get('case').value=d.case_id;if(d?.result?.result_sha256)get('sha').value=d.result.result_sha256;
          get('output').textContent=JSON.stringify(d,null,2);status.textContent='外部评价记录已更新。';return;
        }
        if(a==='refresh'||a==='older'){
          await closeNative();if(retired)return;
          listingOffset=a==='older'?listingOffset+50:0;
          const list=await api('/result-directory?offset='+listingOffset+'&limit=50');if(retired||!host.isConnected)return;
          entries=list.items;options=[];selection=null;current=null;view.innerHTML='';el('choice').innerHTML='';
          el('result').innerHTML='<option value="">请选择</option>'+entries.map((r,i)=>`<option value="${i}">${h(types[r.kind]||r.kind)} · ${h(r.reference.slice(0,16))} · ${h(r.updated_at)} · ${h(r.version_ref.slice(0,10))}</option>`).join('');host.querySelector('[data-rw="older"]').disabled=listingOffset+entries.length>=list.total;
          status.textContent=`目录共 ${list.total} 条记录，旧表格结果需重新核验批准状态。`;return;
        }
        if(a==='open'){
          await closeNative();if(retired)return;
          if(el('result').value==='')throw Error('请选择结果');const r=entries[Number(el('result').value)];
          const d=await api('/result-options?kind='+u(r.kind)+'&reference='+u(r.reference)+'&version_ref='+u(r.version_ref));if(retired||!host.isConnected)return;
          if(d.reader==='partition_prediction_asset'||d.reader==='partition_forecast_asset'){
            if(!openPartition)throw Error('大规模结果工作台不可用');
            status.textContent='结果已核验，进入大规模评价工作台。';if(d.reader==='partition_prediction_asset')openPartition(r.reference,d.choices[0].evidence_sha256);else openPartition(r.reference,d.choices[0].evidence_sha256,d.reader);return;
          }
          options=d.choices.map(c=>({...c,kind:r.kind,reference:r.reference,directoryIndex:el('result').value}));el('choice').innerHTML=options.map((c,i)=>`<option value="${i}">${h(c.variant||'完整结果')} · ${h(c.fold??'全部')} · ${h(c.evidence_sha256.slice(0,12))}</option>`).join('');selection=null;current=null;view.innerHTML='';
        }else if(a==='analyze'){
          await closeNative();if(retired)return;
          const c=options[Number(el('choice').value)];if(!c||c.directoryIndex!==el('result').value)throw Error('请核验当前选择的结果');
          selection={kind:c.kind,reference:c.reference,variant:c.variant,fold:c.fold,expected_evidence_sha256:c.evidence_sha256,model:el('model').value.trim()||null,entity:el('entity').value.trim()||null,horizon:el('horizon').value?Number(el('horizon').value):null,scope:el('scope').value.trim()||null};current=null;view.innerHTML='';await query();
        }else{
          if(!selection?.expected_slice_sha256||!current)throw Error('请先完成结果分析');
          if(a==='prev'||a==='next')await query(current.backend==='pyarrow_parquet_duckdb',a==='prev'?Math.max(0,current.offset-20):current.next_offset);
          else if(a==='native'){await api('/result-slice/native',selection);await query(true);}
          else if(a==='native-query')await query(true);
          else if(a==='native-bi'||a==='native-line'){
            await openNative();
            if(retired||!host.isConnected)return;
            if(a==='native-line'&&nativeModule){
              const g=current.groups[0];
              if(current.groups.length!==1||g.prediction_kind!=='numeric_forecast')throw Error('请先选择单一数值评价组');
              const panels=[{type:'line',x:'_position',y:g.scored?['actual','prediction']:['prediction']}];
              // Track the outstanding chart change so route cleanup cannot
              // retire a live viewer during restore().
              nativeTask=nativeModule.configurePerspectiveDashboard(panels);
              try{await nativeTask;}finally{nativeTask=null;}
            }
          }else if(a==='native-close')await closeNative();
          else if(a==='report'||a==='lineage'){
            const d=await api(a==='report'?'/result-slice/report':'/result-slice/lineage/'+u(b.dataset.prediction),selection);if(retired||!host.isConnected)return;
            // Never interpolate unescaped source contents into HTML.
            el('evidence').innerHTML='<details open><summary>'+ (a==='report'?'签名报告':'逐条来源证据')+'</summary><pre style="white-space:pre-wrap;overflow-wrap:anywhere"></pre></details>';el('evidence').querySelector('pre').textContent=JSON.stringify(d,null,2);
          }else if(a==='csv'||a==='md')await download('/result-slice/'+(a==='md'?'report-md':'csv'),selection,a==='md'?'prediction-report.md':'prediction-slice.csv');
        }
        status.textContent='本次操作完成。';
      }catch(e){if(!retired)status.textContent=String(e.message||e);}finally{busy=false;controls.forEach(([x,disabled])=>{if(x.isConnected)x.disabled=disabled;});if(b.isConnected&&b.dataset.rw!=='older')b.disabled=false;}
    };
    host.onchange=e=>{if(!retired&&e.target.matches('[data-rw-result],[data-rw-choice],[data-rw-model],[data-rw-entity],[data-rw-horizon],[data-rw-scope]')){selection=null;current=null;pendingInputCleanup=pendingInputCleanup.catch(()=>{}).then(closeNative);view.innerHTML='';if(e.target.matches('[data-rw-result]')){options=[];el('choice').innerHTML='';}}};
  }
  async function mountTrendNative(host,loadArrow){
    if(!host?.isConnected||!window.TimePilotPerspectiveLoader?.load)throw Error('原生 BI 运行组件不可用');
    const prior=dispose(),abort=new AbortController();let retired=false,mod=null,task=null;
    const lease=window.TimePilotPerspectiveLoader.claim(host,()=>!retired);
    const retire=()=>{retired=true;abort.abort();};
    const release=async()=>{await prior.catch(()=>{});try{await task;}catch{}try{if(mod)await mod.disposePerspective();}finally{if(lease.canClearHost()){host.replaceChildren();host.style.minHeight='0';}}};
    activeRetire=retire;activeDispose=release;
    task=(async()=>{await prior;if(retired||!host.isConnected)return;const timer=setTimeout(()=>abort.abort(),30000);let bytes;try{bytes=await loadArrow(abort.signal);}finally{clearTimeout(timer);}
      if(!lease.isCurrent())return;const loaded=await lease.load();if(!lease.isCurrent())return;if(typeof loaded.mountPerspective!=='function')throw Error('原生 BI 构建缺少 Arrow 入口');mod=loaded;host.style.minHeight='480px';await mod.mountPerspective(host,bytes);})();
    try{await task;}catch(e){const obsolete=retired;if(activeDispose===release)await dispose();if(!obsolete&&e?.name!=='StaleWorkspaceError')throw e;/* obsolete request: cancellation is expected */}
  }
  window.TimePilotResultWorkbench={mount,dispose,mountTrendNative};
})();
