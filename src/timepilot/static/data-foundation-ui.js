/* v0.41.14: compiled field-level SCDC PIT, contract impact review; v0.41.14: publication audit and enterprise contract review and linked publish-to-model journey, signed legacy-series adapter and results-first layout with verified paired model evidence and anchor lineage.
   No raw SQL, direct filesystem access, inferred approval or background retries. */
(() => {
  'use strict';
  let ctx, pid, available=[], pending=null, reviewed=[], relations=[], relationAudit=null, bundle=null,
      view=null, model=null, evaluation=null, selectedLineage=null, evidenceError=null, modelOptions=null, preview=null, candidates=[], anchorAlias=null, taskDraft=null, modelDraft=null,
      activeStep=1, targetColumn=null, draftRevision=0, saveQueue=Promise.resolve(),
      selectedAssetKey='', entryHint=null, enterprisePreview=null, enterpriseContractText='',
      enterpriseCatalog=[],enterpriseRecommend=null,enterpriseTemplateId='',enterpriseMapped={},enterpriseProfile=null,enterpriseAudit=null,enterpriseImpact=null,enterpriseCandidateText='',enterpriseCrosswalkText='',enterpriseCrosswalkAudit=null,enterpriseDecisionColumn='',enterprisePickedFeatures=[],mappingSets=[];
  let partitionCatalog=null, partitionDetail=null, partitionOffset=0, partitionJobs=null, partitionHistory=null, partitionTraining=null;
  let partitionResult=null, partitionResultRequest=0;
  let partitionPoll=null, partitionEpoch=0, partitionAction=false, partitionRequest=0;
  let workspaceArea='build',modelUseSlots=[],forecastRequestSequence=0;
  let nativeTrendActive=null,trendContext=0;const trendSnapshots=new WeakMap(),trendRequests=new WeakMap();
  function trendParams(form){return Object.fromEntries(['entity','start','end','axis','bucket','aggregation'].map(k=>[k,form.querySelector('[name="trend-'+k+'"]').value.trim()]));}
  function invalidateTrend(form){trendRequests.delete(form);trendSnapshots.delete(form);}
  function trendCurrent(form,token,params,context){return form.isConnected&&trendRequests.get(form)===token&&trendContext===context&&JSON.stringify(trendParams(form))===JSON.stringify(params);}
  function closeTrendNative(){if(!nativeTrendActive)return Promise.resolve();nativeTrendActive=null;return window.TimePilotResultWorkbench?.dispose?.()||Promise.resolve();}
  const workspaceAreas=[['build','数据与特征'],['large','分区与模型实验'],['forecast','预测与监测'],['overview','任务总览']];
  function workspaceNav(){return `<nav class="tp-df-workspace-nav tp-df-line" aria-label="预测工作台">${workspaceAreas.map(([id,label])=>`<button type="button" class="button ${workspaceArea===id?'button-primary':''}" aria-pressed="${workspaceArea===id}" data-df="workspace-area" data-area="${id}">${label}</button>`).join('')}</nav>`;}
  function showArea(area){if(!workspaceAreas.some(x=>x[0]===area))return;if(workspaceArea!==area){trendContext++;void closeTrendNative().catch(()=>{});}workspaceArea=area;ctx.root.querySelectorAll('[data-workspace-area]').forEach(el=>{el.hidden=el.dataset.workspaceArea!==area;});ctx.root.querySelectorAll('[data-df="workspace-area"]').forEach(el=>{const active=el.dataset.area===area;el.setAttribute('aria-pressed',String(active));el.classList.toggle('button-primary',active);});}
  const areaOpen=id=>`<div data-workspace-area="${id}" ${workspaceArea===id?'':'hidden'}>`;
  const taskOverview=()=>card('项目任务总览',`<p class="muted small">汇总标准化、分区计算、特征实验、模型训练及预测应用。目录仅反映记录状态，打开任务后再核验结果。</p><button type="button" class="button" data-df="task-index-refresh">刷新任务目录</button><div id="tp-df-task-index" aria-live="polite"></div>`);
  const h=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const u=x=>encodeURIComponent(String(x));
  const kinds={table:'普通表格',entity:'实体或设备档案',panel:'多设备时序',series:'单条时序',event:'事件记录',label:'标签与结果',edge:'图关系',hierarchy:'层级结构',external:'外生因素'};
  const base=()=>'/projects/'+u(pid)+'/data-foundation';
  const api=(path,body)=>ctx.req(base()+path,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const card=(heading,body)=>`<section class="tp-df-card"><h3>${heading}</h3>${body}</section>`;
  const field=(label,name,value='',type='text',required=false)=>`<label class="field"><span>${label}</span><input name="${h(name)}" value="${h(value)}" type="${type}" ${required?'required':''}></label>`;
  const select=(name,values,selected='',placeholder='不指定')=>`<select name="${h(name)}"><option value="">${h(placeholder)}</option>${values.map(x=>`<option value="${h(x)}" ${x===selected?'selected':''}>${h(x)}</option>`).join('')}</select>`;
  const columns=()=>pending?.suggestions?.raw_columns||[];
  const picked=()=>reviewed.find(x=>x.binding.alias===anchorAlias)||reviewed[0];
  // These are navigation hints only. Server inspect/semantic/bundle endpoints
  // independently authenticate the project and immutable source version.
  function resolveEntryHint(){
    if(typeof location==='undefined'||typeof URLSearchParams==='undefined')return null;
    const q=new URLSearchParams(location.search);
    const asset=q.get('asset_id'),version=q.get('version_id'),source=q.get('import_id');
    if(asset&&version){
      const candidates=available.filter(a=>a.version_id===version&&
        (a.asset_id===asset||a.legacy_asset_id===asset));
      return {matched:candidates,kind:'asset'};
    }
    if(source)return {matched:available.filter(a=>a.import_id===source),kind:'import'};
    return null;
  }
  const stepButton=(n,title,description,ready,complete)=>`<button type="button" class="tp-df-step ${activeStep===n?'current':''} ${complete?'complete':''}"
      data-df="go-step" data-step="${n}" ${ready?'':'disabled'} ${activeStep===n?'aria-current="step"':''}>
      <strong>${complete?'✓':n}</strong><span>${title}<small>${description}</small></span></button>`;
  const head=()=>`<div class="page-heading"><div><h1>创建预测任务</h1><p>准备数据、选择预测目标、查看结果；需要确认的业务假设会明确提示。</p></div><div class="tp-df-line"><button class="button" data-df="save-draft">保存进度</button><button class="button" data-df="clear-draft">清空草稿</button><a class="button" href="/projects/${u(pid)}/data">返回数据管理</a></div></div>
    ${workspaceNav()}`;
  const buildSteps=()=>`<nav class="tp-df-steps" aria-label="快速建模三个阶段">
      ${stepButton(1,'准备数据',reviewed.length+' 份已审核'+(bundle?' · 已冻结':''),true,!!bundle)}
      ${stepButton(2,'预测目标与特征',view?'样本已冻结':'确认 Y、X 和预测时间',!!bundle,!!view)}
      ${stepButton(3,'运行与查看结果',model?'任务已创建':view?'可以创建模型任务':'等待样本准备',!!view,!!model)}
    </nav>`;
  function explainError(message){
    const text=String(message||'');
    if(text.includes('Anchor X publication is later than decision_at'))
      return '当前样本的特征在预测时点之后才发布，存在未来信息泄漏。请选择当时已知的字段，或使用通过时间审计的历史窗口特征。';
    if(text.includes('Anchor direct X observes a future event'))
      return '当前特征来自预测时点之后的观测。只有经过审核、当时已发布的计划或预测版本可用于未来时间。';
    if(text.includes('Anchor source exceeds TaskView max_rows'))
      return '训练样本超过当前任务视图的 20,000 行上限。请按业务范围分区，保留原始数据版本；系统不会自动截断。';
    return text;
  }
  function alert(message,isError=false){const output=isError?explainError(message):message;const target=ctx.root.querySelector('#tp-df-message');if(target){target.textContent=output;target.className='helper '+(isError?'danger':'');}else ctx.toast(output)}
  function runSummary(run){
    if(!run)return '';
    const state=run.effective_state||run.state||'unknown';
    const summary=run.summary||run.result?.summary;
    const metric=run.primary_metric||run.result?.primary_metric;
    const best=run.best_observed_model||run.result?.best_observed_model;
    const names={baseline:'朴素基线',linear:'线性模型',forest:'随机森林'};
    const metricLabel={mae:'平均绝对误差',average_precision:'平均精确率'};
    const details=(state==='succeeded'&&metric&&summary)?`<details open><summary>同一验证划分的模型结果（${h(metricLabel[metric]||metric)}）</summary>
      <div class="tp-df-result-grid">${Object.entries(summary).map(([name,scores])=>{
      const v=scores?.[metric];const value=typeof v==='number'&&Number.isFinite(v)?v.toFixed(4):'无可用结果';
      return `<span>${h(names[name]||name)}：<b>${h(value)}</b>${name===best?' · 本次验证集最佳':''}</span>`;
      }).join('')}</div><small>仅表示本次同源验证结果，未证明跨设备、跨时间的泛化收益。</small></details>`:'';
    return `<p>训练执行状态：${h(state)} · ${h(run.run_id||'无运行记录')}${run.error_code?' · '+h(run.error_code):''}</p>${details}`;
  }
  const num=x=>typeof x==='number'&&Number.isFinite(x)?x.toFixed(4):'—';
  function evaluationPanel(data){
    if(!data)return '';
    if(data.status!=='verified')return `<p class="muted small">逐样本对照暂不可用：${h(data.status)}。训练完成后重新读取。</p>`;
    const metric=data.primary_metric==='mae'?'MAE（越低越好）':'Average Precision（越高越好）';
    const loss=data.paired_loss_name==='absolute_error'?'MAE 误差变化':'Brier 概率误差变化';
    const rows=data.fold_comparisons||[];
    const cells=rows.map(f=>`<tr><td>${h(f.fold)}</td><td>${h(f.train_rows)} / ${h(f.validation_rows)}</td>
      <td>${num(f.primary_metric?.baseline)}</td><td>${num(f.primary_metric?.linear)}</td>
      <td>${num(f.primary_metric?.forest)}</td><td>${num(f.paired_loss?.linear?.mean_loss_improvement_vs_baseline)}</td>
      <td>${num(f.paired_loss?.forest?.mean_loss_improvement_vs_baseline)}</td></tr>`).join('');
    const items=data.samples?.items||[];
    const sampleRows=items.map(r=>`<tr><td><code>${h(r.sample_id?.slice(0,12))}…</code></td><td>${h(r.fold)}</td>
      <td>${num(r.actual)}</td><td>${num(r.predictions?.baseline)}</td><td>${num(r.predictions?.linear)}</td>
      <td>${num(r.predictions?.forest)}</td><td><button type="button" class="button button-small" data-df="sample-lineage" data-sample-id="${h(r.sample_id)}">查看来源</button></td></tr>`).join('');
    const links=selectedLineage?.sample_lineage?.source_rows||[];
    const slices=Object.entries(data.slice_diagnostics||{}).flatMap(([dimension,groups])=>
      (groups||[]).map(g=>({dimension,...g})));
    const sliceRows=slices.map(g=>`<tr><td>${h(g.dimension==='device'?'设备':'月份')}</td><td>${h(g.value)}</td>
       <td>${h(g.validation_positions)}</td><td>${num(g.improvement_vs_baseline?.linear)}</td>
       <td>${num(g.improvement_vs_baseline?.forest)}</td></tr>`).join('');
    return `<section class="tp-df-evaluation" aria-label="同折模型证据"><h4>同折实验对照与样本追溯</h4>
      <p class="muted small">源样本 ${h(data.unique_sample_count)} 条；有效验证位置 ${h(data.paired_validation_rows)} 条；${h(data.fold_count)} 个验证折。${h(metric)} 来自原有模型结果，各模型基于同一验证折复核。${h(loss)} 为同一位置相对于朴素基线的误差降低量，正值代表改善。</p>
      <div class="tp-df-table"><table class="data-table"><thead><tr><th>折</th><th>训练 / 验证</th><th>基线 ${h(metric)}</th><th>线性 ${h(metric)}</th><th>森林 ${h(metric)}</th><th>线性 ${h(loss)}</th><th>森林 ${h(loss)}</th></tr></thead><tbody>${cells}</tbody></table></div>
      <p class="muted small">分类的主要指标仍为 Average Precision，Brier 概率误差仅用于逐样本成对对照。所有改善量均为回顾性验证结果，未进行独立外部试验或因果识别。</p>
      ${sliceRows?`<details><summary>按设备与月份查看误差变化</summary><p class="muted small">每组至少 15 个验证位置才展示；分组仅描述本次验证集。${data.cross_device_holdout?'已使用跨设备留出。':'未执行跨设备留出。'}${data.cross_month_holdout?'已使用跨月份留出。':'未执行跨月份留出。'}</p><div class="tp-df-table"><table class="data-table"><thead><tr><th>维度</th><th>组</th><th>验证位置</th><th>线性 ${h(loss)}</th><th>森林 ${h(loss)}</th></tr></thead><tbody>${sliceRows}</tbody></table></div></details>`:''}
      <details><summary>验证样本与来源证据（最多展示 ${h(data.samples?.limit)} 行）</summary>
        <div class="tp-df-table"><table class="data-table"><thead><tr><th>样本</th><th>折</th><th>真实 Y</th><th>基线</th><th>线性</th><th>森林</th><th>来源</th></tr></thead><tbody>${sampleRows}</tbody></table></div>
        <div class="tp-df-line"><button type="button" class="button" data-df="next-evaluation" ${data.samples?.next_offset===null?'disabled':''}>下一页验证样本</button><small>当前 ${h((data.samples?.offset||0)+1)}–${h((data.samples?.offset||0)+items.length)} / ${h(data.samples?.total)} 条；同一样本可能参加多个验证折。</small></div>
        ${selectedLineage?`<div class="tp-df-preview"><b>当前选中样本 ${h(selectedLineage.sample_lineage?.sample_id)}</b><p>关联原始记录 ${h(links.length)} 条。以下关系及哈希来自冻结 TaskView。</p><ul>${links.slice(0,20).map(l=>`<li>${h(l.alias)} · 第 ${h(l.source_row)} 行 · ${h(l.relation||'锚点')} · <code>${h((l.source_sha256||'').slice(0,16))}…</code></li>`).join('')}</ul>${(selectedLineage.sample_lineage?.mapping_evidence||[]).length?`<details><summary>实体映射时点证据</summary><ul>${selectedLineage.sample_lineage.mapping_evidence.map(x=>`<li>${h(x.feature)} · ${h(x.status)} · ${h(x.mapping_id||'无匹配')} · ${h(x.effective_known_at||'无可用时间')} · ${h(x.mapping_set_id.slice(0,12))}</li>`).join('')}</ul></details>`:''}${(selectedLineage.sample_lineage?.feature_evidence||[]).length?`<details><summary>逐特征预测时点证据</summary><ul>${(selectedLineage.sample_lineage.feature_evidence||[]).slice(0,64).map(f=>`<li>${h(f.feature)} · ${h(f.status)} · 来源 ${h(f.source_alias)} · ${h(f.contributing_rows)} 条 · 可用时间 ${h(f.effective_known_at||'静态审核或无贡献记录')}</li>`).join('')}</ul></details>`:''}${links.length>20?`<p>其余 ${h(links.length-20)} 条请从来源审计获取。</p>`:''}</div>`:''}
      </details><p class="muted small">结果签名 <code>${h(data.evaluation_sha256)}</code>；源数据 <code>${h(data.source_sha256?.slice(0,20))}…</code>。页面展示只读评价证据，不会重新训练。</p>
    </section>`;
  }
  async function loadEvaluation(offset=0){
    evaluation=null;selectedLineage=null;evidenceError=null;
    if(!view||model?.run?.effective_state!=='succeeded')return;
    try{evaluation=await api('/task-views/'+u(view.view_id)+'/model-task/evaluation?offset='+offset+'&limit=12');}
    catch(error){evidenceError=String(error.message||error);}
  }
  function partitionJobPanel(){
    const labels={queued:'排队中',running:'运行中',succeeded:'已完成',failed:'失败',cancelled:'已取消'};
    const phases={queued:'等待 Worker',verifying:'验证来源',indexing_relations:'构建关联索引',indexing_history:'构建历史索引',compiling:'计算特征',resuming:'复用已核验分区',publishing:'提交与核验',complete:'完成',failed:'失败',cancelled:'已取消'};
    const jobs=partitionJobs?.items||[];
    return card('分区计算任务',`<p class="muted small">提交后可离开页面。取消在计算检查点生效，提交阶段不可取消；异常重启复用已核验的分区检查点；主动取消或明确失败后重试重新计算。</p><button type="button" class="button" data-df="partition-jobs-refresh">刷新任务</button><div class="tp-df-table"><table class="data-table"><thead><tr><th>任务</th><th>状态与阶段</th><th>阶段进度</th><th>操作</th></tr></thead><tbody>${jobs.map(j=>`<tr><td><code>${h(j.job_id.slice(0,12))}</code><small>${h(j.created_at)} · 尝试 ${h(j.attempts)}</small></td><td>${h(labels[j.status]||j.status)} · ${h(phases[j.phase]||j.phase)}${j.cancel_requested&&j.status==='running'?' · 正在取消':''}${j.error?`<small class="danger">${h(j.error)}</small>`:''}</td><td>${j.total?`<progress max="${h(j.total)}" value="${h(j.done)}"></progress> ${h(j.done)} / ${h(j.total)}`:'—'}</td><td>${(j.status==='queued'||(j.status==='running'&&!j.commit_started&&!j.cancel_requested))?`<button type="button" class="button button-small" data-df="partition-job-cancel" data-job="${h(j.job_id)}">取消</button>`:''}${['failed','cancelled'].includes(j.status)&&j.attempts<3?`<button type="button" class="button button-small" data-df="partition-job-retry" data-job="${h(j.job_id)}">重试</button>`:''}${j.result?`<button type="button" class="button button-small" data-df="partition-inspect" data-asset="${h(j.result.partitioned_view_id)}">查看 ${h(j.result.rows)} 行资产</button>`:''}</td></tr>`).join('')||'<tr><td colspan="4">暂无任务，生成分区特征后在此查看。</td></tr>'}</tbody></table></div>`);
  }
  async function refreshPartitionJobs(){
    const epoch=partitionEpoch,project=pid,root=ctx.root,request=++partitionRequest;
    const [result,training]=await Promise.all([api('/partition-jobs'),api('/partition-training')]);
    if(epoch!==partitionEpoch||project!==pid||!root.isConnected||request!==partitionRequest)return;
    partitionJobs=result;partitionTraining=training;
    const panel=root.querySelector('#tp-df-partition-jobs');if(panel&&!partitionAction)panel.innerHTML=partitionJobPanel();
    const trainPanel=root.querySelector('#tp-df-partition-training');if(trainPanel&&!partitionAction)trainPanel.innerHTML=partitionTrainingPanel();
    if(partitionPoll)clearTimeout(partitionPoll);partitionPoll=null;
    if(result.items.some(j=>['queued','running'].includes(j.status))||training.items.some(j=>['queued','running','final_queued','final_running'].includes(j.status))){
      partitionPoll=setTimeout(()=>{if(epoch===partitionEpoch&&project===pid&&root.isConnected&&root.querySelector('#tp-df-partition-jobs'))refreshPartitionJobs().catch(()=>{});},2000);
    }
  }
  const partitionReserved=new Set(['sample_id','source_row','entity_id','decision_at','target_at','target','label_mature_at','feature_available_at']);
  function partitionTrainForm(detail,catalog){
    if(detail.rows<=20000||detail.identity.request.specification.anchor_kind!=='temporal'||catalog.items.find(x=>x.partitioned_view_id===detail.partitioned_view_id)?.status==='archived')return '<p class="muted small">此资产不符合大规模时序数值回归入口要求。</p>';
    return `<div class="tp-df-card" id="tp-df-large-train-form"><h4>大规模预测建模</h4><p>选择数值特征。自动模式在训练集内统计缺失、分布和相关性，比较均值基线、全特征与筛选特征Ridge、全量增量SGD及最多5万训练行的决策树；验证与最终留出全部评价。Ridge模式保留完整数值回归；时间边界必须含时区（例如 2025-06-01T00:00:00+08:00）。训练标签须在训练边界前成熟，验证标签须在最终边界前成熟。边界间未成熟样本单独计数。开发后另行确认最终评价。</p><div class="tp-df-line">${detail.columns.filter(x=>!partitionReserved.has(x)).map(x=>`<label><input type="checkbox" name="large-x" value="${h(x)}"> ${h(x)}</label>`).join('')}</div><div class="tp-df-line"><label>建模方式 <select name="large-mode"><option value="auto">自动诊断与模型比较</option><option value="ridge">Ridge 完整数值回归</option></select></label>${field('训练截止 / 验证起点','large-train-before','')}${field('最终留出起点','large-final-from','')}</div><details open><summary>统计诊断与泛化评价（自动模式）</summary><div class="tp-df-line"><label>特征比较 <select name="large-strategy"><option value="multi_strategy">Pearson、互信息、置换贡献及全特征</option><option value="pearson">Pearson 与全特征（快速）</option></select></label></div><p>可选：填写1–3个早于主训练截止的验证起点（逐行、按时间升序、含时区）。相邻起点形成独立验证窗口，每折重新训练并按合格验证行数汇总MAE。</p><textarea name="large-rolling" rows="3" placeholder="2025-02-01T00:00:00+08:00"></textarea><p>可选：填写需要独立泛化诊断的实体ID（逐行，最多64个）。诊断在主验证窗口内进行，在其余实体上独立训练和选模，再对留出实体评价，结果不改变主模型。已准备特征可能包含其已知历史。</p><textarea name="large-holdout-entities" rows="3" placeholder="实体ID"></textarea><small>统计检验仅为训练集探索，名义p值不代表时间相关数据中的确认性显著性。</small></details><div class="tp-df-line"><label>开发候选-折评价预算 <input name="large-budget" type="number" min="1" max="110" placeholder="可选；规划默认44"></label><button type="button" class="button" data-df="partition-train-agent" data-asset="${h(detail.partitioned_view_id)}">预算内生成建模计划</button></div><button type="button" class="button button-primary" data-df="partition-train-submit" data-asset="${h(detail.partitioned_view_id)}">确认并提交开发训练</button> <button type="button" class="button" data-df="partition-train-plan" data-asset="${h(detail.partitioned_view_id)}">预检并获取建模建议</button><p id="tp-df-large-plan" class="muted small"></p><small>支持20,001–1,000,000行、最多32列。自动模式仅对空白X用训练均值填补，Y不填补；全缺失和常数训练列不参与拟合。相同特征配方只允许一个留出声明，不能通过重新分区反复选参。</small></div>`;
  }
  function partitionCandidateName(m){const subsets={all:'全特征',selected:'Pearson筛选',mi:'互信息筛选',permutation:'置换贡献筛选'};return m.kind==='mean'?'均值基线':m.kind==='sgd'?'增量 SGD':m.kind==='tree'?`受限样本决策树 ${subsets[m.subset]||''}`:`Ridge ${subsets[m.subset]||''} α=${m.alpha}`;}
  function partitionAdvancedEvidence(d){
    const e=d.statistical_evidence,r=d.rolling_validation,g=d.entity_validation;
    const labels={pearson:'Pearson',spearman:'Spearman',welch_t:'Welch t检验',ks_2sample:'双样本KS',chi_square:'卡方独立性'};
    const pvalue=v=>v===null||v===undefined?'—':Number(v).toExponential(3);
    const stat=e?`<details><summary>高级统计证据与特征消融</summary><p>训练样本 ${h(e.sample_rows)} 行；互信息样本 ${h(e.mi_sample_rows)} 行；训练内置换拟合/探查 ${h(e.permutation_fit_rows)}/${h(e.permutation_probe_rows)} 行。名义p值依赖独立样本假设，时间/实体相关、分箱和并列值会限制推断；Holm校正${h(e.test_family_size)}项检验，不以p值删特征。</p><div class="tp-df-table"><table class="data-table"><thead><tr><th>特征</th><th>观测配对</th><th>互信息(nats)</th><th>置换MAE增量</th><th>检验/效应/名义p/Holm p</th></tr></thead><tbody>${e.features.map(f=>`<tr><td>${h(f.feature)}</td><td>${h(f.observed_pairs)}</td><td>${num(f.mutual_information_nats)}</td><td>${num(f.permutation_mae_increase)}</td><td>${f.tests.map(t=>`${h(labels[t.test]||t.test)} ${h(t.effect_name)}=${num(t.effect)} · ${pvalue(t.p_nominal)} / ${pvalue(t.p_holm_nominal)}`).join('<br>')||'不满足检验条件'}${f.skipped.length?`<small>${h(f.skipped.join('；'))}</small>`:''}</td></tr>`).join('')}</tbody></table></div><p>同主验证集消融（负值为改善）：</p><div class="tp-df-table"><table class="data-table"><thead><tr><th>候选</th><th>特征</th><th>全特征MAE</th><th>子集MAE</th><th>差值</th></tr></thead><tbody>${d.strategy_comparison.map(c=>`<tr><td>${h(c.candidate_id)}</td><td>${h(c.features.join('、'))}</td><td>${num(c.full_mae)}</td><td>${num(c.subset_mae)}</td><td>${num(c.subset_minus_full_mae)}</td></tr>`).join('')}</tbody></table></div></details>`:'';
    const rolling=r?`<details open><summary>滚动时间评价（${h(r.folds.length)}折）</summary><p>每折独立拟合；按合格验证行数汇总MAE选择同一候选策略。最后一折模型直接冻结，不使用其验证标签重新拟合。</p><div class="tp-df-table"><table class="data-table"><thead><tr><th>起点</th><th>验证截止</th><th>训练</th><th>验证</th><th>未成熟排除</th><th>优胜策略本折特征</th></tr></thead><tbody>${r.folds.map(f=>`<tr><td>${h(f.train_before)}</td><td>${h(f.validation_before)}</td><td>${h(f.membership.train)}</td><td>${h(f.membership.validation)}</td><td>${h(f.membership.embargo_train+f.membership.embargo_validation)}</td><td>${h((f.candidates.find(c=>c.id===r.selected_id)?.features||[]).join("、")||"均值基线")}</td></tr>`).join('')}</tbody></table></div><div class="tp-df-table"><table class="data-table"><thead><tr><th>候选策略</th><th>汇总MAE</th><th>逐折MAE</th><th>最差折MAE</th></tr></thead><tbody>${r.comparison.map(c=>`<tr><td>${h(c.id)}${c.id===r.selected_id?'（选中）':''}</td><td>${num(c.pooled_mae)}</td><td>${c.fold_mae.map(num).join(' / ')}</td><td>${num(c.worst_fold_mae)}</td></tr>`).join('')}</tbody></table></div>${r.excluded_candidate_ids.length?`<p>部分折未完成的候选不参与汇总：${h(r.excluded_candidate_ids.join('、'))}</p>`:''}</details>`:'';
    const entity=g?`<details open><summary>跨实体独立诊断</summary><p>留出实体：${h(g.entities.join('、'))}；独立选择策略 ${h(g.selected_policy)}，其余实体选模验证 ${h(g.selection_validation.rows)} 行（MAE ${num(g.selection_validation.mae)}），训练 ${h(g.membership.train)} 行，排除留出实体训练行 ${h(g.membership.excluded_entity_train)}；验证 ${h(g.membership.validation)} 行，MAE ${num(g.validation.mae)}，均值基线 MAE ${num(g.mean_baseline.mae)}。</p><p>留出实体不参与该诊断的训练和选模，诊断不改变主模型。已准备特征可能包含已知历史或跨实体数据，不能等同于完全冷启动。</p></details>`:'';
    return stat+rolling+entity;
  }
  function partitionDiagnostics(d){
    if(!d.diagnostics)return '';
    return `<details><summary>训练集统计诊断与特征筛选</summary><p>精确缺失计数与均值；相关性为训练均值填补后 Pearson。分位数、偏度、尾部/IQR 比为 ${h(d.diagnostic_sample_rows)} 行固定随机样本的描述性指标，非显著性检验。</p><p>排序：${h(d.ranking.join('、')||'无可用特征')}；筛选组：${h(d.selected_features.join('、')||'无')}</p><div class="tp-df-table"><table class="data-table"><thead><tr><th>特征</th><th>缺失率%</th><th>均值</th><th>标准差</th><th>相关性</th><th>P01 / 中位 / P99</th><th>偏度</th><th>尾部/IQR</th><th>状态</th></tr></thead><tbody>${d.diagnostics.map(f=>`<tr><td>${h(f.feature)}</td><td>${num(f.missing_rate*100)}</td><td>${num(f.observed_mean)}</td><td>${num(f.observed_std)}</td><td>${num(f.imputed_pearson_with_target)}</td><td>${f.sample_quantiles?[f.sample_quantiles.p01,f.sample_quantiles.median,f.sample_quantiles.p99].map(num).join(' / '):'—'}</td><td>${num(f.sample_skewness)}</td><td>${num(f.sample_tail_to_iqr)}</td><td>${h(f.eligible?'可用':f.exclusion_reason==='all_missing'?'训练集全缺失':'训练集常数')}</td></tr>`).join('')}</tbody></table></div>${d.feature_comparison.length?`<p>筛选组减全特征组验证 MAE（负值代表改善）：${d.feature_comparison.map(c=>`α=${h(c.alpha)}: ${num(c.selected_minus_full_mae)}`).join('；')}</p>`:''}${d.skipped_candidates.length?`<p>未完成候选：${h(d.skipped_candidates.map(c=>c.id+' · '+c.reason).join('；'))}</p>`:''}</details>`;
  }
  // Client-side configuration only: never transmit local paths or credentials,
  // open a database, or fetch a user-supplied URL from the web process.
  function sourceConfig(input){
    const kind=input.kind, id=/^[A-Za-z_][A-Za-z0-9_]*$/;
    if(!['directory','http','sqlite'].includes(kind))throw Error('请选择数据接入类型');
    const pairs=input.mapping.split(/\r?\n/).filter(x=>x.trim()).map(line=>{const i=line.indexOf('=');if(i<1||line.indexOf('=',i+1)>=0)throw Error('每行使用 输出字段=源字段');return [line.slice(0,i).trim(),line.slice(i+1).trim()];});
    if(!pairs.length||pairs.length>512||pairs.some(([a,b])=>!a||!b||['__proto__','constructor','prototype'].includes(a)||/^[0-9]+$/.test(a))||new Set(pairs.map(x=>x[0])).size!==pairs.length||new Set(pairs.map(x=>x[1])).size!==pairs.length)throw Error('字段映射不能为空、重复或使用纯数字输出字段');
    const columns=Object.fromEntries(pairs),primary_key=input.keys.split(',').map(x=>x.trim()).filter(Boolean);
    if(!primary_key.length||new Set(primary_key).size!==primary_key.length||primary_key.some(k=>!Object.hasOwn(columns,k)))throw Error('主键必须为唯一的输出字段');
    const result={kind,columns,primary_key};
    if(kind!=='http'){if(!input.path.trim())throw Error('填写管理员本机路径');result.path=input.path.trim();}
    if(kind==='directory'){
      const pattern=input.pattern.trim()||'*.csv';if(/[\\/]/.test(pattern)||pattern.includes('..')||!pattern.endsWith('.csv'))throw Error('仅支持平面 CSV 文件匹配');result.pattern=pattern;
    }else{
      const cursor=input.cursor.trim(),initial=Number(input.initial);if(!Object.values(columns).includes(cursor)||!/^(-1|[0-9]+)$/.test(input.initial.trim())||!Number.isSafeInteger(initial)||initial< -1)throw Error('增量水位必须是已映射源字段，初始值须为安全整数');result.cursor_field=cursor;result.initial_cursor=initial;
      if(kind==='sqlite'){if(!id.test(input.table.trim())||!Object.values(columns).every(v=>id.test(v)))throw Error('SQLite 仅允许普通表和列标识符');result.table=input.table.trim();}
      else{const url=new URL(input.url.trim());if(!url.hostname||url.username||url.password||url.search||url.hash||!(url.protocol==='https:'||(url.protocol==='http:'&&['localhost','127.0.0.1','[::1]'].includes(url.hostname))))throw Error('HTTP 接入要求 HTTPS（回环测试除外），不允许内嵌凭据、查询或片段');result.url=input.url.trim();if(input.token.trim()){if(!id.test(input.token.trim()))throw Error('仅填写环境变量名称');result.token_env=input.token.trim();}}
    }
    return result;
  }
  function sourceConfigPanel(){return `<details class="tp-df-card"><summary>数据接入配置（管理员本地采集）</summary><p>选择来源并填写字段映射，下载 source.json。配置仅在当前浏览器生成，不上传路径或凭据。管理员在有数据访问权限的机器执行采集；采集后将 data.csv 导入数据管理，完成审核及发布。</p><div class="tp-df-line"><label>来源<select name="forecast-capture-kind"><option value="directory">CSV目录</option><option value="http">HTTP分页接口</option><option value="sqlite">SQLite只读表</option></select></label>${field('本机目录或数据库路径','forecast-capture-path','')}${field('CSV模式（目录）','forecast-capture-pattern','*.csv')}${field('接口地址（HTTP）','forecast-capture-url','')}${field('令牌环境变量（可空）','forecast-capture-token','')}${field('表名（SQLite）','forecast-capture-table','')}${field('增量源字段（HTTP/SQLite）','forecast-capture-cursor','')}${field('初始整数水位','forecast-capture-initial','0')}${field('输出主键（逗号分隔）','forecast-capture-keys','')}</div><label class="field">字段映射（逐行：输出字段=源字段）<textarea name="forecast-capture-mapping" rows="4" placeholder="entity_id=code&#10;value=amount"></textarea></label><button type="button" class="button" data-df="forecast-config-download">核对并下载配置</button><p><code>python scripts/prepare_source_snapshot.py --config source.json --output snapshot_001</code></p><a href="/projects/${u(pid)}/data">打开数据管理，导入待审核快照</a><p data-forecast-config-status aria-live="polite"></p></details>`;}
  function downloadSourceConfig(config){const url=URL.createObjectURL(new Blob([JSON.stringify(config,null,2)+'\n'],{type:'application/json'}));const link=document.createElement('a');link.href=url;link.download='source.json';document.body.append(link);try{link.click();}finally{link.remove();setTimeout(()=>URL.revokeObjectURL(url),0);}}
  async function capturedReceipt(file){
    if(!file||file.size>1024*1024)throw Error('请选择1 MiB以内的 connector.json');
    if(!globalThis.crypto?.subtle)throw Error('当前浏览器不支持本地 SHA256，请由管理员提供凭证 JSON');
    const raw=await file.arrayBuffer(),receipt=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(raw));
    if(receipt?.format!=='source-candidate-v1'||receipt.status!=='awaiting_import_and_semantic_review'||!['directory','http','sqlite'].includes(receipt.kind)||!Number.isInteger(receipt.output_rows)||receipt.output_rows<0||receipt.output_rows>1000000||!(/^[a-f0-9]{64}$/).test(receipt.data_sha256||'')||Object.hasOwn(receipt,'connector_receipt_sha256'))throw Error('不是采集工具生成的原始 connector.json');
    const sha=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',raw)),x=>x.toString(16).padStart(2,'0')).join('');return {receipt,connector_receipt_sha256:sha};
  }
  const comparisonPreviews=new WeakMap();
  function maintenancePanel(r){return `<div class="tp-df-card"><h5>人工维护审阅</h5><p>保留证据及理由。只有已登记使用版本与现用对照一致、前瞻记录覆盖充分且候选MAE改善，才可通过此处切换使用版本；已排队任务及周期计划不变。</p><div class="tp-df-line"><label>使用版本<select name="forecast-maintenance-slot"><option value="">请选择</option>${modelUseSlots.map(v=>`<option value="${h(v.name)}" data-revision="${h(v.revision)}">${h(v.name)} · r${h(v.revision)}</option>`).join('')}</select></label>${field('审阅原因（至少12字）','forecast-maintenance-note','')}<button type="button" class="button" data-df="forecast-maintenance-retain">记录并保留</button><button type="button" class="button" data-df="forecast-maintenance-switch" ${r.recommendation!=='review_candidate'||r.matched<30||r.coverage<.8?'disabled':''}>确认候选版本</button><button type="button" class="button" data-df="forecast-maintenance-history">维护记录</button></div><div data-forecast-maintenance-status aria-live="polite"></div></div>`;}
  function forecastPanel(){
    return card('冻结模型预测与实际值监测',`<p>选择已完成评价的冻结模型版本，审核新的已发布数据；沿用训练时的特征配方和时点规则，不重新拟合。可立即执行或指定一次执行时间（数据版本固定，不自动拉取新数据）。</p><button type="button" class="button" data-df="forecast-load">读取冻结模型与预测任务</button><div id="tp-df-forecast-workspace"></div>`);
  }
  function forecastWorkspace(models,jobs,slots,cycles=[]){
    return `<section class="tp-df-card"><h4>1. 选择预测模型</h4><p>命名使用版本可显式切换、回退；不会自动训练、发布或改变已排队任务。</p><div class="tp-df-line"><label>已登记使用版本<select name="forecast-slot"><option value="">请选择</option>${slots.map(v=>`<option value="${h(v.name)}">${h(v.name)} · r${h(v.revision)} · ${h(v.model_job_id.slice(0,12))}</option>`).join('')}</select></label><button type="button" class="button" data-df="forecast-use-slot">使用此版本</button><button type="button" class="button" data-df="forecast-slot-history">历史与回退</button><button type="button" class="button" data-df="forecast-review-history">维护审阅记录</button></div><div data-forecast-slot-history></div><div class="tp-df-line">${field('使用名称（字母、数字、下划线）','forecast-use-name','')}${field('选择/切换原因（至少12字）','forecast-use-note','')}<button type="button" class="button" data-df="forecast-save-slot">登记所选冻结模型</button></div><div class="tp-df-line"><label class="field">冻结模型<select name="forecast-model"><option value="">请选择模型版本</option>${models.map(m=>`<option value="${h(m.model_job_id)}" data-sha="${h(m.model_sha256)}">${h(m.target_column)} · ${h(m.model_job_id.slice(0,12))} · ${h(m.model_sha256.slice(0,12))}${m.has_target_clock?'':'（无目标时点）'}</option>`).join('')}</select></label></div></section><section class="tp-df-card"><h4>2. 准备新数据</h4>${sourceConfigPanel()}<div class="tp-df-line"><label class="field">新锚点资产<select name="forecast-asset"><option value="">请选择已发布版本</option>${available.map(a=>`<option value="${h(a.asset_id)}" data-version="${h(a.version_id)}">${h(a.name||a.display_name||a.asset_id)} · ${h(a.version_id.slice(0,12))}</option>`).join('')}</select></label>${field('兼容审核说明（至少12字）','forecast-review','')}</div><button type="button" class="button" data-df="forecast-review">审核新锚点并生成数据集合</button></section><section class="tp-df-card"><h4>3. 核对预测范围并提交</h4><div class="tp-df-line">${field('新数据集合 ID','forecast-bundle','')}${field('决策起点（含，带时区）','forecast-start','')}${field('决策终点（不含，带时区）','forecast-end','')}${field('数据截止 as_of（带时区）','forecast-asof','')}${field('一次执行时间（可空，带时区）','forecast-run-at','')}</div><label class="field">替换源审核说明（JSON，别名到说明）<textarea name="forecast-replacements" rows="2">{}</textarea></label><button type="button" class="button" data-df="forecast-preflight">检查数据成员与模型版本</button> <button type="button" class="button button-primary" data-df="forecast-submit">确认并提交预测</button><p data-forecast-status class="helper" aria-live="polite"></p></section><div data-forecast-cycles>${cyclePanel(cycles)}</div><h4>4. 预测任务与实际值监测</h4><div class="tp-df-table"><table class="data-table"><thead><tr><th>任务</th><th>状态</th><th>执行时间</th><th>进度/错误</th><th>操作</th></tr></thead><tbody>${jobs.map(j=>`<tr><td>${h(j.job_id.slice(0,12))}</td><td>${h(j.status)}</td><td>${h(j.run_at)}</td><td>${h(j.phase)} ${h(j.done)}/${h(j.total)} ${h(j.error||'')}</td><td>${j.status==='succeeded'?`<button class="button" data-df="forecast-open" data-job="${h(j.job_id)}">查看预测</button>`:j.status==='queued'?`<button class="button" data-df="forecast-cancel" data-job="${h(j.job_id)}">取消排队</button>`:j.status==='failed'?`<button class="button" data-df="forecast-retry" data-job="${h(j.job_id)}">重试</button>`:''}</td></tr>`).join('')}</tbody></table></div>${comparisonPanel(jobs)}<div data-forecast-result></div>`;
  }
  function comparisonPanel(jobs){
    const options=jobs.filter(j=>j.status==='succeeded'&&j.result?.manifest_sha256).map(j=>`<option value="${h(j.job_id)}" data-sha="${h(j.result.manifest_sha256)}">${h(j.job_id.slice(0,12))} · 模型 ${h(j.request.model_job_id.slice(0,12))}</option>`).join('');
    return `<details class="tp-df-card"><summary>新旧模型同条件对照</summary><p>选择使用相同已审核数据、决策窗口、截止时点的两个模型预测任务。仅比较两边已登记且一致的实际值。不会自动切换模型。</p><div class="tp-df-line"><label>现用模型预测<select name="forecast-compare-reference"><option value="">请选择</option>${options}</select></label><label>候选模型预测<select name="forecast-compare-candidate"><option value="">请选择</option>${options}</select></label>${field('评价截止（带时区）','forecast-compare-asof',new Date().toISOString())}<button class="button" data-df="forecast-compare">计算对照证据</button></div><div data-forecast-comparison aria-live="polite"></div></details>`;
  }
  function comparisonResult(r){
    const labels={insufficient_paired_actuals:'共同实际值不足',review_retrospective_evidence:'回顾性证据，需进一步前瞻验证',review_candidate:'建议人工审阅候选模型',retain_reference_pending_review:'暂保留现用模型'};
    const columns=['mae','rmse','wape','bias'];
    return `<p><strong>${h(labels[r.recommendation]||r.recommendation)}</strong> · 共同实际值 ${h(r.matched)}/${h(r.rows)}，覆盖率 ${num(r.coverage*100)}%。预测发布早于实际值可用时点的配对证据 ${h(r.prospective_evidence_rows)} 条。仅用于人工模型维护。</p><div class="tp-df-table"><table class="data-table"><thead><tr><th>模型</th>${columns.map(x=>`<th>${h(x.toUpperCase())}</th>`).join('')}</tr></thead><tbody>${[['现用',r.reference],['候选',r.candidate]].map(([n,m])=>`<tr><td>${n}</td>${columns.map(x=>`<td>${num(x==='wape'&&m[x]!==null?m[x]*100:m[x])}${x==='wape'&&m[x]!==null?'%':''}</td>`).join('')}</tr>`).join('')}</tbody></table></div><p>候选 MAE 差值 ${num(r.candidate_minus_reference_mae)}；逐样本改善/持平/变差 ${h(r.candidate_wins)}/${h(r.ties)}/${h(r.candidate_losses)}。证据摘要 <code>${h(r.comparison_sha256)}</code></p>`;
  }
  function cyclePanel(cycles,selected=''){
    return `<details class="tp-df-card"><summary>周期预测与数据版本登记</summary><p>选择上方冻结模型。周期采用 UTC 固定秒间隔；每次预测上一完整间隔，可设数据滞后。先创建计划，再登记已审核数据集合。到期仅使用当时已登记的最新版本；缺少成员会记录阻断。</p><div class="tp-df-line">${field('计划名称','forecast-cycle-name','')}${field('首次执行时间（带时区）','forecast-cycle-first','')}${field('周期分钟数（整数）','forecast-cycle-minutes','1440')}${field('数据滞后分钟数','forecast-cycle-lag','0')}${field('每周期最少成员','forecast-cycle-min-rows','1')}<button type="button" class="button" data-df="forecast-cycle-create">创建周期计划</button></div><div class="tp-df-line"><label>周期计划<select name="forecast-cycle-id"><option value="">请选择</option>${cycles.map(x=>`<option value="${h(x.cycle_id)}" ${x.cycle_id===selected?'selected':''}>${h(x.request.name)} · ${x.paused?'已暂停':'运行中'} · ${h(x.next_run_at)}</option>`).join('')}</select></label><button type="button" class="button" data-df="forecast-cycle-register">登记上方已审核数据集合</button><button type="button" class="button" data-df="forecast-cycle-history">版本及执行历史</button><button type="button" class="button" data-df="forecast-runtime-status">运行状态与积压</button></div><div class="tp-df-table"><table class="data-table"><thead><tr><th>周期计划</th><th>固定模型摘要</th><th>下次执行</th><th>操作</th></tr></thead><tbody>${cycles.map(x=>`<tr><td>${h(x.request.name)}</td><td>${h(x.request.model_sha256.slice(0,12))}</td><td>${h(x.next_run_at)}</td><td><button type="button" class="button" data-df="forecast-cycle-state" data-cycle="${h(x.cycle_id)}" data-revision="${h(x.revision)}" data-paused="${x.paused?'false':'true'}">${x.paused?'恢复':'暂停'}</button></td></tr>`).join('')}</tbody></table></div><p>暂停期间不新建任务；恢复后逐个处理原定时点。已提交预测保持不变。数据更新需继续经过导入、审核、发布和登记；不自动连接业务数据库。</p><div class="tp-df-line">${field('来源别名','forecast-capture-alias','source')}<label>接入凭证文件<input type="file" name="forecast-capture-file" accept=".json,application/json"></label><button type="button" class="button" data-df="forecast-capture-import">读取并核对摘要</button></div><p data-forecast-capture-status aria-live="polite"></p><label class="field">可选：数据接入凭证 JSON（别名→receipt、connector_receipt_sha256）<textarea name="forecast-capture-receipts" rows="3" placeholder="{}"></textarea><small>核验已审核数据摘要；如经过正式标准化，追溯已发布的源及输出凭证。</small></label><div data-runtime-status aria-live="polite"></div><div data-cycle-history aria-live="polite"></div><details><summary>跨周期误差监测</summary><p>选择上方计划，输入首末执行时点（含），必须与周期对齐。未发布的周期会显示为证据缺口。</p><div class="tp-df-line">${field('首执行时点','forecast-cycle-mon-first','')}${field('末执行时点','forecast-cycle-mon-last','')}${field('评价截止','forecast-cycle-mon-asof',new Date().toISOString())}${field('近期目标窗口终点','forecast-cycle-mon-end','')}${field('窗口分钟数','forecast-cycle-mon-minutes','1440')}<button class="button" data-df="forecast-cycle-monitor">跨周期监测</button></div><p>每窗口默认至少30条实际值、80%覆盖，MAE退化阈值1.25倍。</p><div data-cycle-monitor-result></div></details></details>`;
  }
  async function refreshCycles(host,selected=''){
    const panel=host.querySelector('[data-forecast-cycles]');const r=await api('/forecast-cycles');if(panel?.isConnected){panel.innerHTML=cyclePanel(r.items,selected);panel.querySelector('details').open=true;}
  }
  function monitorPanel(job,sha){
    return `<details><summary>数据漂移与滚动误差监测</summary><p>数据漂移对比训练集与本次全部预测特征。误差监测比较该预测资产的相邻等长目标时间窗口，并检查实际值登记时间和覆盖率。</p><div class="tp-df-line">${field('评价截止（带时区）','forecast-monitor-asof',new Date().toISOString())}${field('近期目标窗口终点（不含，带时区）','forecast-monitor-end','')}${field('窗口长度（分钟）','forecast-monitor-minutes','1440')}${field('每窗口最少实际值','forecast-monitor-min','30')}${field('最低覆盖率（0–1）','forecast-monitor-coverage','0.8')}${field('MAE退化倍数','forecast-monitor-ratio','1.25')}<button class="button" data-df="forecast-monitor" data-job="${h(job)}" data-sha="${h(sha)}">计算监测证据</button></div><div data-forecast-monitor-result aria-live="polite"></div></details>`;
  }
  function monitorResult(r){
    const status={review_retraining:'建议人工审阅并评估重训',review_data_drift:'建议检查数据漂移',monitor:'继续监测',insufficient_actuals:'实际值不足',insufficient_cycle_slots:'周期执行证据不完整'};
    const table=(title,rows)=>`<h5>${title}</h5><div class="tp-df-table"><table class="data-table"><thead><tr><th>范围</th><th>前窗回填/总量</th><th>近窗回填/总量</th><th>前窗MAE</th><th>近窗MAE</th><th>近窗Bias</th><th>状态</th></tr></thead><tbody>${rows.map(x=>`<tr><td>${h(x.entity_id||'全部')}</td><td>${h(x.previous.matched)}/${h(x.previous.rows)}</td><td>${h(x.recent.matched)}/${h(x.recent.rows)}</td><td>${num(x.previous.mae)}</td><td>${num(x.recent.mae)}</td><td>${num(x.recent.bias)}</td><td>${x.deteriorated?'退化':x.sufficient?'未触发':'证据不足'}</td></tr>`).join('')}</tbody></table></div>`;
    return `<p><strong>${h(status[r.recommendation]||r.recommendation)}</strong>。证据摘要 ${h(r.monitor_sha256.slice(0,16))}。该建议不自动训练或部署模型。</p>${r.cycle_slots?`<p>执行时点 ${h(r.cycle_slots.length)} 个；已发布 ${h(r.assets.length)} 个。各资产漂移标记：${h(r.flagged_features.join('、')||'无')}。未发布时点：${h(r.cycle_slots.filter(x=>x.status!=='published').map(x=>x.due_at+' '+x.status).join('；')||'无')}</p>`:''}${table('滚动窗口',[r.overall])}${table('分实体监测',r.entities)}<h5>特征分布变化</h5>${r.feature_drift?`<p>训练 ${h(r.feature_drift.reference_rows)} 行；预测 ${h(r.feature_drift.current_rows)} 行。KS为每特征最多4096条观测值抽样的 D 统计量；阈值为探索性规则。</p><div class="tp-df-table"><table class="data-table"><thead><tr><th>特征</th><th>PSI</th><th>KS D</th><th>缺失率变化（百分点）</th><th>信号</th></tr></thead><tbody>${r.feature_drift.items.map(x=>`<tr><td>${h(x.feature)}</td><td>${num(x.psi)}</td><td>${num(x.ks_d)}</td><td>${num(x.missing_rate_change*100)}</td><td>${h(x.flags.join('、')||'—')}</td></tr>`).join('')}</tbody></table></div>`:r.asset_drift?'<p>跨周期仅汇总各资产已有漂移标记，不合并KS或PSI。</p>':'<p>历史预测资产没有此训练集漂移证据；保留原资产，不重新执行预测。</p>'}`;
  }
  function trendPanel(prefix,job,sha,entity='',start='',end='',axis='target'){
    return `<section class="tp-df-card" data-trend-form><h4>全量时间趋势</h4><p>按UTC时间分桶；显示所有预测均值，并仅在已匹配实际值的相同样本上比较实际和预测。默认跨实体样本均值；销量或工单等可加数量选择合计，必须使用目标时点，拒绝重复实体/目标。</p><div class="tp-df-line">${field('实体ID（可空）','trend-entity',entity)}${field('起点（含，带时区）','trend-start',start)}${field('终点（不含，带时区）','trend-end',end)}<label>时点<select name="trend-axis"><option value="decision" ${axis==='decision'?'selected':''}>决策时点</option><option value="target" ${axis==='target'?'selected':''}>目标时点</option></select></label><label>聚合<select name="trend-aggregation"><option value="mean">均值（价格、温度等）</option><option value="sum">数量合计（确认可加）</option></select></label><label>周期<select name="trend-bucket"><option value="month">月</option><option value="week">周</option><option value="day">日</option></select></label><button type="button" class="button" data-df="${prefix}-trend" data-job="${h(job)}" data-sha="${h(sha)}">计算全量趋势</button></div><div data-trend-output aria-live="polite"></div></section>`;
  }
  function renderTrend(q){
    const m=q.summary,items=q.items,isSum=q.aggregation==='sum',label=isSum?'合计':'均值',keys=isSum?['sum_prediction','sum_paired_prediction','sum_actual']:['mean_prediction','mean_paired_prediction','mean_actual'];
    const values=items.flatMap(r=>keys.map(k=>r[k]).filter(v=>Number.isFinite(v)));const lo=values.length?Math.min(...values):0,hi=values.length?Math.max(...values):1;
    const time=r=>Date.parse((r.period.length===7?r.period+'-01':r.period)+'T00:00:00Z');const t0=items.length?time(items[0]):0,t1=items.length?time(items.at(-1)):0;
    const dot=(key,color)=>items.map(r=>Number.isFinite(r[key])?`<circle cx="${15+(time(r)-t0)*570/Math.max(1,t1-t0)}" cy="${120-105*(r[key]-lo)/(hi-lo||1)}" r="2" fill="${color}"><title>${h(r.period)} ${h(num(r[key]))}</title></circle>`:'').join('');
    return `<p>匹配范围 ${h(m.rows)} 条；已回填/有标签 ${h(m.matched)} 条；MAE ${num(m.mae)} · RMSE ${num(m.rmse)} · WAPE ${num(m.wape===null?null:m.wape*100)}%。无所选时点记录（实体范围，未应用时间筛选）${h(q.missing_clock_rows)} 条。</p>${items.length?`<svg role="img" aria-label="全量时间分桶${label}" viewBox="0 0 600 145" style="width:100%;max-height:260px">${dot(keys[0],'#94a3b8')}${dot(keys[1],'#367ac6')}${dot(keys[2],'currentColor')}<text x="15" y="138" font-size="10" fill="currentColor">${h(items[0].period)}</text><text x="585" y="138" text-anchor="end" font-size="10" fill="currentColor">${h(items.at(-1).period)}</text></svg><small>灰色：全部预测${label}；蓝色：成对预测${label}；前景色：成对实际${label}。误差仍为逐行指标。仅展示有数据的时桶，不插值。</small>`:'<p>无符合筛选的记录。</p>'}<details><summary>全部 ${h(items.length)} 个时桶与分组误差</summary><div class="tp-df-table"><table class="data-table"><thead><tr><th>时桶</th><th>样本</th><th>成对</th><th>全部预测${label}</th><th>成对预测</th><th>实际</th><th>MAE</th></tr></thead><tbody>${items.map(r=>`<tr><td>${h(r.period)}</td><td>${h(r.rows)}</td><td>${h(r.matched)}</td><td>${num(r[keys[0]])}</td><td>${num(r[keys[1]])}</td><td>${num(r[keys[2]])}</td><td>${num(r.mae)}</td></tr>`).join('')}</tbody></table></div></details>`;
  }
  async function loadTrend(btn,path){const form=btn.closest('[data-trend-form]'),out=form.querySelector('[data-trend-output]');const params=trendParams(form),token={},context=trendContext,project=pid,assetSha=btn.dataset.sha;invalidateTrend(form);trendRequests.set(form,token);await closeTrendNative();const valid=()=>project===pid&&trendCurrent(form,token,params,context);if(!valid())return;out.textContent='正在核验并聚合全部匹配记录…';try{const r=await api(path+'/trend?'+new URLSearchParams(params));if(valid()&&out.isConnected){if(r.manifest_sha256!==assetSha)throw Error('趋势资产摘要不一致');out.innerHTML=renderTrend(r)+`<p><button type="button" class="button" data-df="trend-native">打开原生 BI（时桶汇总）</button> <button type="button" class="button" data-df="trend-native-close">关闭 BI</button> <a download="forecast-trend.arrow" href="${h('/api/v1'+base()+path+'/trend/arrow?'+new URLSearchParams({...params,expected_sha256:r.trend_sha256}))}">下载核验汇总 Arrow</a></p><p class="muted small">原生 BI 仅载入当前最多2000个时桶；全量原始记录仍在签名索引中。回填或筛选变化后重新计算。</p><div data-trend-perspective></div>`;trendSnapshots.set(form,{path,params,sha:r.trend_sha256});}}catch(e){if(valid()&&out.isConnected){out.textContent=e.message;throw e;}}}
  async function openTrendNative(btn){const form=btn.closest('[data-trend-form]'),snap=trendSnapshots.get(form);if(!snap)throw Error('请重新计算趋势');const current=trendParams(form),context=trendContext,project=pid;if(JSON.stringify(current)!==JSON.stringify(snap.params))throw Error('筛选条件已改变，请重新计算趋势');const mount=window.TimePilotResultWorkbench?.mountTrendNative;if(!mount)throw Error('原生 BI 加载入口不可用');await closeTrendNative();if(!form.isConnected||project!==pid||context!==trendContext||trendSnapshots.get(form)!==snap||JSON.stringify(trendParams(form))!==JSON.stringify(snap.params))return;const owner={};nativeTrendActive=owner;try{await mount(form.querySelector('[data-trend-perspective]'),async signal=>{const r=await fetch('/api/v1/projects/'+u(project)+'/data-foundation'+snap.path+'/trend/arrow?'+new URLSearchParams({...snap.params,expected_sha256:snap.sha}),{signal,cache:'no-store'});if(!r.ok){const e=await r.json().catch(()=>null);throw Error(String(e?.detail||('原生 Arrow 读取失败：'+r.status)));}if(r.headers.get('X-Trend-SHA256')!==snap.sha||!r.headers.get('Content-Type')?.startsWith('application/vnd.apache.arrow.stream'))throw Error('趋势 Arrow 凭据不一致');const bytes=await r.arrayBuffer();if(bytes.byteLength>8*1024*1024)throw Error('趋势 Arrow 超出8 MiB');return bytes;});}catch(e){if(nativeTrendActive===owner){nativeTrendActive=null;throw e;}}}
  // Strict UTF-8 CSV parsing. Quoted identifiers and leading zeroes are text;
  // no spreadsheet formula evaluation or inferred date/identifier conversion.
  function parseBusinessActualCsv(raw){
    if(typeof raw!=='string'||raw.length>8*1024*1024)throw Error('CSV 超过8 MiB');
    const text=raw.replace(/^\uFEFF/,''),rows=[];let row=[],field='',quoted=false,closed=false;
    const push=()=>{row.push(field);field='';closed=false;};const finish=()=>{push();if(row.some(v=>v!==''))rows.push(row);row=[];if(rows.length>5001)throw Error('每批最多5000条');};
    for(let i=0;i<text.length;i++){const c=text[i];if(quoted){if(c==='"'){if(text[i+1]==='"'){field+='"';i++;}else{quoted=false;closed=true;}}else field+=c;continue;}if(c==='"'){if(field||closed)throw Error('CSV 引号位置错误');quoted=true;}else if(c===','){push();}else if(c==='\r'||c==='\n'){if(c==='\r'&&text[i+1]==='\n')i++;finish();}else{if(closed)throw Error('CSV 引号后存在额外字符');field+=c;}}
    if(quoted)throw Error('CSV 引号未闭合');if(row.length||field||closed)finish();if(rows.length<2)throw Error('CSV 缺少数据行');
    const header=rows.shift(),required=['entity_id','target_at','actual','available_at'],optional=['business_key','decision_at'];if(new Set(header).size!==header.length||required.some(k=>!header.includes(k))||header.some(k=>![...required,...optional].includes(k)))throw Error('CSV 字段不符：entity_id,target_at,actual,available_at（可选 business_key,decision_at）');
    return rows.map((r,i)=>{if(r.length!==header.length)throw Error('第'+(i+2)+'行列数不符');const d=Object.fromEntries(header.map((k,j)=>[k,r[j]]));if(!d.actual.trim()||!Number.isFinite(Number(d.actual)))throw Error('第'+(i+2)+'行实际值非法');d.actual=Number(d.actual);for(const k of optional)if(d[k]==='')delete d[k];return d;});
  }
  const businessPreviews=new WeakMap();
  const actualRevisionPreviews=new WeakMap();
  function revisionPanel(job,sha){
    return `<details><summary>修订已登记的实际值</summary><p>保留修订前记录和获知时间；既往评价截止时点的证据不变。先读取样本历史，再确认修改。</p><div class="tp-df-line">${field('样本ID','forecast-revision-sample','')}<button type="button" class="button" data-df="forecast-revision-load" data-job="${h(job)}" data-sha="${h(sha)}">读取当前证据</button></div><div data-actual-revision-history aria-live="polite"></div><div class="tp-df-line">${field('修订后的实际值','forecast-revision-value','')}${field('修订获知时间（带时区）','forecast-revision-known','')}${field('评价截止（带时区）','forecast-revision-asof',new Date().toISOString())}${field('来源凭据','forecast-revision-source','')}${field('修订原因（至少12字）','forecast-revision-reason','')}</div><button type="button" class="button" data-df="forecast-revision-submit" data-job="${h(job)}" data-sha="${h(sha)}" disabled>确认修订</button><p data-actual-revision-status aria-live="polite"></p></details>`;
  }
  function forecastResult(job,d,q){
    const url='/api/v1'+base()+'/partition-forecasts/'+u(job),m=q.monitoring;
    return `<h4>预测及实际值监测</h4><p>冻结版本 ${h(d.identity.model_sha256.slice(0,16))} · 发布时间 ${h(d.published_at)} · ${h(q.rows)}行。已回填 ${h(m.matched)}，待回填 ${h(m.pending)}，MAE ${num(m.mae)}，RMSE ${num(m.rmse)}，WAPE ${num(m.wape===null?null:m.wape*100)}%。实际值为用户提供的监测证据，不用于重新训练或最终留出评价。</p><div class="tp-df-table"><table class="data-table"><thead><tr><th>样本ID / 业务锚点</th><th>实体</th><th>决策时间</th><th>目标时间</th><th>预测</th><th>实际</th><th>残差</th></tr></thead><tbody>${q.items.map(r=>`<tr><td><code>${h(r.sample_id)}</code><small>${h(r.business_key)}</small></td><td>${h(r.entity_id)}</td><td>${h(r.decision_at)}</td><td>${h(r.target_at||'未声明')}</td><td>${num(r.prediction)}</td><td>${num(r.actual)}</td><td>${num(r.residual)}</td></tr>`).join('')}</tbody></table></div><p><button class="button" data-df="forecast-page" data-job="${h(job)}" data-offset="${Math.max(0,q.offset-q.limit)}" ${q.offset===0?'disabled':''}>上一页</button> <button class="button" data-df="forecast-page" data-job="${h(job)}" data-offset="${q.offset+q.limit}" ${q.offset+q.limit>=q.rows?'disabled':''}>下一页</button></p>${trendPanel('forecast',job,d.manifest_sha256)}${monitorPanel(job,d.manifest_sha256)}${revisionPanel(job,d.manifest_sha256)}<details><summary>下载预测数据与原始来源血缘</summary>${d.parts.map(p=>`<a download href="${h(url+'/parts/'+p.partition+'/data')}">分区${h(p.partition)}</a> / <a download href="${h(url+'/parts/'+p.partition+'/lineage')}">血缘</a>`).join(' · ')}</details><details><summary>实际值回填（最多5000条/批）</summary><p>样本ID来自上表，真实值成熟时间不得早于目标时点。无明确目标时点时禁止回填；确认后不覆盖既有值。</p>${field('实际值来源凭据','forecast-actual-source','')}${field('评价截止（带时区）','forecast-actual-asof','')}<label class="field">回填记录 JSON 数组<textarea name="forecast-actual-items" rows="4" placeholder='[{"sample_id":"样本ID","actual":123,"available_at":"2026-01-01T00:00:00Z"}]'></textarea></label><button class="button" data-df="forecast-actual" data-job="${h(job)}" data-sha="${h(d.manifest_sha256)}">确认回填</button></details><details><summary>按业务键回填（无需样本ID）</summary><p>按实体ID、目标时点精确匹配；多个预测起点对应同一目标时，须补充业务锚点或决策时点。先预检，再确认；批次有冲突时不写入任何值。</p>${field('实际值来源凭据','forecast-business-source','')}${field('评价截止（带时区）','forecast-business-asof','')}<label class="field">导入实际值CSV（UTF-8，最多5000行）<input type="file" name="forecast-business-file" accept=".csv,text/csv"></label><small>表头 entity_id,target_at,actual,available_at；可选 business_key,decision_at。标识符及带时区时点按文本保留。</small> <button type="button" class="button" data-df="forecast-business-import">读取CSV</button><label class="field">业务记录（可直接编辑JSON）<textarea name="forecast-business-items" rows="5" placeholder='[{"entity_id":"设备A","target_at":"2025-01-01T00:00:00Z","actual":123,"available_at":"2025-01-02T00:00:00Z"}]'></textarea></label><button type="button" class="button" data-df="forecast-business-preview" data-job="${h(job)}" data-sha="${h(d.manifest_sha256)}">预检匹配</button> <button type="button" class="button button-primary" data-df="forecast-business-submit" data-job="${h(job)}" data-sha="${h(d.manifest_sha256)}">确认回填</button><div data-forecast-business-status aria-live="polite"></div></details>`;
  }
  async function loadForecastWorkspace(host){
    if(!host)return;await closeTrendNative();const request=++forecastRequestSequence;const [models,jobs,slots,cycles]=await Promise.all([api('/partition-forecast-models'),api('/partition-forecasts'),api('/forecast-model-use'),api('/forecast-cycles')]);if(host.isConnected&&request===forecastRequestSequence){modelUseSlots=slots.items;host.innerHTML=forecastWorkspace(models.items,jobs.items,slots.items,cycles.items);}
  }
  async function loadForecastResult(host,job,offset=0,expectedSha=null){
    await closeTrendNative();const request=++forecastRequestSequence;const [d,q]=await Promise.all([api('/partition-forecasts/'+u(job)+'/manifest'),api('/partition-forecasts/'+u(job)+'/query?offset='+offset)]);if(host.isConnected&&request===forecastRequestSequence){if(d.manifest_sha256!==q.manifest_sha256||(expectedSha&&d.manifest_sha256!==expectedSha))throw Error('预测资产摘要不一致');host.querySelector('[data-forecast-result]').innerHTML=forecastResult(job,d,q);}
  }
  async function chooseForecastVersion(host,job,sha){
    if(!/^[a-f0-9]{64}$/.test(job)||!/^[a-f0-9]{64}$/.test(sha))throw Error('模型版本凭据不合法');
    const select=host.querySelector('[name="forecast-model"]');if(!select)throw Error('预测模型选择器未加载');
    let option=Array.from(select.options).find(x=>x.value===job&&x.dataset.sha===sha);
    if(!option){const m=await api('/partition-forecast-models/'+u(job));if(m.model_sha256!==sha||!select.isConnected)throw Error('模型版本摘要不一致');option=document.createElement('option');option.value=m.model_job_id;option.dataset.sha=m.model_sha256;option.textContent=m.target_column+' · '+job.slice(0,12)+' · '+sha.slice(0,12);select.append(option);}
    select.value=job;host.querySelector('[name="forecast-bundle"]').value='';host.querySelector('[name="forecast-replacements"]').value='{}';
  }
  function partitionResultPanel(){
    if(!partitionResult)return '';
    const {job,manifest,q,filters}=partitionResult, url='/api/v1'+base()+'/partition-training/'+u(job)+'/prediction-asset';
    const max=Math.max(1,...q.histogram.map(b=>b.rows));
    return card('冻结模型与最终评价结果',`<p>模型 ${h(job.slice(0,12))} · ${h(manifest.rows)} 行 · 已核验全部结果分区、模型及查询索引。研究评价资产，未获生产发布批准。</p>
      <p><a download href="${h(url+'/model')}">下载冻结数值模型 JSON</a> · <a download href="${h(url+'/report')}">下载评价报告</a> · <a href="/projects/${u(pid)}/data-foundation?area=forecast&forecast_model_job=${u(job)}&forecast_model_sha=${u(manifest.model_sha256)}">进入预测应用</a> · <a href="${h(url)}" target="_blank" rel="noopener">查看完整资产清单与 SHA256</a> · <button type="button" class="button" data-df="partition-result-close">关闭结果</button></p>
      <div id="tp-df-result-filter" class="tp-df-line">${field('实体 ID（精确匹配）','entity',filters.entity)}${field('决策时点起（含）','start',filters.start)}${field('决策时点止（不含）','end',filters.end)}<label>分组 <select name="group"><option value="entity" ${filters.group==='entity'?'selected':''}>实体</option><option value="month" ${filters.group==='month'?'selected':''}>UTC 月份</option></select></label><button type="button" class="button" data-df="partition-result-filter">应用筛选</button></div>
      <p>匹配 ${h(q.summary.rows)} 行 · MAE ${num(q.summary.mae)} · RMSE ${num(q.summary.rmse)} · WAPE ${num(q.summary.wape===null?null:q.summary.wape*100)}% · 偏差 ${num(q.summary.bias)} · 基线 MAE ${num(q.summary.baseline_mae)}</p>
      <h4>残差分布（预测减实际，全量匹配行）</h4><div role="img" aria-label="残差分布柱状图" style="display:flex;align-items:end;height:100px;gap:3px;overflow:hidden">${q.histogram.map(b=>`<div title="${h(num(b.lower)+' 至 '+num(b.upper)+'：'+b.rows+' 行')}" style="flex:1;background:var(--accent,#537ea6);height:${100*b.rows/max}%"></div>`).join('')}</div><small>${q.histogram.length?h(num(q.histogram[0].lower)+' — '+num(q.histogram[q.histogram.length-1].upper)):'无匹配数据'}；每柱计数可悬停查看。</small>
      ${trendPanel('partition-result',job,manifest.manifest_sha256,filters.entity,filters.start,filters.end,'decision')}
      <h4>分组误差</h4><div class="tp-df-table"><table class="data-table"><thead><tr><th>组</th><th>行数</th><th>MAE</th><th>RMSE</th><th>WAPE%</th><th>基线MAE</th></tr></thead><tbody>${q.groups.map(g=>`<tr><td>${h(g.name)}</td><td>${h(g.rows)}</td><td>${num(g.mae)}</td><td>${num(g.rmse)}</td><td>${num(g.wape===null?null:g.wape*100)}</td><td>${num(g.baseline_mae)}</td></tr>`).join('')}</tbody></table></div><p>${h(q.total_groups)} 组 · <button type="button" class="button" data-df="partition-result-group" data-offset="${Math.max(0,q.group_offset-50)}" ${q.group_offset===0?'disabled':''}>上一组页</button> <button type="button" class="button" data-df="partition-result-group" data-offset="${q.group_offset+50}" ${q.group_offset+50>=q.total_groups?'disabled':''}>下一组页</button></p>
      <h4>逐样本预测</h4><div class="tp-df-table"><table class="data-table"><thead><tr><th>源行</th><th>实体</th><th>决策时点</th><th>目标时点（如有）</th><th>实际</th><th>预测</th><th>残差</th><th>来源</th></tr></thead><tbody>${q.items.map(r=>`<tr><td>${h(r.source_row)}</td><td>${h(r.entity_id)}</td><td>${h(r.decision_at)}</td><td>${h(r.target_at)}</td><td>${num(r.actual)}</td><td>${num(r.prediction)}</td><td>${num(r.residual)}</td><td><button class="button button-small" type="button" data-df="partition-result-lineage" data-sample="${h(r.sample_id)}">证据</button></td></tr>`).join('')}</tbody></table></div><pre id="tp-df-partition-lineage" style="white-space:pre-wrap;overflow-wrap:anywhere"></pre><p>${h(q.items.length?q.offset+1:0)}–${h(q.items.length?q.offset+q.items.length:0)} / ${h(q.summary.rows)} · <button type="button" class="button" data-df="partition-result-page" data-offset="${Math.max(0,q.offset-q.limit)}" ${q.offset===0?'disabled':''}>上一页</button> <button type="button" class="button" data-df="partition-result-page" data-offset="${q.offset+q.limit}" ${q.offset+q.limit>=q.summary.rows?'disabled':''}>下一页</button></p>
      <details><summary>下载全部结果分区（按文本导入标识符，勿执行 CSV 公式）</summary><p>${manifest.parts.map(p=>`<a download href="${h(url+'/parts/'+p.partition)}">分区 ${h(p.partition)} (${h(p.rows)}行)</a>`).join(' · ')}</p></details>`);
  }
  async function loadPartitionResult(job,filters,offset=0,groupOffset=0,manifest=null){
    await closeTrendNative();const epoch=partitionEpoch,project=pid,request=++partitionResultRequest,path='/partition-training/'+u(job)+'/prediction-asset';
    const m=manifest||await api(path);if(epoch!==partitionEpoch||project!==pid||request!==partitionResultRequest)return;const q=await api(path+'/query?'+new URLSearchParams({...filters,offset:String(offset),limit:'50',group_offset:String(groupOffset)}).toString());
    if(epoch!==partitionEpoch||project!==pid||request!==partitionResultRequest||!ctx.root.querySelector('#tp-df-partition-result'))return;
    if(m.manifest_sha256!==q.manifest_sha256)throw Error('评价资产摘要不一致');
    partitionResult={job,manifest:m,q,filters};ctx.root.querySelector('#tp-df-partition-result').innerHTML=partitionResultPanel();
  }
  function partitionTrainingPanel(){
    const labels={queued:'等待Worker',running:'开发运行中',development_ready:'开发完成，待确认',final_queued:'最终评价排队',final_running:'最终评价运行中',completed:'已完成',failed:'开发失败',final_failed:'最终评价失败'};
    const phase={train_profile:'训练集缺失诊断',train_statistics:'训练集分布与相关性',train_incremental:'增量线性拟合',train:'拟合训练统计量',validation:'验证集比较',final:'最终评价',verifying:'检查资产'};
    const phaseLabel=x=>{const fold=/^fold_(\d+)_(.+)$/.exec(x);if(fold)return '第'+fold[1]+'折 · '+(phase[fold[2]]||fold[2]);if(x.startsWith('entity_seen_'))return '其余实体 · '+(phase[x.slice(12)]||x.slice(12));if(x==='entity_heldout_evaluate')return '留出实体独立评价';return phase[x]||x;};
    const items=partitionTraining?.items||[];
    return card('大规模回归任务',`<button type="button" class="button" data-df="partition-train-refresh">刷新训练任务</button><p class="muted small">每个阶段扫描完整资产；最终标签在确认前不参与拟合或评价。内部留出结果暂不支持生产发布。</p>${items.map(j=>`<details ${j.status==='development_ready'||j.status==='completed'?'open':''}><summary>${h(j.job_id.slice(0,12))} · ${h(labels[j.status]||j.status)} · ${h(phaseLabel(j.phase))}</summary><progress max="${h(j.total||1)}" value="${h(j.done||0)}"></progress> ${h(j.done)} / ${h(j.total)} 行${j.error?`<p class="danger">${h(j.error)}</p>`:''}${j.development?`<p>训练 ${h(j.development.membership.train)} · 验证 ${h(j.development.membership.validation)} · 最终留出 ${h(j.development.membership.final)} · 边界未成熟 ${h(j.development.membership.embargo_train+j.development.membership.embargo_validation)} 行</p><p>验证集均值基线 MAE ${num(j.development.validation_mean_baseline.mae)}</p><table class="data-table"><thead><tr><th>候选模型</th><th>训练行数</th><th>特征数</th><th>验证 MAE</th><th>RMSE</th><th>相对基线 MAE 改善</th></tr></thead><tbody>${j.development.candidates.map(c=>`<tr><td>${h(partitionCandidateName(c.model))} ${(c.model.id?c.model.id===j.development.winner.model.id:c.model.alpha===j.development.winner.model.alpha)?'（选中）':''}</td><td>${h(c.model.fit_rows??j.development.membership.train)}</td><td>${h(c.features?.length??j.development.features.length)}</td><td>${num(c.validation.mae)}</td><td>${num(c.validation.rmse)}</td><td>${num(j.development.validation_mean_baseline.mae-c.validation.mae)}</td></tr>`).join('')}</tbody></table>${partitionDiagnostics(j.development)}${partitionAdvancedEvidence(j.development)}`:''}${j.result?`<p>最终留出 MAE ${num(j.result.final.mae)} · RMSE ${num(j.result.final.rmse)} · WAPE ${num(j.result.final.wape===null?null:j.result.final.wape*100)}% · R² ${num(j.result.final.r2)}；均值基线 MAE ${num(j.result.mean_baseline.mae)}</p>`:''}${j.result?.prediction_asset?`<button type="button" class="button" data-df="partition-result-open" data-job="${h(j.job_id)}">查看冻结模型与逐样本结果</button>`:j.status==='completed'?'<p class="muted small">历史实验未保存逐样本结果；不会自动重开最终留出。</p>':''}${j.status==='development_ready'?`<button type="button" class="button button-primary" data-df="partition-train-final" data-job="${h(j.job_id)}" data-sha="${h(j.development_sha256)}">确认冻结方案并执行最终评价</button>`:''}${['failed','final_failed'].includes(j.status)&&j.attempts<3?`<button type="button" class="button" data-df="partition-train-retry" data-job="${h(j.job_id)}">重试原任务</button>`:''}</details>`).join('')||'<p>暂无大规模回归任务。</p>'}`);
  }
  function partitionPanel(){
    const catalog=partitionCatalog,detail=partitionDetail;
    const controls=`<button type="button" class="button" data-df="partition-refresh" data-offset="0">刷新分区资产</button>`;
    if(!catalog)return card('分区特征资产',`<p class="muted small">项目内的历史导出可在这里查询、校验、下载及归档。完整分区资产可按规模进入相应建模入口。</p>${controls}`);
    const body=catalog.items.map(x=>`<tr><td><code>${h(x.partitioned_view_id.slice(0,16))}…</code><small>${h(x.created_at)}</small></td><td>${h(x.status==='archived'?'已归档':'有效')}</td><td>${h(x.rows)} / ${h(x.source_rows)} · ${h(x.partition_count)} 份</td><td><button type="button" class="button button-small" data-df="partition-inspect" data-asset="${h(x.partitioned_view_id)}">全量校验与下载</button> <button type="button" class="button button-small" data-df="partition-history" data-asset="${h(x.partitioned_view_id)}">操作历史</button> <button type="button" class="button button-small" data-df="partition-lifecycle" data-asset="${h(x.partitioned_view_id)}" data-revision="${h(x.revision)}" data-action="${x.status==='archived'?'restore':'archive'}">${x.status==='archived'?'恢复':'归档'}</button></td></tr>`).join('');
    const selected=detail?`<details open><summary>全量校验通过 · ${h(detail.rows)} 行</summary>${detail.rows>=80&&detail.rows<=20000&&catalog.items.find(x=>x.partitioned_view_id===detail.partitioned_view_id)?.status!=='archived'?`<button type="button" class="button button-primary" data-df="partition-model-view" data-asset="${h(detail.partitioned_view_id)}">使用完整分区资产建模</button>`:partitionTrainForm(detail,catalog)}<p class="muted small">已校验原源签名、所有分区和血缘。排除 ${h(detail.excluded_source_rows||0)} 行；原因计数 ${h(JSON.stringify(detail.issues||{}))}。下载 CSV 时请按文本导入编号和高精度字段，勿执行 CSV 内的公式。</p><div class="tp-df-table"><table class="data-table"><thead><tr><th>分区</th><th>源行范围</th><th>输出行</th><th>文件</th></tr></thead><tbody>${detail.partitions.slice(partitionOffset,partitionOffset+100).map(p=>{const url='/api/v1'+base()+'/partitioned-task-views/'+u(detail.partitioned_view_id)+'/parts/'+p.partition;return `<tr><td>${h(p.partition)}</td><td>${h(p.first_source_row)}–${h(p.last_source_row)}</td><td>${h(p.row_count)}</td><td><a download href="${h(url+'/data')}">CSV</a> · <a download href="${h(url+'/lineage')}">血缘 JSON</a></td></tr>`;}).join('')}</tbody></table></div><p>分区 ${h(partitionOffset+1)}–${h(Math.min(partitionOffset+100,detail.partitions.length))} / ${h(detail.partitions.length)}</p><div class="tp-df-line"><button type="button" class="button" data-df="partition-page" data-offset="${Math.max(0,partitionOffset-100)}" ${partitionOffset===0?'disabled':''}>上一组文件</button><button type="button" class="button" data-df="partition-page" data-offset="${partitionOffset+100}" ${partitionOffset+100>=detail.partitions.length?'disabled':''}>下一组文件</button></div></details>`:'';
    return card('分区特征资产',`<p class="muted small">目录仅核验清单摘要；点击全量校验可核实全部文件。归档后保留数据和下载能力，恢复前不重复生成同一资产。</p>${controls}<div class="tp-df-table"><table class="data-table"><thead><tr><th>资产</th><th>状态</th><th>输出 / 源行 · 分区</th><th>操作</th></tr></thead><tbody>${body||'<tr><td colspan="4">暂无资产</td></tr>'}</tbody></table></div><p>共 ${h(catalog.total)} 项 ${catalog.error_count?'· '+h(catalog.error_count)+' 项清单异常，请检查服务器文件':''}</p><div class="tp-df-line"><button type="button" class="button" data-df="partition-refresh" data-offset="${Math.max(0,catalog.offset-catalog.limit)}" ${catalog.offset===0?'disabled':''}>上一页</button><button type="button" class="button" data-df="partition-refresh" data-offset="${catalog.offset+catalog.limit}" ${catalog.offset+catalog.limit>=catalog.total?'disabled':''}>下一页</button></div>${selected}${partitionHistory?`<details open><summary>资产操作历史 · ${h(partitionHistory.partitioned_view_id.slice(0,16))}</summary><ul>${partitionHistory.history.map(e=>`<li>修订 ${h(e.revision)} · ${h(({created:"创建",legacy_baseline:"旧版本迁移基线",archive:"归档",restore:"恢复"})[e.action]||e.action)} · ${h(e.updated_at||"—")} ${h(e.actor||"")}</li>`).join("")}</ul></details>`:""}`);
  }
  function render(){if(!ctx?.root?.isConnected)return;trendContext++;void closeTrendNative().catch(()=>{});
    if(!bundle && activeStep>1)activeStep=1;
    if(!view && activeStep>2)activeStep=2;
    const rest=available.filter(a=>!reviewed.some(x=>x.binding.asset_id===a.asset_id&&x.binding.version_id===a.version_id));
    const opts=rest.map(x=>`<option value="${h(x.asset_id+'|'+x.version_id)}" ${selectedAssetKey===x.asset_id+'|'+x.version_id?'selected':''}>${x.kind==='forecast_series'?'[时序] ':''}${h(x.name||x.asset_id)} · ${h(x.version_id?.slice(0,10))}</option>`).join('');
    let sections=head()+`<div id="tp-df-message" class="helper" role="status" aria-live="polite">建议可帮助你减少手工选择；发布和训练仍需要确认。</div>`+areaOpen('build')+buildSteps();
    sections+=`<div class="tp-df-pane" data-stage-pane="1" ${activeStep===1?'':'hidden'}>`;
    sections+=card('数据准备 · 选择并审核资产',`${entryHint?`<p class="tp-df-entry-hint" role="status">${entryHint.matched.length===1?'已找到刚才发布的数据，请复核字段后开始建模。':entryHint.matched.length>1?`本次发布包含 ${entryHint.matched.length} 个可用资产，请选择正确的数据表。`:'未找到本次来源对应的已发布数据，请检查发布状态与项目。'}已保存的任务和审核状态不会被自动覆盖。</p>`:''}<div class="tp-df-line"><label class="field"><span>已发布的数据资产</span><select id="tp-df-asset"><option value="">请选择数据表</option>${opts}</select></label>
      <button class="button" data-df="inspect" ${!rest.length?'disabled':''}>解析字段</button></div>
      ${reviewed.length?`<div class="tp-df-reviewed">${reviewed.map(x=>`<span class="tp-df-pill"><b>${h(x.binding.alias)}</b> ${h(x.label)} · 已审核</span>`).join('')}</div>`:'<p class="muted small">尚无审核通过的表。可逐个添加时序、实体维表或维修事件等数据。</p>'}
      ${pending?(pending.standardized?`<div class="helper"><b>已发布标准资产</b> · ${h(pending.standardized.quality.checked_rows)} 行全量检查 · ${h(pending.standardized.quality.status)}<br>已绑定业务字段、主键、单位及时间规则，无需重复审核。</div>${pending.standardized.scope==='inference_only'?`<div class="helper">此资产仅用于冻结模型推理（${h(pending.standardized.inference_target)}，${h(pending.standardized.no_label_rows)} 行无标签）。请从原模型的冻结推理入口审核新源。</div>`:`<button type="button" class="button button-primary" data-df="use-standardized">采用已签名标准资产</button>`}`:semanticForm())+`<button type="button" class="button button-small" data-df="discard-inspection">放弃本次解析</button>`:''}`);
    const chosenEnterprise=enterpriseCatalog.find(x=>x.template_id===enterpriseTemplateId);
    let selectedEnterpriseDoc=null;
    try{selectedEnterpriseDoc=enterpriseContractText?JSON.parse(enterpriseContractText):null;}catch(e){selectedEnterpriseDoc=null;}
    const sourceNames=enterpriseRecommend?.available_source_columns||[];
    const editMapping=(selectedEnterpriseDoc?.fields||[]).length<=512&&sourceNames.length?
      `<details class="tp-df-mapping"><summary>逐字段核对来源列（${h((selectedEnterpriseDoc.fields||[]).length)} 个）</summary>
      <p class="muted small">同名字段默认匹配；其余字段必须逐条选择来源列。选择不会替代人工审批，也不会修改原文件。</p>
      <div class="tp-df-table"><table class="data-table"><thead><tr><th>企业标准字段</th><th>来源数据列</th><th>标准含义</th></tr></thead><tbody>
      ${(selectedEnterpriseDoc.fields||[]).map(f=>`<tr><td><code>${h(f.name)}</code></td><td><select data-df-map="${h(f.name)}">
        <option value="">默认同名</option>${sourceNames.map(v=>`<option value="${h(v)}" ${enterpriseMapped[f.name]===v?'selected':''}>${h(v)}</option>`).join('')}</select></td>
        <td>${h(f.description||f.semantic_type||'待审核')}</td></tr>`).join('')}
      </tbody></table></div></details>`:'';
    const enterpriseFeatures=(selectedEnterpriseDoc?.fields||[]).filter(f=>
      ['measure','currency','category','status','boolean'].includes(f.semantic_type)&&!f.is_label).slice(0,64);
    const visibilityControls=selectedEnterpriseDoc&&sourceNames.length?`<details class="tp-df-visibility">
      <summary>检查预测时点可用字段（可选）</summary>
      <p class="muted small">针对已签名来源逐条检查获知时间、接收时间和字段可用时间。仅输出统计，不会自动选用特征。</p>
      <label class="field"><span>本次预测决策时间列</span><select id="tp-df-enterprise-decision"><option value="">请选择真实决策时间</option>
      ${sourceNames.map(c=>`<option value="${h(c)}" ${enterpriseDecisionColumn===c?'selected':''}>${h(c)}</option>`).join('')}</select></label>
      <div class="tp-df-visibility-fields">${enterpriseFeatures.map(f=>`<label><input type="checkbox" data-df-enterprise-x="${h(f.name)}" ${enterprisePickedFeatures.includes(f.name)?'checked':''}> ${h(f.name)} · ${h(f.description||f.semantic_type)}</label>`).join(' · ')}</div>
      <button type="button" class="button" data-df="enterprise-pit">检查已选字段可用性（最多 1000 行）</button>
      ${enterpriseAudit?`<div class="tp-df-preview" role="status"><b>预测时点检查：${enterpriseAudit.status==='blocked'?'存在不可用记录':'已检查，仍需人工确认'}</b>
        <p>检查 ${h(enterpriseAudit.checked_rows)} / ${h(enterpriseAudit.source_rows)} 行，${enterpriseAudit.truncated?'仅为抽样，不能代表整体':'本次来源已全部扫描'}。</p>
        <div class="tp-df-table"><table class="data-table"><thead><tr><th>字段</th><th>可用行数</th><th>阻断行数</th><th>原因</th></tr></thead><tbody>
        ${(enterpriseAudit.features||[]).map(f=>`<tr><td>${h(f.field)}</td><td>${h(f.visible_rows)}</td><td>${h(f.blocked_rows)}</td><td>${h(Object.entries(f.reasons||{}).filter(x=>x[0]!=='VISIBLE').map(([a,b])=>a+': '+b).join('；')||'无')}</td></tr>`).join('')}</tbody></table></div>
        <small>只读样本审计；不自动确认、不生成训练特征。来源签名 ${h((enterpriseAudit.source_sha256||'').slice(0,16))}…</small></div>`:''}
      </details>`:'';
    sections+=`<details class="tp-df-enterprise" ${enterprisePreview?'open':''}><summary>企业数据标准（可选 · 只读审核）</summary>
      <p class="muted small">可从供应链数据标准模板中选择。系统只提出匹配建议；模板均为草案，需业务审批。现有项目数据和模型不会被自动更改。</p>
      <div class="tp-df-line"><label class="field"><span>标准模板（已内置 ${h(enterpriseCatalog.length)} 类）</span>
      <select id="tp-df-enterprise-template"><option value="">选择业务数据对象</option>${enterpriseCatalog.map(x=>`<option value="${h(x.template_id)}" ${enterpriseTemplateId===x.template_id?'selected':''}>${h(x.domain)} · ${h(x.name)}</option>`).join('')}</select></label>
      <button type="button" class="button" data-df="enterprise-recommend">根据现有字段查找模板</button>
      <button type="button" class="button" data-df="enterprise-load">读取模板</button></div>
      ${enterpriseRecommend?.items?.length?`<p class="muted small">候选匹配：${enterpriseRecommend.items.slice(0,4).map(x=>`${h(x.template_id)}（${h(x.matched_distinctive_fields)} 个业务字段）`).join(' · ')}。相似度只用于排序。</p>`:''}
      ${editMapping}
      ${visibilityControls}
      <details><summary>查看或修改合同 JSON（高级）</summary>
      <label class="field"><span>企业合同 JSON</span><textarea id="tp-df-enterprise-json" rows="6" placeholder="选择模板或粘贴已审核的企业合同">${h(enterpriseContractText)}</textarea></label></details>
      <label class="field"><span>实体键字段（多实体、事件及关系建议填写）</span><input id="tp-df-enterprise-entity" placeholder="device_id"></label>
      <button type="button" class="button" data-df="enterprise-preview">检查合同和已发布数据</button>
      <button type="button" class="button" data-df="enterprise-profile" ${!enterpriseTemplateId?'disabled':''}>检查抽样数据质量（最多 1000 行）</button>
      <details class="tp-df-crosswalk"><summary>跨系统物料编码映射覆盖率（高级）</summary>
        <p class="muted small">只读取当前项目的签名资产，按源系统、编码命名空间、源 ID、业务生效时间及预测时点核对映射。不同系统的相同编号不会自动合并；映射中的 approved 仍需公司审批系统核验。</p>
        <div class="grid grid-2">${[['source_system','源系统'],['source_namespace','编码命名空间'],['source_id','来源物料编号'],['valid_at','业务生效时间'],['decision_at','预测决策时点']].map(([name,label])=>`<label class="field"><span>${label}</span><select data-df-crosswalk-column="${name}">${select('',sourceNames,sourceNames.includes(name)?name:'','选择源字段').replace(/<select[^>]*>/,'').replace('</select>','')}</select></label>`).join('')}</div>
        <label class="field"><span>人工维护的实体映射 JSON 数组</span><textarea id="tp-df-crosswalk-json" rows="5" placeholder='[{"schema_version":"scmap-1.0", "source_system":"ERP", ...}]'>${h(enterpriseCrosswalkText)}</textarea></label>
        <button type="button" class="button" data-df="enterprise-crosswalk">核对映射覆盖率（最多 1000 行）</button>
        ${enterpriseCrosswalkAudit?`<div class="tp-df-preview" role="status"><b>${enterpriseCrosswalkAudit.status==='BLOCKED'?'存在映射问题':'全量匹配，仍需身份审批'}</b>
          <p>检查 ${h(enterpriseCrosswalkAudit.checked_rows||0)} / ${h(enterpriseCrosswalkAudit.source_rows||0)} 行，匹配 ${h(enterpriseCrosswalkAudit.matched_rows||0)} 行，覆盖率 ${h(((enterpriseCrosswalkAudit.coverage||0)*100).toFixed(1))}%。${enterpriseCrosswalkAudit.truncated?'只检查了抽样，不能代表完整数据。':'已核对来源行数。'}</p>
          <ul>${Object.entries(enterpriseCrosswalkAudit.reasons||{}).map(([reason,count])=>`<li>${h(reason)}：${h(count)}</li>`).join('')}${(enterpriseCrosswalkAudit.errors||[]).slice(0,10).map(x=>`<li>${h(x)}</li>`).join('')}</ul>
          <small>未写入业务数据，不具备企业审批权限。${h((enterpriseCrosswalkAudit.source_sha256||'').slice(0,16))}…</small></div>`:''}
      </details>
      <details class="tp-df-change-impact"><summary>检查标准变更会影响哪些预测任务</summary>
        <p class="muted small">使用当前合同作为旧版本，填写候选新合同。只读检查本项目已冻结 TaskView 及模型关联；不改变审批或训练。</p>
        <label class="field"><span>候选新合同 JSON（高级）</span><textarea id="tp-df-enterprise-new-json" rows="5" placeholder="粘贴候选新合同 JSON">${h(enterpriseCandidateText)}</textarea></label>
        <button type="button" class="button" data-df="enterprise-impact">扫描合同变更影响（只读）</button>
        ${enterpriseImpact?`<div class="tp-df-preview" role="status"><b>${enterpriseImpact.status==='BLOCKED'?'发现破坏性合同变更':'合同变更需要审阅'}</b>
        <p>当前项目扫描 ${h(enterpriseImpact.reviewed_views)} 个已冻结视图；确认绑定标准的受影响视图 ${h(enterpriseImpact.affected_views?.length||0)} 个，待核对标准关联的候选视图 ${h(enterpriseImpact.unverified_candidates?.length||0)} 个。</p>
        <p>变更字段：${h(enterpriseImpact.changed_field_ids?.join('、')||'无')}；全局语义变化：${enterpriseImpact.global_semantic_change?'是':'否'}</p>
        <ul>${(enterpriseImpact.affected_views||[]).concat(enterpriseImpact.unverified_candidates||[]).slice(0,20).map(v=>`<li>${h(v.view_id)} · ${h(v.contract_binding)} · ${h(v.changed_used_fields?.join('、')||'全局变更')} · ${h(v.required_action)}</li>`).join('')}</ul>
        <small>只检查当前项目和所选源版本；不代表公司全部应用。${h((enterpriseImpact.report_sha256||'').slice(0,16))}…</small></div>`:''}
      </details>
      ${enterprisePreview?`<div class="tp-df-preview"><b>${enterprisePreview.status==='blocked'?'当前合同存在阻断项':'等待人工审核'}</b>
      <p>${h(enterprisePreview.contract_id)} · ${h(enterprisePreview.contract_version)} · ${h(enterprisePreview.mapping_coverage?.matched??0)} / ${h(enterprisePreview.mapping_coverage?.total??0)} 字段已关联</p>
      <ul>${(enterprisePreview.issues||[]).slice(0,20).map(v=>`<li>${h(v)}</li>`).join('')}</ul>
      ${(enterprisePreview.next_actions||[]).length?`<p><b>下一步修复建议</b></p><ul>${enterprisePreview.next_actions.map(x=>`<li>${h(x)}</li>`).join('')}</ul>`:''}
      <small>合同签名 ${h((enterprisePreview.enterprise_contract_sha256||'').slice(0,16))}… · 未自动确认、未自动发布</small><p>正式标准资产须在数据管理的资产详情页执行全量标准化发布。</p></div>`:''}
      ${enterpriseProfile?`<div class="tp-df-preview" role="status"><b>抽样质量检查：${enterpriseProfile.status==='blocked'?'有待修复的问题':'已检查，仍需人工审核'}</b><p>本次检查 ${h(enterpriseProfile.sample_rows)}/${h(enterpriseProfile.source_rows)} 行 · ${enterpriseProfile.complete_scan?'已扫描该来源全部记录':'仅检查上限内的样本'} · 未自动通过</p><ul>${(enterpriseProfile.issues||[]).slice(0,15).map(v=>`<li>${h(v)}</li>`).join('')}</ul><small>${h(enterpriseProfile.warning)}</small></div>`:''}
      </details>`;
    if(reviewed.length){sections+=card('关联检查 · 确认本次使用的数据',`<p class="muted small">相同实体命名空间只代表可能关联，仍需确认业务含义及关系基数。动态维表和历史事件必须使用时间点关联。</p>
      <div class="tp-df-line"><button class="button" data-df="suggest-relations" ${reviewed.length<2||!!bundle?'disabled':''}>检查关系建议</button>
      <button class="button" data-df="add-relation" ${reviewed.length<2||!!bundle?'disabled':''}>＋ 手工添加关联</button>
      <button class="button" data-df="audit-relations" ${!relations.some(x=>x.selected)?'disabled':''}>校验关联质量</button>
      <button class="button button-primary" data-df="freeze-bundle" ${bundle?'disabled':''}>${bundle?'本次数据已确认':'确认本次数据'}</button></div>
      ${!bundle?`<details><summary>跨系统实体映射</summary><p class="muted small">先确认来源系统与命名空间，再上传已由业务人员审核的 SCDC 实体映射 JSON 数组。仅适用于多对一维度关联；每条记录根据业务发生时间和预测时点确定能否使用。</p><div class="grid grid-2">${field('映射名称','mapping_name')}${field('来源系统（如 ERP）','mapping_system')}${field('来源命名空间（如 erp.material）','mapping_source_ns')}${field('标准命名空间（如 material）','mapping_canonical_ns')}${field('外部审批凭据','mapping_approval')}${field('审核说明','mapping_note')}</div><label class="field"><span>映射 JSON 文件（单一来源系统及命名空间）</span><input type="file" id="tp-df-mapping-file" accept=".json,application/json"></label><label class="tp-df-choice"><input type="checkbox" id="tp-df-mapping-confirm">已核实映射来源、有效期、获知时间和审批凭据。</label><button type="button" class="button" data-df="register-mapping">登记映射版本</button> <button type="button" class="button" data-df="load-mappings">刷新映射清单</button><p>已登记 ${h(mappingSets.length)} 份映射版本，可在下方关联设置中选择。</p></details>`:''}
      ${relations.length?relations.map(relationEditor).join(''):''}
      ${relationAudit?`<div class="tp-df-preview"><b>关联质量预检：${relationAudit.status==='blocked'?'有阻断问题':'已完成结构键扫描'}</b><p class="muted small">已核对 ${h(relationAudit.checked_source_rows)} 行；业务时间与发布时刻仍会在任务预检时验证。</p>${(relationAudit.relations||[]).map(r=>`<p>${h(r.relation)}：匹配 ${h(r.matched_left_rows_by_key)}/${h(r.left_rows)} 行；未匹配 ${h(r.unmatched_left_rows_by_key)} 行；右侧每键最大重数 ${h(r.max_right_rows_per_key)}。${h((r.blockers||[]).concat(r.warnings||[]).join('；'))}</p>`).join('')}</div>`:''}
      ${bundle?`<p class="tp-df-ok">已确认的数据版本 ${h(bundle.bundle_id)} · ${h(Array.isArray(bundle.assets)?bundle.assets.length:bundle.assets)} 份数据 / ${h(Array.isArray(bundle.relations)?bundle.relations.length:bundle.relations)} 条关系</p>`:''}`)}
    sections+=`</div><div class="tp-df-pane" data-stage-pane="2" ${activeStep===2?'':'hidden'}>`;
    if(!bundle)sections+=card('预测目标与特征','<p class="muted">先在数据准备阶段冻结一份数据集合。</p>');
    if(bundle){sections+=card('预测目标与特征',`<p class="muted small">选择预测时刻、真实 Y 和可用 X。事件区间、图关系和外生预测均按当时已发布的版本计算；未来外生变量需指定预测目标时刻。表格训练至少需要 80 条样本。</p>${taskForm()}
        ${preview?`<div class="tp-df-preview"><b>预览 ${h(preview.row_count)} 条样本</b> · ${h(preview.columns?.length)} 列 · 时间/关联提醒 ${h(JSON.stringify(preview.issues||{}))}${preview.forecast_contract?`<p>固定预测跨度 ${h(preview.forecast_contract.horizon_seconds/3600)} 小时；仅保留同实体且未来真实值可核实的样本。排除原因：${h(JSON.stringify(preview.forecast_contract.target_exclusions))}</p>`:''}
        ${(preview.feature_profile||[]).length?`<details open><summary>特征覆盖检查（仅描述数据，不代表预测收益）</summary><div class="tp-df-table"><table class="data-table"><thead><tr><th>特征</th><th>数值行</th><th>缺失率</th><th>常数列</th><th>非数值行</th><th>分布形态</th></tr></thead><tbody>${preview.feature_profile.map(f=>`<tr><td>${h(candidates.find(r=>r.name===f.name)?.label||f.name)}</td><td>${h(f.numeric_count)}/${h(f.rows)}</td><td>${h((100*f.missing_rate).toFixed(1))}%</td><td>${f.constant_numeric?'是':'否'}</td><td>${h(f.non_numeric)}</td><td>${h(window.TimePilotDistributionProfile?.shape(f.distribution)||'待分析')}</td></tr>`).join('')}</tbody></table></div></details>`:''}
        <div class="tp-df-table"><table class="data-table"><thead><tr>${(preview.columns||[]).slice(0,8).map(x=>`<th>${h(x)}</th>`).join('')}</tr></thead><tbody>${(preview.sample_rows||[]).slice(0,5).map(row=>`<tr>${(preview.columns||[]).slice(0,8).map(k=>`<td>${h(row[k])}</td>`).join('')}</tr>`).join('')}</tbody></table></div></div>`:''}
        ${view?`<p class="tp-df-ok">训练样本已生成 ${h(view.view_id)} · ${h(view.row_count)} 行 · 无需二次上传</p>${Object.keys(view.field_visibility_contract||{}).length?`<details><summary>查看特征的时间与来源审计</summary><ul>${Object.entries(view.field_visibility_contract).map(([name,f])=>`<li>${h(name)} · ${h(f.availability_role)} · ${h(f.source_alias)}</li>`).join('')}</ul></details>`:''}`:''}`)}
    sections+=`</div><div class="tp-df-pane" data-stage-pane="3" ${activeStep===3?'':'hidden'}>`;
    if(!view)sections+=card('模型与结果','<p class="muted">确认预测目标并发布样本后，即可创建模型。</p>');
    if(view){sections+=card('运行与查看结果',`<p class="muted small">本次数据与样本已冻结；配置留出方式后训练。所有指标只代表实际验证划分。</p>
       ${model?`<div class="tp-df-result" role="region" aria-label="本次模型结果"><h4>当前任务与评价结果</h4><p><b>${h(model.model_task_id)}</b> · 状态 ${h(model.run?.effective_state||model.status)}；预检查：${model.preflight?.ready?'通过':h((model.preflight?.blockers||[]).join('；')||'沿用已批准任务')}</p>
       ${model.run?runSummary(model.run):''}${evaluation?evaluationPanel(evaluation):''}${evidenceError?`<p class="helper danger">对照证据未通过校验：${h(evidenceError)}</p>`:''}<div class="tp-df-line"><button class="button" type="button" data-df="refresh-model">更新训练状态与评价</button><a href="/projects/${u(pid)}/models">查看实验记录</a></div></div>`:''}
       <details class="tp-df-experiments"><summary>同折特征组合对照</summary><p class="muted small">在同一冻结样本上分别训练基础特征和增强特征两组任务，保持 Y、验证方案、模型及预算一致。训练成功后选择对照运行。</p><button type="button" class="button" data-df="list-feature-experiments">读取可比较的实验</button><div id="tp-df-feature-experiments"></div></details>
       ${studyPanel()}
       <details class="tp-df-model-config" ${model?'':'open'}><summary>${model?'调整配置并创建另一组实验':'配置验证与模型'}</summary>${modelForm()}</details>`)}
    sections+=`</div>`;
    sections+='</div>'+areaOpen('large')+`<p>在“数据与特征”生成分区资产后，可在此查看进度、训练及评价。</p><div id="tp-df-partition-jobs">${partitionJobPanel()}</div><div id="tp-df-partition-catalog">${partitionPanel()}</div><div id="tp-df-partition-training">${partitionTrainingPanel()}</div><div id="tp-df-partition-result">${partitionResultPanel()}</div></div>`+areaOpen('forecast')+forecastPanel()+'</div>'+areaOpen('overview')+taskOverview()+'</div>';
    ctx.root.innerHTML=sections;

  }
  const relationModes=[
    ['many_to_one|current','多对一 · 静态属性（不可变）'],
    ['one_to_one|current','一对一 · 静态属性（不可变）'],
    ['many_to_one|asof_valid','多对一 · 按历史生效区间'],
    ['one_to_one|asof_valid','一对一 · 按历史生效区间'],
    ['one_to_many_event_count|lookback_event_count','一对多 · 历史事件聚合'],
    ['one_to_many_graph|graph_snapshot','一对多 · 历史关系图'],
    ['one_to_many_external|asof_external','一对多 · 已发布外生预测']
  ];
  function relationEditor(r,i){
    const left=reviewed.find(a=>a.binding.alias===r.left_alias),right=reviewed.find(a=>a.binding.alias===r.right_alias);
    const keys=a=>(a?.semantic?.fields||[]).map(x=>x.source_column);
    const lefts=keys(left),rights=keys(right);
    const mode=r.cardinality+'|'+r.temporal_join;
    return `<div class="tp-df-relation"><label class="tp-df-choice"><input type="checkbox" data-df-relation="${i}" ${r.selected?'checked':''} ${bundle?'disabled':''}>
      <b>${h(r.left_alias)} → ${h(r.right_alias)}</b><small>${h(r.left_key)} = ${h(r.right_key)}；${h(relationModes.find(x=>x[0]===mode)?.[1]||mode)}</small></label>
      <details ${relationAudit?.relations?.some(x=>x.relation===r.name&&(x.blockers||[]).length)?'open':''}><summary>修改关联字段与方式</summary>
      <div class="grid grid-3"><label class="field"><span>关联到的数据</span><select data-df-rel="${i}" data-df-rel-field="right_alias" ${bundle?'disabled':''}>
        ${reviewed.filter(a=>a.binding.alias!==r.left_alias).map(a=>`<option value="${h(a.binding.alias)}" ${a.binding.alias===r.right_alias?'selected':''}>${h(a.label)}</option>`).join('')}</select></label>
      <label class="field"><span>左表关联字段</span><select data-df-rel="${i}" data-df-rel-field="left_key" ${bundle?'disabled':''}>${lefts.map(x=>`<option value="${h(x)}" ${x===r.left_key?'selected':''}>${h(x)}</option>`).join('')}</select></label>
      <label class="field"><span>右表关联字段</span><select data-df-rel="${i}" data-df-rel-field="right_key" ${bundle?'disabled':''}>${rights.map(x=>`<option value="${h(x)}" ${x===r.right_key?'selected':''}>${h(x)}</option>`).join('')}</select></label></div>
      <label class="field"><span>关联类型与时间方式</span><select data-df-rel="${i}" data-df-rel-field="mode" ${bundle?'disabled':''}>
      ${relationModes.map(([v,label])=>`<option value="${h(v)}" ${v===mode?'selected':''}>${h(label)}</option>`).join('')}</select></label>
      <label class="field"><span>跨系统映射版本（可选）</span><select data-df-rel="${i}" data-df-rel-field="crosswalk_id" ${bundle?'disabled':''}><option value="">不使用映射</option>${mappingSets.filter(x=>x.source_namespace===left?.semantic?.entity_namespace&&x.canonical_namespace===right?.semantic?.entity_namespace||x.mapping_set_id===r.crosswalk_id).map(x=>`<option value="${h(x.mapping_set_id)}" ${x.mapping_set_id===r.crosswalk_id?'selected':''}>${h(x.name)} · ${h(x.source_system)} · ${h(x.mapping_set_id.slice(0,12))}</option>`).join('')}</select></label>
      <p class="muted small">修改后重新检查匹配覆盖率与重复键。多条明细只能先聚合；新关联会生成独立的数据版本。</p></details></div>`;
  }
  function semanticForm(){const s=pending.suggestions||{},cols=columns(),recommended=s.shapes?.proposals||[];
    const legacy=!!pending.legacy_series;
    const suggestedShape=legacy?'panel':recommended.find(x=>x.shape!=='table')?.shape||'table';
    const ti=legacy?'timestamp':s.shapes?.time_candidates?.[0]||'';
    const ei=legacy?'series_id':s.shapes?.entity_candidates?.[0]||'';
    const known=cols.find(x=>/known_at|available_at|published_at|发布时间|入库时间/i.test(x))||'';
    const maturity=legacy?'available_at':cols.find(x=>/label_mature|标签成熟|结果可用/i.test(x))||'';
    const inferred=s.fields||[];
    return `<form id="tp-df-semantic" class="tp-df-form"><h4>${h(pending.label)} · ${h(pending.row_count)} 行</h4>${legacy?`<p class="tp-df-suggestion">原有时序数据直接使用已签名的原始版本，无需重新上传。请人工确认 series_id、timestamp、available_at、target 的含义及统计口径；同一序列同月有多份观测时需先处理重复或冲突。${pending.legacy_series.publication_missing_rows?`当前 ${h(pending.legacy_series.publication_missing_rows)} 行缺少真实发布时间，将阻断新流程的时间审计；可先在旧工作台处理。`:''}${pending.legacy_series.model_view_row_limit_exceeded?'该版本超过当前统一任务视图 20,000 行上限；请在数据管理中按明确的业务范围分区并保留来源版本，新流程不会悄悄截断数据。':''}</p>`:''}<p class="muted small">建议形态：${recommended.map(x=>h(kinds[x.shape]||x.shape)+'（'+h(x.confidence)+'）').join('、')}；实际类型由你确认。</p>
      <div class="grid grid-3"><label class="field"><span>主要数据类型</span><select name="shape">${['table','entity','panel','series','event','label','edge','hierarchy','external'].map(k=>`<option value="${k}" ${k===suggestedShape?'selected':''}>${h(kinds[k]||k)}</option>`).join('')}</select></label>
      ${field('单行数据代表什么？','grain','每行是一条业务观测','text',true)}
      ${field('实体命名空间（关联时必填）','entity_namespace','')}</div>
      <div class="grid grid-3"><label class="field"><span>主键</span>${select('primary_key',cols,cols.find(x=>/order_id|record_id|sample_id|event_id|edge_id|forecast_id|序号|编号/i.test(x))||'')}</label>
      <label class="field"><span>实体键</span>${select('entity_key',cols,ei)}</label>
      <label class="field"><span>时区（有业务时间时必填）</span><input name="time_zone" placeholder="如 Asia/Shanghai；静态表可留空"></label></div>
      <div class="grid grid-3"><label class="field"><span>业务时间 / 决策时点</span>${select('event_time',cols,ti)}</label><label class="field"><span>信息发布时间</span>${select('known_at',cols,known)}</label>
      <label class="field"><span>标签成熟时间</span>${select('label_mature_at',cols,maturity)}</label></div>
      <details><summary>高级：补充数据形态（可多选，必须满足该形态的时间和字段规则）</summary>
      <div class="grid grid-3">${['table','entity','series','panel','event','edge','hierarchy','external','label'].filter(k=>k!==suggestedShape).map(k=>`<label class="check-row"><input type="checkbox" data-df-extra-shape value="${k}">${h(kinds[k]||k)}</label>`).join('')}</div></details>
      <details><summary>高级：动态属性的有效时间</summary><div class="grid grid-2"><label class="field"><span>生效起点</span>${select('valid_from',cols)}</label><label class="field"><span>生效终点</span>${select('valid_to',cols)}</label></div></details>
      <details><summary>高级：图关系、层级与外生因素的字段合同</summary>
      <p class="muted small">图关系需明确边唯一键、起点、终点、关系类型及发布时间；事件区间需设置生效起止时间；外生因素需区分实际、预报、计划和假设情景。当前提供可追溯的图统计特征，图神经网络与因果推断仍需后续适配。</p>
      <div class="grid grid-3"><label class="field"><span>图边起点</span>${select('edge_source',cols)}</label>
      <label class="field"><span>图边终点</span>${select('edge_target',cols)}</label>
      <label class="field"><span>图关系类型</span>${select('edge_relation',cols)}</label></div>
      <div class="grid grid-3"><label class="field"><span>层级父节点</span>${select('hierarchy_parent',cols)}</label>
      <label class="field"><span>层级子节点</span>${select('hierarchy_child',cols)}</label>
      <label class="field"><span>数据记录模式</span><select name="record_mode">${['unknown','observed','actual','forecast','planned','scenario'].map(k=>`<option value="${k}">${h({unknown:'未确认',observed:'观测',actual:'事后实际',forecast:'预测值',planned:'事前计划',scenario:'用户假设'}[k])}</option>`).join('')}</select></label></div></details>
      <details open><summary>字段语义（全部确认，可逐列调整）</summary><div class="tp-df-table"><table class="data-table"><thead><tr><th>源字段</th><th>物理类型</th><th>业务语义</th></tr></thead><tbody>${cols.map((name,i)=>{
         const f=inferred.find(x=>x.name===name)||{},pt=f.physical_type||'unknown';
         const guess=/id$|编号|编码/.test(name)?'identifier':/time|date|时间|日期|_at$/i.test(name)?'time':/target|label|defect|不良|质量结果/i.test(name)?'label':(['float','number','integer','decimal'].includes(pt)?'measurement':'category');
         return `<tr><td>${h(name)}</td><td>${h(pt)}</td><td><select data-df-semantic="${i}">${['measurement','identifier','time','label','category','status','event','text','unknown'].map(k=>`<option ${k===guess?'selected':''}>${k}</option>`).join('')}</select></td></tr>`}).join('')}</tbody></table></div></details>
      <label class="field"><span>审核说明（确认该资产来源、时间和业务粒度）</span><input name="review_note" required minlength="4" placeholder="已核对业务字段含义及字段可用时刻"></label>
      <label class="check-row"><input name="confirmed" type="checkbox" required> 已逐项核对字段、主键、时间和来源，确认冻结语义版本。</label>
      <button type="submit" class="button button-primary">确认并添加数据</button></form>`;
  }
  const operatorLabel={direct:'当前值',direct_zero_indicator:'零值指示',direct_abs:'绝对值',direct_log1p:'log(1+x)',direct_sqrt:'平方根',dimension_lookup:'关联属性',history_last:'最近可用值',history_mean:'历史均值',history_std:'历史标准差',history_median:'历史中位数',history_range:'历史极差',history_p90:'历史P90',history_mad:'历史中位绝对偏差',history_zero_fraction:'历史零值占比',history_skew:'历史偏度',history_excess_kurtosis:'历史超额峰度',history_diff:'最近两次历史差值',history_cv:'历史变异系数',history_min:'历史最小值',history_max:'历史最大值',history_sum:'历史总和',event_count:'历史事件次数',graph_out_degree:'有效下游节点数',graph_in_degree:'有效上游节点数',external_value:'目标时刻外生值'};
  function candidateLabel(r){const asset=reviewed.find(x=>x.binding.alias===r.source_alias);const unit=asset?.semantic?.fields?.find(f=>f.source_column===r.column)?.unit;return `${asset?.label||r.source_alias} / ${r.column||''} ${operatorLabel[r.operation]||r.operation}${r.relation?' · '+r.relation:''}${r.lookback_seconds?' · '+(r.lookback_seconds/3600)+'小时':''}${unit?' · '+unit:''}`;}
  function taskForm(){const opts=reviewed.map(x=>`<option value="${h(x.binding.alias)}" ${x.binding.alias===(anchorAlias||reviewed[0].binding.alias)?'selected':''}>${h(x.label)}</option>`).join('');
    const anchor=picked();const sem=anchor?.semantic||{};const acols=sem.fields?.map(x=>x.source_column)||[];
    const suggestedTarget=acols.find(c=>/label|target|defect|quality|结果|不良/i.test(c))||'';
    const y=targetColumn&&acols.includes(targetColumn)?targetColumn:suggestedTarget;
    const independent=taskDraft?.anchor_kind==='row_independent'||(!taskDraft?.anchor_kind&&sem.availability==='reviewed_static'&&!sem.event_time);
    const candidate=acols.filter(x=>!([sem.entity_key,sem.event_time,sem.known_at,sem.label_mature_at,...sem.primary_key,y].includes(x))&&
      !['label','identifier','time','event','text','geospatial','vector'].includes(sem.fields?.find(f=>f.source_column===x)?.semantic_type));
    const rules=[];
    candidate.filter(c=>sem.fields?.some(f=>f.source_column===c&&['number','float','integer','decimal'].includes(f.physical_type))).forEach(c=>{if(c!==sem.label_mature_at)rules.push({name:'f'+(rules.length+1),source_alias:anchor.binding.alias,operation:'direct',column:c,label:`${anchor.label} / ${c}`})});
    relations.filter(x=>x.selected&&x.left_alias===anchor.binding.alias).forEach(r=>{const right=reviewed.find(x=>x.binding.alias===r.right_alias);if(!right)return;
      if(independent&&(r.temporal_join!=='current'||r.crosswalk_id))return;
      if(r.temporal_join==='lookback_event_count'){
        rules.push({name:'f'+(rules.length+1),source_alias:r.right_alias,operation:'event_count',relation:r.name,lookback_seconds:7*86400,label:`${right.label} / 过去 7 天事件次数`});
        if(right.semantic.valid_from&&right.semantic.valid_to){
          rules.push({name:'f'+(rules.length+1),source_alias:r.right_alias,operation:'event_active_count',relation:r.name,label:`${right.label} / 决策时生效的事件数`});
          rules.push({name:'f'+(rules.length+1),source_alias:r.right_alias,operation:'event_interval_seconds',relation:r.name,lookback_seconds:7*86400,label:`${right.label} / 过去 7 天事件累计持续秒数`});}
      }else if(r.temporal_join==='graph_snapshot'){
        const op=r.right_key===right.semantic.edge_source?'graph_out_degree':'graph_in_degree';
        rules.push({name:'f'+(rules.length+1),source_alias:r.right_alias,operation:op,relation:r.name,label:`${right.label} / ${op==='graph_out_degree'?'有效下游节点数':'有效上游节点数'}`});
      }else if(r.temporal_join==='asof_external'){
        right.semantic.fields.filter(f=>['number','float','integer','decimal'].includes(f.physical_type)&&['measurement','currency','percentage'].includes(f.semantic_type)).forEach(f=>
          rules.push({name:'f'+(rules.length+1),source_alias:r.right_alias,operation:'external_value',relation:r.name,column:f.source_column,label:`${right.label} / 目标时间 ${f.source_column}（需目标时刻）`}));
      }else right.semantic.fields.filter(f=>['number','float','integer','decimal'].includes(f.physical_type)&&
        !['label','identifier','time','event','text','geospatial','vector'].includes(f.semantic_type)&&
        ![right.semantic.entity_key,right.semantic.label_mature_at,right.semantic.event_time,right.semantic.known_at,...(right.semantic.primary_key||[])].includes(f.source_column)).forEach(f=>rules.push({name:'f'+(rules.length+1),source_alias:r.right_alias,operation:'dimension_lookup',relation:r.name,column:f.source_column,label:`${right.label} / ${f.source_column}`}));
    });
    candidates=taskDraft?.candidate_mode?(taskDraft.candidate_rules||[]).map(r=>({...r,label:candidateLabel(r)})):rules.slice(0,48);
    return `<form id="tp-df-task" class="tp-df-form"><details><summary>业务任务模板</summary><label class="field">场景<select data-task-business-template><option value="vehicle_sales">汽车销量</option><option value="material_price">物料价格</option><option value="work_order_demand">工单需求</option><option value="equipment_temperature">设备运行</option><option value="equipment_failure">设备故障分类</option></select></label><button type="button" class="button" data-df="task-business-template">审核字段建议</button><p data-task-business-note class="muted small"></p></details><div class="grid grid-3"><label class="field"><span>预测样本来源</span><select name="anchor_alias" data-df-anchor>${opts}</select></label>
      <label class="field"><span>任务的数据方式</span><select name="anchor_kind" data-df-anchor-kind><option value="row_independent" ${independent?'selected':''}>独立样本（每行一条）</option><option value="temporal" ${independent?'':'selected'}>按历史时间预测</option></select></label>
      <label class="field"><span>真实结果 Y</span>${select('target_column',acols,taskDraft?.target_column||y)}</label></div>
      ${independent?`<div class="tp-df-suggestion"><b>普通表格 · 不需要时间列</b><p class="muted small">保留原始数据行号作为稳定样本标识；仅使用经审核的结果发生前特征。验证只能采用 K 折、分类分层 K 折或经实体键确认的分组 K 折，不能声称时间外推。</p>
      <label class="field"><span>样本唯一编号（没有时可按签名源行号生成）</span>${select('anchor_id',acols,taskDraft?.anchor_id||sem.primary_key?.[0]||'','自动按源行号')}</label>
      <label class="field"><span>特征早于结果的审核依据</span><textarea name="availability_review" rows="2" required minlength="12" placeholder="例如：采集设备参数后，才进行下道工序质量检验">${h(taskDraft?.availability_review||'')}</textarea></label></div>`:
      `<div class="grid grid-3"><label class="field"><span>样本唯一 ID</span>${select('anchor_id',acols,taskDraft?.anchor_id||sem.primary_key?.[0]||sem.entity_key)}</label>
      <label class="field"><span>做预测的时刻</span>${select('decision_at',acols,taskDraft?.decision_at||sem.event_time)}</label>
      <label class="field"><span>预测目标时刻（外生预测时必填）</span>${select('target_at',acols,taskDraft?.target_at||'','不指定目标时刻列')}</label></div>
      <label class="field"><span>固定预测跨度（小时，可选）</span><input type="number" name="forecast_hours" min="1" max="8760" value="${h(taskDraft?.forecast_horizon_seconds?taskDraft.forecast_horizon_seconds/3600:'')}" placeholder="例如24，预测24小时后的真实值"><small>仅用于已审核的实际观测序列，按同实体及精确目标时间寻找未来 Y；与目标时刻列二选一。固定时长以 UTC 秒计，不代表自然月。</small></label>
      <div class="grid grid-2"><label class="field"><span>自然月预测步长（可选）</span><input type="number" name="forecast_months" min="1" max="12" value="${h(taskDraft?.calendar_horizon?.months||'')}" placeholder="例如 3，预测 3 个自然月后"></label><label class="field"><span>月度时间基准</span><select name="forecast_month_alignment"><option value="month_start" ${taskDraft?.calendar_horizon?.alignment==='month_end'?'':'selected'}>月初</option><option value="month_end" ${taskDraft?.calendar_horizon?.alignment==='month_end'?'selected':''}>月末</option></select><small>与固定小时、目标时刻列互斥，使用已确认源时区，保留当地时分秒。</small></label></div>
      <label class="field"><span>冻结训练数据的截止时间</span><input type="text" name="training_cutoff" value="${h(taskDraft?.training_cutoff||'')}" placeholder="2026-11-20T23:59:59+08:00" required><small>必须带时区偏移（如 +08:00 或 Z）。</small></label>`}
      <details><summary>增强特征（可选，需审核）</summary><div class="grid grid-2">
      ${independent?'':`<label class="field"><span>历史窗口数值字段</span>${select('history_column',sem.fields?.filter(f=>['number','float','integer','decimal'].includes(f.physical_type)&&!([sem.entity_key,sem.event_time,sem.known_at].includes(f.source_column))&&(f.source_column!==y||anchor.binding.asset_id.startsWith('series:'))).map(f=>f.source_column)||[],taskDraft?.history_column||(anchor.binding.asset_id.startsWith('series:')?'target':''),'不使用历史窗口')}</label>
      <label class="field"><span>历史窗口统计量</span><select name="history_operation">${[['history_mean','均值'],['history_last','最近可用值'],['history_min','最小值'],['history_max','最大值'],['history_sum','总和'],['history_std','总体标准差'],['history_median','中位数'],['history_range','极差'],['history_p90','P90'],['history_mad','中位绝对偏差'],['history_zero_fraction','零值占比'],['history_skew','总体偏度（至少8点）'],['history_excess_kurtosis','超额峰度（至少20点）'],['history_diff','最近两次历史差值'],['history_cv','变异系数（无量纲非负）']].map(([key,label])=>`<option value="${key}" ${(taskDraft?.history_operation||'history_mean')===key?'selected':''}>${label}</option>`).join('')}</select></label>
      <label class="field"><span>最少历史记录数</span><input type="number" name="history_min_points" min="1" max="4096" value="${h(taskDraft?.history_min_points||1)}"></label>
      <label class="field"><span>历史回看小时数</span><input type="number" name="history_hours" min="1" max="8760" value="${h(taskDraft?.history_hours||(anchor.binding.asset_id.startsWith('series:')?2160:24))}"></label>`}
      <label class="field"><span>类别字段</span>${select('category_column',sem.fields?.filter(f=>['category','status','boolean'].includes(f.semantic_type)&&![y,sem.entity_key].includes(f.source_column)).map(f=>f.source_column)||[],taskDraft?.category_column,'不编码类别')}</label>
      <label class="field"><span>确认的类别词表（逗号分隔，至多 8 类）</span><input name="category_values" value="${h(taskDraft?.category_values||'')}" placeholder="A,B,C"><small>词表在训练前由你确认，未知值单独编码，不对 Y 进行编码。</small></label></div>
      <p class="muted small">${independent?'类别词表需业务确认；编码只在样本表中执行。':'历史窗口只使用真实决策前且已发布的记录；缺失历史由训练折内填补。'}</p></details>
      <details><summary>编译引擎（高级）</summary><label class="field"><span>时间点关联执行器</span><select name="compile_backend"><option value="python">Python 标准引擎（无需额外依赖）</option>${independent?'':`<option value="duckdb">DuckDB SQL 关联（需本机安装，实验性）</option>`}</select></label></details>
      <div class="tp-df-line"><b>可用特征候选 X</b><label class="tp-df-choice"><input type="checkbox" name="include_transforms" ${taskDraft?.include_transforms?'checked':''}> 包含可选数值变换</label><label class="tp-df-choice"><input type="checkbox" name="include_statistical_windows" ${taskDraft?.include_statistical_windows?'checked':''}> 包含历史分布统计</label><button type="button" class="button" data-df="recommend-features">按已审核数据推荐特征</button></div><p class="muted small">${taskDraft?.candidate_mode?'已采用后端合同候选。候选只说明结构适用性，须勾选、全量预检及实际模型验证。':'当前为基础手动候选。可依据已审核标准、关联和历史窗口生成更多特征。'}</p><div class="tp-df-feature-list">${candidates.map((r,i)=>`<label class="tp-df-choice"><input type="checkbox" data-df-x="${i}" ${(taskDraft?.candidate_mode?(taskDraft.selected_candidate_names||[]).includes(r.name):taskDraft?taskDraft.features.includes(r.source_alias+':'+(r.column||r.operation)):i<Math.min(candidates.length,8)&&r.operation!=='external_value')?'checked':''}> ${h(r.label)}</label>`).join('')}</div>
      <label class="check-row"><input name="confirm" type="checkbox" required> ${independent?'已核实 X 在真实结果发生前可使用及 Y 的业务定义。':'已核实预测时点、真实标签成熟时间及全部 X 的业务含义。'}</label>
      <div class="tp-df-line"><button class="button" type="submit" name="operation" value="preview">预检查样本</button><button class="button button-primary" type="submit" name="operation" value="publish">确认并生成训练样本</button><label class="field"><span>分区行数</span><input type="number" name="partition_rows" min="100" max="20000" value="5000"></label><button class="button" type="submit" name="operation" value="partition">提交分区特征计算</button></div></form>`;
  }
  function studyPanel(){
    const reserved=new Set(['sample_id','source_row','entity_id','decision_at','target_at','feature_available_at','label_mature_at','target']);
    const cols=(view?.columns||[]).filter(x=>!reserved.has(x));
    return `<details class="tp-df-study"><summary>自动特征实验与最终留出评价</summary><p class="muted small">先冻结特征方案和留出集，仅用开发集选择特征；确认最佳方案后执行一次最终评价。同一视图及目标样本集合仅允许登记一个实验。已有普通训练记录的同一签名数据不能登记；实验期间阻断同一签名视图的普通训练。源数据仍可在其他页面查看，请使用此前未参与选择的数据。</p><button type="button" class="button" data-df="study-refresh">读取实验状态</button><div id="tp-df-study-state" aria-live="polite"></div><div id="tp-df-study-config"><div class="grid grid-2"><label class="field">任务类型<select data-study-kind><option value="tabular_regression">回归</option>${view?.forecast_contract?'':'<option value="tabular_classification">二分类</option>'}</select></label><label class="field">固定模型<select data-study-model><option value="linear">线性模型</option><option value="forest">随机森林</option></select></label><label class="field">统计筛选<select data-study-rank><option value="univariate">Pearson</option><option value="spearman">Spearman</option><option value="mutual_information">互信息</option><option value="f_score">F 分数</option><option value="chi_square_binary">二值卡方（仅二分类）</option><option value="quality_only">仅质量筛选</option></select></label><label class="field">预处理对照（可选，仅线性模型）<span class="check-row"><input type="checkbox" data-study-preprocessing value="robust">稳健缩放</span><span class="check-row"><input type="checkbox" data-study-preprocessing value="yeo_johnson">Yeo–Johnson</span><span class="check-row"><input type="checkbox" data-study-preprocessing value="pca95">PCA 95%</span></label><label class="field">开发验证折数<select data-study-folds><option value="2">2</option><option value="3">3</option></select></label><label class="field">最终留出比例<select data-study-fraction><option value="0.2">20%</option><option value="0.25">25%</option><option value="0.3">30%</option></select></label><label class="field">最多保留候选数<input data-study-limit type="number" min="1" max="15" value="4"></label><label class="field">泛化留出方式<select data-study-domain-kind><option value="none">沿用默认切分</option><option value="entity">未来时段 + 未见实体</option><option value="condition">未来时段 + 未见工况</option></select></label><label class="field">留出实体 ID（英文逗号分隔）<input data-study-domain-entities></label><label class="field">工况编码特征（直接数值编码）<select data-study-domain-feature><option value="">请选择</option>${cols.map(f=>`<option value="${h(f)}">${h(f)}</option>`).join('')}</select></label><label class="field">留出工况数值（英文逗号分隔）<input data-study-domain-values></label><label class="field">分类运行阈值（可选）<span class="check-row"><input type="checkbox" data-study-operating-point>开发折样本外分数优化</span><span class="check-row"><input type="checkbox" data-study-calibrate checked>Sigmoid 校准</span></label><label class="field">漏报单次成本<input data-study-fn-cost type="number" min="0.01" max="1000" step="any" value="5"></label><label class="field">误报单次成本<input data-study-fp-cost type="number" min="0.01" max="1000" step="any" value="1"></label><label class="field">正类值（仅二分类）<input data-study-positive></label><label class="field">负类值（仅二分类）<input data-study-negative></label></div><div class="tp-df-table"><table class="data-table"><thead><tr><th>已冻结字段</th><th>实验角色</th><th>可选消融分组</th></tr></thead><tbody>${cols.map(f=>`<tr data-study-col="${h(f)}"><td>${h(f)}</td><td><select data-study-role aria-label="${h(f)} 实验角色"><option value="omit">不使用</option><option value="base">基础特征</option><option value="candidate">候选特征</option></select></td><td><select data-study-ablation aria-label="${h(f)} 消融分组"><option value="">无</option><option value="组1">组1</option><option value="组2">组2</option><option value="组3">组3</option></select></td></tr>`).join('')}</tbody></table></div><p class="muted small">至少选择一项基础特征和一项候选特征，合计最多16项。仅候选特征可分配消融组。</p><label class="check-row"><input type="checkbox" data-study-compare-forest> 线性模型与随机森林同折比较（仅线性基线）</label><button type="button" class="button" data-df="study-recommend">训练区间预处理推荐</button><div id="tp-df-study-recommendation" aria-live="polite"></div><button type="button" class="button" data-df="study-preview">生成并审阅实验计划</button><label class="field">自动规划最大开发拟合次数<input type="number" data-study-fit-budget min="6" max="27" value="12"></label><button type="button" class="button" data-df="study-auto-plan">按统计证据及预算自动规划</button><div id="tp-df-study-preview"></div></div></details>`;
  }
  function studyRequest(config){
    const v=k=>config.querySelector(`[data-study-${k}]`).value;
    const baseline=[],candidates=[],ablation_groups={};
    for(const row of config.querySelectorAll('[data-study-col]')){
      const role=row.querySelector('[data-study-role]').value, name=row.dataset.studyCol, group=row.querySelector('[data-study-ablation]').value;
      if(role==='base')baseline.push(name);
      if(role==='candidate'){candidates.push(name);if(group)(ablation_groups[group]??=[]).push(name);}
    }
    const domainKind=config.querySelector('[data-study-domain-kind]')?.value||'none';let domain={};
    if(domainKind==='entity'){const entities=v('domain-entities').split(',').map(x=>x.trim()).filter(Boolean);if(!entities.length)throw Error('请填写留出实体编码');domain={domain_holdout:{kind:'entity',entities}};}
    if(domainKind==='condition'){const feature=v('domain-feature'),raw=v('domain-values').split(',').map(x=>x.trim()).filter(Boolean),values=raw.map(Number);if(!feature||!values.length||values.some(x=>!Number.isFinite(x)))throw Error('请填写直接工况编码特征和数值');if(baseline.includes(feature)||candidates.includes(feature))throw Error('工况分组字段仅用于评价，应设为不使用');domain={domain_holdout:{kind:'condition',condition_feature:feature,condition_values:values}};}
    const kind=v('kind');let operating={};if(kind==='tabular_classification'&&config.querySelector('[data-study-operating-point]')?.checked){const fn=Number(v('fn-cost')),fp=Number(v('fp-cost'));if(!(fn>0&&fn<=1000&&fp>0&&fp<=1000))throw Error('误报与漏报成本须在 0–1000 之间且大于0');operating={operating_point:{false_negative_cost:fn,false_positive_cost:fp,calibrate:!!config.querySelector('[data-study-calibrate]')?.checked}};}return {...domain,...operating,baseline,candidates,ablation_groups,...(config.querySelector('[data-study-compare-forest]')?.checked?{compare_forest:true}:{}),preprocessing_candidates:Array.from(config.querySelectorAll('[data-study-preprocessing]:checked'),x=>x.value),task_kind:kind,positive_label:kind==='tabular_classification'?v('positive').trim():null,negative_label:kind==='tabular_classification'?v('negative').trim():null,model:v('model'),folds:Number(v('folds')),test_fraction:Number(v('fraction')),policy:{rank_method:v('rank'),max_selected:Number(v('limit'))}};
  }
  const studyMode=mode=>({forward_time:'前向时间留出',future_domain_holdout:'未来时段及未见业务分组留出',heldout_entities:'按实体留出',independent_rows:'独立样本留出'}[mode]||mode);
  function studyPlanPreview(payload){const p=payload.plan,m=p.membership;
    return `<p><b>${h(studyMode(m.mode))}</b> · 开发 ${h(m.development.rows)} 行 · 最终留出 ${h(m.final_test.rows)} 行 · 截止前未成熟而剔除 ${h(m.purged_unmatured.rows)} 行</p>${m.cutoff_utc?`<p>最终留出起点 ${h(m.cutoff_utc)}</p>`:''}${m.domain?`<p>留出 ${h(m.domain.kind==='entity'?'实体':'工况')}：${h(m.domain.heldout_values.join('、'))}；跨域或时间范围之外另排除 ${h(m.excluded_domain_time.rows)} 行；开发域 ${h(m.domain.development_domain_count)} 个。</p>`:''}<div class="tp-df-table"><table class="data-table"><thead><tr><th>实验组</th><th>特征</th></tr></thead><tbody>${p.variants.map(x=>`<tr><td>${h(x.id)} ${h(x.group||'')} ${x.preprocessing?' · '+h(x.preprocessing):''}</td><td>${h(x.selection?'逐训练折统计筛选':x.features.join('、'))}</td></tr>`).join('')}</tbody></table></div><p>开发验证：${m.folds.map(f=>`${f.train.rows}/${f.validation.rows}`).join('；')}（训练/验证）</p><label class="check-row"><input type="checkbox" data-study-confirm> 已审核固定模型、目标标签、特征和验证划分</label><label class="check-row"><input type="checkbox" data-study-unseen> 已确认留出数据未用于此前的特征或模型选择</label><button type="button" class="button button-primary" data-df="study-submit">冻结并提交开发实验</button><p class="muted small">预处理仅在训练折拟合；若候选不适用则明确失败。冻结后不能更换实验方案。计划签名 ${h(payload.plan_sha256)}</p>`;
  }
  async function checkedStudyPolicy(id,stateSha){const meta=await api('/task-views/'+u(id)+'/frozen-study');if(meta.state_sha256!==stateSha||!meta.classification_policy?.policy_sha256)throw Error('冻结模型或分类策略已改变，请刷新实验');return meta.classification_policy.policy_sha256;}
  function studyResult(s){
    if(s.status==='not_created')return '<p class="muted">尚未登记实验。</p>';
    const statuses={queued:'排队',running:'开发实验运行中',development_ready:'开发完成，等待最终评价确认',final_queued:'最终评价排队',final_running:'最终评价执行中',completed:'完成',failed:'失败'};
    const labels={forest_all:'随机森林全特征对照',baseline:'基础组',all:'全特征组',selected:'统计筛选组',preprocess_robust:'稳健缩放对照',preprocess_yeo_johnson:'Yeo–Johnson 对照',preprocess_pca95:'PCA 95% 对照'};
    let out=`<p><b>${h(statuses[s.status]||s.status)}</b> · ${h(s.done)}/${h(s.total)} 次拟合 · ${h(studyMode(s.plan?.membership?.mode))}</p>${s.error?`<p class="helper danger">${h(s.error)}</p>`:''}`;
    if(s.automatic_plan)out+=`<p class="muted small">自动规划：开发预算 ${h(s.automatic_plan.max_development_fits)} 次，实际计划 ${h(s.automatic_plan.development_fits)} 次；计划摘要 <code>${h(s.automatic_plan.auto_plan_sha256.slice(0,16))}…</code>。重试沿用已登记计划。</p>`;
    if(s.development){const d=s.development;
      out+=`<p>开发集指标 ${h(d.metric)}；该结果用于选择方案。</p><div class="tp-df-table"><table class="data-table"><thead><tr><th>实验组</th><th>均值</th><th>标准差</th><th>较基础组改善</th><th>移除组损失</th><th>逐折分数</th></tr></thead><tbody>${d.variants.map(r=>`<tr><td>${h(labels[r.id]||r.id)}${r.id===d.winner?' · 选定':''}</td><td>${num(r.mean_metric)}</td><td>${num(r.std_metric)}</td><td>${num(r.mean_improvement)}</td><td>${num(r.removal_loss_vs_all?.mean)}</td><td>${h(r.folds.map(f=>num(f.metrics[d.metric])).join(' / '))}</td></tr>`).join('')}</tbody></table></div><p>冻结最终特征：${h(d.frozen_features.join('、'))}；预处理：${h(d.frozen_preprocessing||'默认')}</p><p>统计筛选跨折 Jaccard 一致性：${num(d.selection_stability?.mean_pairwise_jaccard)}；移除组损失为正表示移除后效果下降。</p>`;
      const preprocessing=d.variants.flatMap(v=>v.folds.filter(f=>f.cost?.preprocessing).map(f=>({variant:v.id,fold:f.fold,...f.cost.preprocessing})));
      if(preprocessing.length)out+=`<details><summary>逐训练折预处理拟合证据（${h(preprocessing.length)}项）</summary><ul>${preprocessing.map(p=>`<li>${h(p.variant)} · 折${h(p.fold)} · 训练 ${h(p.training_rows)} 行 · ${h(p.input_features.length)}→${h(p.output_features)} 列 · <code>${h(p.train_x_sha256.slice(0,16))}…</code><details><summary>实际拟合参数</summary><pre>${h(JSON.stringify(p.fitted_parameters,null,2))}</pre></details></li>`).join('')}</ul></details>`;
      if(d.classification_operating_point){const o=d.classification_operating_point;out+=`<p>开发折阈值：${o.threshold==null?'证据不足':num(o.threshold)}；正类 ${h(o.positive_rows)} / ${h(o.rows)}；校准状态 ${h(o.calibration_status||o.status)}；该开发分数已用于选择方案，最终评价独立。</p>`;}
      if(s.status==='development_ready')out+=`<label class="check-row"><input type="checkbox" data-study-final-confirm> 确认冻结方案，执行一次最终留出评价</label><button type="button" class="button button-primary" data-df="study-final" data-development-sha="${h(s.development_sha256)}">提交最终评价</button>`;
    }
    if(s.final){const f=s.final;out+=`<h4>最终留出结果</h4><p>${h(f.metric)}：<b>${num(f.metrics[f.metric])}</b> · 训练均值基线 ${num(f.naive_train_mean_metrics[f.metric])} · ${h(f.membership.final_test.rows)} 条留出样本</p><details><summary>留出预测及来源标识（前20行）</summary><div class="tp-df-table"><table class="data-table"><thead><tr><th>样本 ID</th><th>实际</th><th>预测</th></tr></thead><tbody>${f.predictions.slice(0,20).map(r=>`<tr><td>${h(r.sample_id)}</td><td>${num(r.actual)}</td><td>${num(r.prediction)}</td></tr>`).join('')}</tbody></table></div></details><p class="muted small">结果签名 ${h(s.final_sha256)}；仅评价冻结的方案，不提供候选方案的最终留出排名。源数据访问权限未改变。</p>`;}
    if(s.final?.classification_evidence){const a=s.final.classification_evidence;out+=`<h4>分类评价（固定阈值 ${num(a.threshold)}）</h4><p>正类 ${h(a.positive_rows)} / ${h(a.rows)}；TP ${h(a.tp)}，FP ${h(a.fp)}，TN ${h(a.tn)}，FN ${h(a.fn)}；漏报率 ${a.false_negative_rate==null?'—':num(100*a.false_negative_rate)+'%'}，误报率 ${a.false_positive_rate==null?'—':num(100*a.false_positive_rate)+'%'}。AP ${num(a.average_precision)}；梯形 PR-AUC ${num(a.pr_auc_trapezoid)}。阈值固定，不根据最终留出集优化。</p>`;}
    if(s.final?.classification_operating_point){const o=s.final.classification_operating_point;const a=o.selected_adjusted;out+=`<h4>开发集冻结的分类阈值对照</h4>${a?`<p>阈值 ${num(o.threshold)}；漏报 ${h(a.fn)}，误报 ${h(a.fp)}；FNR ${a.false_negative_rate==null?'—':num(100*a.false_negative_rate)+'%'}，FPR ${a.false_positive_rate==null?'—':num(100*a.false_positive_rate)+'%'}；Brier ${num(o.raw_brier)} → ${num(o.adjusted_brier)}；每条加权成本 ${num(o.fixed_raw_cost_per_row)} → ${num(o.selected_cost_per_row)}。</p>`:`<p>开发证据不足，未调整阈值。</p>`}<p class="muted small">冻结评价证据；可在下方显式选择已评价的分类策略，原始分数保持不变。</p>`;}
    if(s.status==='completed'&&s.final?.model_state_sha256){const f=s.final;out+=`<details><summary>使用已冻结的表格模型与预处理（数值预览）</summary><p>实际拟合状态已保存，无需重新训练。此入口只接受已经构造完成的 X，不能替代业务原始数据的时间点编译和审核，不登记为正式预测资产。</p><p>字段顺序：${h(f.features.join('、'))}</p><label class="field">预计算 X 数值矩阵（JSON，每行一条样本；缺失用 null）<textarea data-study-infer-rows rows="4" placeholder="${h(JSON.stringify([f.features.map(()=>null)]))}"></textarea></label><label class="check-row"><input type="checkbox" data-study-infer-confirm> 确认矩阵字段及顺序与训练一致，了解其来源和可用时点需要另行核实。</label>${f.classification_operating_point?.status==='evaluated'?'<label class="check-row"><input type="checkbox" data-study-infer-policy> 同时应用已评价的冻结校准与阈值（内部试用）</label>':''}<button type="button" class="button" data-df="study-frozen-predict" data-state-sha="${h(f.model_state_sha256)}" data-features="${h(JSON.stringify(f.features))}">计算冻结模型预测</button><div data-study-infer-result></div></details><details><summary>从新业务数据生成正式冻结预测</summary><p>保留训练字段、单位及关联。先导入新资产并核对版本；目标列及专属成熟时间可留空。原始记录编号从1开始（不含表头）。</p><label class="field">新锚点资产 ID<input data-study-raw-asset></label><label class="field">数据版本 ID<input data-study-raw-version></label><label class="field">兼容性审核说明（至少12字）<input data-study-raw-review></label><label class="check-row"><input type="checkbox" data-study-raw-review-confirm> 确认使用原特征定义、单位、关联及数据时点语义审核新资产。</label><button type="button" class="button" data-df="study-raw-review">审核并冻结新数据组合</button><label class="field">新数据组合 ID<input data-study-raw-bundle></label><label class="field">替换资产的审核说明（JSON，别名到说明）<textarea data-study-raw-replacements rows="2">{}</textarea></label><label class="field">预测源行号（JSON数组，1–5000行）<textarea data-study-raw-rows rows="2" placeholder="[131,132]"></textarea></label><label class="field">预测截止时间（时序必填，独立样本留空）<input data-study-raw-cutoff placeholder="2026-11-27T00:00:00Z"></label><label class="check-row"><input type="checkbox" data-study-raw-confirm> 确认所选行在训练范围之外且目标尚未观测。</label>${f.classification_operating_point?.status==='evaluated'?'<label class="check-row"><input type="checkbox" data-study-raw-policy> 同时保存已评价的校准分数及预测类别（内部试用）</label>':''}<button type="button" class="button" data-df="study-raw-predict" data-state-sha="${h(f.model_state_sha256)}">编译特征并生成正式预测</button><pre data-study-raw-result style="white-space:pre-wrap;overflow-wrap:anywhere"></pre><div data-study-raw-export></div></details>`;}
    return out;
  }
  function modelForm(){const features=modelOptions?.numeric_features||[];
    const advice=modelOptions?.recommendation||{},kind=modelDraft?.task_kind||advice.task_kind||'tabular_regression';
    const preferred=Array.isArray(modelDraft?.features)?modelDraft.features:(advice.numeric_features||features);
    const positive=modelDraft?.positive_values??(advice.positive_values||[]).join(',');
    const negative=modelDraft?.negative_values??(advice.negative_values||[]).join(',');
    const note=advice.reason||'选择业务适用的任务类型，并核查验证方案。';
    const independent=modelOptions?.anchor_kind==='row_independent';
    const strategies=modelOptions?.forecast_contract? [['temporal_holdout','按时间前向留出'],['rolling_origin','滚动多折']] : independent?(modelOptions?.repeated_entity_groups?
      [['group_kfold','按实体分组 K 折（同设备不可跨折）']]:
      [['kfold','独立样本 K 折'],['stratified_kfold','分类分层 K 折'],
      ...(modelOptions?.group_key_confirmed?[['group_kfold','按实体分组 K 折']]:[])]) :
      [['temporal_holdout','按时间前向留出'],['rolling_origin','滚动多折'],['leave_month_out','跨月份留出'],['leave_device_out','跨设备留出']];
    return `<form id="tp-df-model" class="tp-df-form"><div class="tp-df-suggestion"><b>系统建议</b><p>${h(note)}</p>
      <p class="muted small">${h(modelOptions?.row_count||0)} 条样本 · ${independent?'独立样本（无时间前向检验）':h(modelOptions?.distinct_decision_times||0)+' 个决策时刻'} · ${h(modelOptions?.target_distinct_count??'?')} 个 Y 取值。当前推荐 ${h((advice.numeric_features||[]).length)} 个非恒定数值特征，尚未通过消融验证收益。</p>
      ${(advice.warnings||[]).map(w=>`<p class="tp-df-warning">${h(w)}</p>`).join('')}</div>
      <div class="grid grid-2">${field('建模任务名称','name',modelDraft?.name||'标准化预测任务','text',true)}
      <label class="field"><span>任务类型</span><select name="task_kind" data-df-model-kind>
      <option value="tabular_regression" ${kind==='tabular_regression'?'selected':''}>数值预测（回归）</option>
      ${modelOptions?.forecast_contract?'':`<option value="tabular_classification" ${kind==='tabular_classification'?'selected':''}>二分类（需要人工确认正负类）</option>`}</select></label></div>
      <div class="grid grid-2"><label class="field"><span>验证方案</span><select name="validation_kind">
      ${strategies.map(([k,label])=>`<option value="${k}" ${k===(modelDraft?.validation_kind||advice.validation_kind||strategies[0][0])?'selected':''}>${label}</option>`).join('')}</select></label>
      ${field('验证折数','folds',modelDraft?.folds||3,'number')}</div>
      <div class="tp-df-feature-list" aria-label="模型特征选择">${features.map(f=>{
        const detail=modelOptions?.numeric_feature_profile?.find(x=>x.name===f);
        return `<label class="tp-df-choice"><input type="checkbox" data-df-model-x value="${h(f)}" ${preferred.includes(f)?'checked':''}> ${h(modelOptions?.field_visibility_contract?.[f]?candidateLabel(modelOptions.field_visibility_contract[f]&&{...modelOptions.field_visibility_contract[f],column:modelOptions.field_visibility_contract[f].source_column}):f)} ${detail?.constant?'<small>常数列，建议排除</small>':detail?`<small>缺失率 ${h((100*detail.missing_rate).toFixed(1))}%</small>`:''}</label>`;
      }).join('')}</div>
      ${kind==='tabular_classification'?`<div class="tp-df-class-labels"><b>正负标签映射</b><p class="muted small">具体哪一种是不良/故障由业务定义；下方是可编辑的草案。</p>
      <div class="grid grid-2">${field('正类标签','positive_values',positive)}${field('负类标签','negative_values',negative)}</div>
      <small>当前观测标签：${h((modelOptions?.target_values||[]).join('、'))}；仅 0/1 自动填入候选，提交仍需审批。</small></div>`:''}
      <label class="check-row"><input type="checkbox" name="confirm_target" required> 我已核对 Y 的含义、类别映射（如适用）。</label>
      <label class="check-row"><input type="checkbox" name="confirm_availability" required> 我已确认 X 通过预测时点审计。</label>
      <label class="check-row"><input type="checkbox" name="confirm_split" required> 我已确认留出方式符合实际预测使用场景。</label>
      <label class="check-row"><input type="checkbox" name="queue_after_approval"> 审批通过后立即进入训练队列（可取消）。</label>
      <button type="submit" class="button button-primary">创建模型任务并检查</button>
      <p class="muted small">此入口接通普通回归、二分类和固定预测跨度的直接回归；原生序列模型仍在模型管理中配置。不会自动批准或启动训练。</p></form>`;
  }
  const val=(form,name)=>form.elements[name]?.value||'';
  async function onSemantic(form){const cols=columns();const choice=name=>val(form,name)||null;
    const shape=choice('shape'),known=choice('known_at'),entity=choice('entity_key');
    const shapes=[shape,...[...(form.querySelectorAll?.('[data-df-extra-shape]:checked')||[])].map(e=>e.value).filter(x=>x!==shape)];
    if(shapes.some(x=>['event','external'].includes(x))&&(!choice('event_time')||!known))
      throw Error('事件和外生数据必须明确业务时间与已知发布时间');
    if(shapes.includes('panel')&&(!entity||!choice('event_time')))
      throw Error('多设备时序必须明确实体键和观测时间');
    if(shapes.includes('edge')&&(!choice('primary_key')||!choice('edge_source')||!choice('edge_target')||!choice('edge_relation')||!known))
      throw Error('图关系必须明确边 ID、起止节点、关系类型和发布时间');
    if(shapes.includes('label')&&!choice('label_mature_at'))
      throw Error('标签数据必须指定结果成熟时刻');
    const fields=cols.map((c,i)=>({source_column:c,
       physical_type:(pending.suggestions.fields||[]).find(f=>f.name===c)?.physical_type||'unknown',
       semantic_type:form.querySelector(`[data-df-semantic="${i}"]`)?.value||'unknown',
       status:'confirmed',nullable:true,review_note:''}));
    const semantic={asset_id:pending.asset_id,version_id:pending.version_id,
      shapes,grain:val(form,'grain'),fields,primary_key:choice('primary_key')?[choice('primary_key')]:[],
      entity_key:entity,entity_namespace:(entity||shapes.includes('edge')||shapes.includes('hierarchy'))?choice('entity_namespace'):null,
      event_time:choice('event_time'),known_at:known,
      label_mature_at:choice('label_mature_at'),valid_from:choice('valid_from'),valid_to:choice('valid_to'),
      edge_source:choice('edge_source'),edge_target:choice('edge_target'),edge_relation:choice('edge_relation'),
      hierarchy_parent:choice('hierarchy_parent'),hierarchy_child:choice('hierarchy_child'),
      record_mode:choice('record_mode')||'unknown',
      availability:known?'known_time':'reviewed_static',time_zone:val(form,'time_zone'),
      confirmed:true,review_note:val(form,'review_note')};
    const result=await api('/semantics',semantic),alias='a'+(reviewed.length+1);
    reviewed.push({binding:{alias,asset_id:semantic.asset_id,version_id:semantic.version_id,
      semantic_sha256:result.semantic_sha256},semantic,label:pending.label});pending=null;bundle=null;relations=[];relationAudit=null;view=null;preview=null;model=null;taskDraft=null;anchorAlias=null;targetColumn=null;render();await persistDraft();alert('已核对 '+result.checked_rows+' 条完整数据；可继续添加关联表。');
  }
  async function loadCandidates(){const result=await api('/relations/suggest',{anchor_alias:anchorAlias||reviewed[0].binding.alias,assets:reviewed.map(x=>x.binding)});
    const old=new Map(relations.map(r=>[r.name,r]));
    relations=[...result.candidates.map(x=>old.get(x.name)||({...x,selected:false})),
      ...relations.filter(r=>r.name.startsWith('manual_'))];relationAudit=null;render();alert(result.candidates.length?'关联为建议，请逐项勾选并审阅。':'未发现符合时间及命名空间约束的安全关联。');}
  function bundleSpec(confirm=false){return {name:'标准化数据集合',assets:reviewed.map(x=>x.binding),
    relations:relations.filter(x=>x.selected).map(({name,left_alias,right_alias,left_key,right_key,cardinality,temporal_join,crosswalk_id})=>
      ({name,left_alias,right_alias,left_key,right_key,cardinality,temporal_join,...(crosswalk_id?{crosswalk_id}:{})})),confirm};}
  async function auditRelations(){relationAudit=await api('/relations/preview',bundleSpec());render();
    alert(relationAudit.status==='blocked'?'关联质量存在阻断项，请修改关系后重试。':'已审阅结构键与关联基数；请留意未匹配记录。',relationAudit.status==='blocked');}
  async function freeze(){const proposal=bundleSpec();relationAudit=await api('/relations/preview',proposal);
    if(relationAudit.status==='blocked'){render();throw Error('关系质量存在阻断项，请查看质量预检后调整');}
    view=null;preview=null;model=null;modelDraft=null;taskDraft=null;bundle=await api('/bundles',{...proposal,confirm:true});activeStep=2;render();await persistDraft();}
  function readCalendar(form){const raw=val(form,'forecast_months');if(!raw)return null;const months=Number(raw);if(!Number.isInteger(months)||months<1||months>12)throw Error('自然月预测步长须为1—12');return {months,alignment:val(form,'forecast_month_alignment')||'month_start'};}
  function taskSpec(form,confirm=false){const anchor=reviewed.find(x=>x.binding.alias===val(form,'anchor_alias'))||reviewed[0];
    const independent=val(form,'anchor_kind')==='row_independent';
    const cutoff=val(form,'training_cutoff').trim();
    if(!independent&&(!/(?:Z|[+-]\d{2}:\d{2})$/i.test(cutoff)||Number.isNaN(Date.parse(cutoff))))throw Error('训练截止日期需要明确时区，例如 2026-11-20T23:59:59+08:00');
    if(independent&&val(form,'availability_review').trim().length<12)throw Error('独立样本需要填写结果发生前 X 已可获得的审核依据（至少 12 字）');
    const chosen=[...form.querySelectorAll('[data-df-x]:checked')].map(x=>candidates[Number(x.dataset.dfX)]).filter(Boolean).map(({label,...rule})=>rule);
    const horizon=val(form,'forecast_hours')?Number(val(form,'forecast_hours'))*3600:null;
    const calendar=readCalendar(form);
    if(calendar&&(independent||horizon!==null||val(form,'target_at')||val(form,'compile_backend')==='duckdb'))throw Error('自然月预测须按时间预测、使用 Python，并且不能同时指定固定时长或目标时刻列');
    if(horizon!==null&&(!Number.isInteger(horizon)||horizon<3600||horizon>31536000||independent||val(form,'target_at')||val(form,'compile_backend')==='duckdb'))throw Error('固定预测跨度需要按时间预测、Python引擎和1—8760小时，且不能同时指定目标时刻列');
    if(chosen.some(x=>x.operation==='external_value')&&!val(form,'target_at')&&!horizon&&!calendar)throw Error('选择外生预测特征时，必须指定预测目标时刻列');
    const history=val(form,'history_column');
    if(history){if(independent)throw Error('独立样本不能使用历史窗口；请切换按时间预测');const hours=Number(val(form,'history_hours')||(anchor.binding.asset_id.startsWith('series:')?2160:24));
      if(!Number.isInteger(hours)||hours<1||hours>8760)throw Error('历史窗口必须为 1—8760 小时');
      const points=Number(val(form,'history_min_points')||1),operation=val(form,'history_operation')||'history_mean';
      if(!Number.isInteger(points)||points<1||points>4096)throw Error('最少历史记录数必须为 1—4096');
      const rule={name:'window_mean_1',source_alias:anchor.binding.alias,operation:'history_mean',column:history,lookback_seconds:hours*3600,min_history_points:points};
      rule.operation=operation;if(operation!=='history_mean')rule.name='window_'+operation.slice(8)+'_1';chosen.push(rule);}
    const cat=val(form,'category_column');
    if(cat){const values=val(form,'category_values').split(',').map(x=>x.trim()).filter(Boolean);
      if(!values.length||values.length>8||new Set(values).size!==values.length)throw Error('类别词表需要 1—8 个不同值');
      chosen.push({name:'category_1',source_alias:anchor.binding.alias,operation:'category_onehot',column:cat,categories:values,unknown_policy:'other'});}
    return {bundle_id:bundle.bundle_id,anchor_alias:anchor.binding.alias,anchor_kind:independent?'row_independent':'temporal',
      anchor_id:val(form,'anchor_id')||null,
      decision_at:independent?null:val(form,'decision_at'),target_at:independent?null:(val(form,'target_at')||null),
      target_column:val(form,'target_column'),forecast_horizon_seconds:horizon,calendar_horizon:calendar,availability_review:independent?val(form,'availability_review'):null,
      training_cutoff:independent?null:new Date(cutoff).toISOString(),features:chosen,compile_backend:val(form,'compile_backend')||'python',confirm,max_rows:20000};
  }
  async function onTask(form,operation){const spec=taskSpec(form,operation==='publish'||operation==='partition');
    taskDraft={include_transforms:!!form.querySelector?.('[name=include_transforms]')?.checked,include_statistical_windows:!!form.querySelector?.('[name=include_statistical_windows]')?.checked,candidate_mode:!!taskDraft?.candidate_mode,candidate_rules:taskDraft?.candidate_rules||[],selected_candidate_names:spec.features.map(r=>r.name),anchor_alias:val(form,'anchor_alias'),anchor_kind:spec.anchor_kind,availability_review:spec.availability_review,
      anchor_id:val(form,'anchor_id')||null,decision_at:spec.decision_at,target_at:spec.target_at,forecast_horizon_seconds:spec.forecast_horizon_seconds,calendar_horizon:spec.calendar_horizon,target_column:val(form,'target_column'),training_cutoff:spec.training_cutoff||null,features:spec.features.filter(r=>!r.operation.startsWith('history_')&&r.operation!=='category_onehot').map(r=>r.source_alias+':'+(r.column||r.operation)),history_column:val(form,'history_column')||null,history_operation:val(form,'history_operation')||'history_mean',history_min_points:Number(val(form,'history_min_points')||1),history_hours:Number(val(form,'history_hours')||(reviewed.find(x=>x.binding.alias===val(form,'anchor_alias'))?.binding.asset_id.startsWith('series:')?2160:24)),category_column:val(form,'category_column')||null,category_values:val(form,'category_values')};
    if(!spec.features.length)throw Error('至少选择一个业务自变量 X');
    let resultMessage='',resultError=false;
    if(operation==='partition'){
      const project=pid,size=Number(val(form,'partition_rows')||5000);
      if(!Number.isInteger(size)||size<100||size>20000)throw Error('分区行数须为100–20000');
      if(spec.compile_backend!=='python'||(bundle.assets?.length>1&&spec.anchor_kind!=='temporal'))throw Error('分区计算使用 Python 后端；多源关联须选择有时间轴的任务。');
      const d=await api('/partition-jobs',{specification:spec,partition_rows:size});
      if(pid!==project||!form.isConnected)return;showArea('large');
      await persistDraft();await refreshPartitionJobs();
      if(pid!==project)return;
      alert('分区任务已提交：'+d.job_id.slice(0,12)+'。可在分区计算任务中查看进度。');return;
    }
    if(operation==='preview'){view=null;model=null;modelDraft=null;modelOptions=null;evaluation=null;selectedLineage=null;preview=await api('/task-views/preview',spec);resultMessage=preview.row_count>=80?'已预检查样本和时间点关联；请核对结果后再发布。':'仅生成 '+preview.row_count+' 个样本，原有表格训练器要求至少 80 行；请补充数据后再发布。';resultError=preview.row_count<80;}
    else {const candidate=await api('/task-views/preview',spec);
      if(candidate.row_count<80)throw Error('当前仅 '+candidate.row_count+' 个样本，训练器至少要求 80 行。请补充数据后重新生成。');
      const published=await api('/task-views/materialize',spec);
      const verified=await api('/task-views/'+u(published.view_id)+'/model-task/preview');
      view=published;modelOptions=verified;preview=null;modelDraft=null;model=null;evaluation=null;selectedLineage=null;evidenceError=null;activeStep=3;resultMessage='模型输入已冻结并通过签名校验，可以直接建模。';}
    render();alert(resultMessage,resultError);await persistDraft();
  }
  async function onModel(form){const kinds=val(form,'task_kind');const labels=n=>val(form,n).split(',').map(x=>x.trim()).filter(Boolean);
    const request={name:val(form,'name'),task_kind:kinds,features:[...form.querySelectorAll('[data-df-model-x]:checked')].map(x=>x.value),
      validation_kind:val(form,'validation_kind'),folds:Number(val(form,'folds')),
      positive_values:kinds==='tabular_classification'?labels('positive_values'):[],
      negative_values:kinds==='tabular_classification'?labels('negative_values'):[],
      confirm_target:form.elements.confirm_target.checked,
      confirm_availability:form.elements.confirm_availability.checked,
      confirm_split:form.elements.confirm_split.checked,
      queue_after_approval:form.elements.queue_after_approval.checked};
    captureModelDraft();
    model=await api('/task-views/'+u(view.view_id)+'/model-task',request);evaluation=null;selectedLineage=null;evidenceError=null;render();await persistDraft();alert('任务已创建；请查看预检查状态和运行记录。');
  }
  function captureModelDraft(){const form=ctx.root.querySelector('#tp-df-model');if(!form||!view)return;
    const names=n=>form.elements?.[n]?.value||'';
    modelDraft={name:names('name'),task_kind:names('task_kind'),validation_kind:names('validation_kind'),
      folds:Number(names('folds')||3),features:[...form.querySelectorAll('[data-df-model-x]:checked')].map(x=>x.value),
      positive_values:names('positive_values'),negative_values:names('negative_values')};
  }
  function captureDraft(){const form=ctx.root.querySelector('#tp-df-task');if(!form||!bundle)return;
    const names=n=>form.elements?.[n]?.value||'';
    taskDraft={include_transforms:!!form.querySelector?.('[name=include_transforms]')?.checked,include_statistical_windows:!!form.querySelector?.('[name=include_statistical_windows]')?.checked,candidate_mode:!!taskDraft?.candidate_mode,candidate_rules:taskDraft?.candidate_rules||[],selected_candidate_names:[...form.querySelectorAll('[data-df-x]:checked')].map(x=>candidates[Number(x.dataset.dfX)]?.name).filter(Boolean),anchor_alias:names('anchor_alias'),anchor_kind:names('anchor_kind')||'temporal',availability_review:names('availability_review')||null,
      anchor_id:names('anchor_id')||null,
      decision_at:names('decision_at')||null,target_at:names('target_at')||null,forecast_horizon_seconds:names('forecast_hours')?Number(names('forecast_hours'))*3600:null,calendar_horizon:names('forecast_months')?{months:Number(names('forecast_months')),alignment:names('forecast_month_alignment')||'month_start'}:null,target_column:names('target_column'),
      training_cutoff:names('training_cutoff'),
      history_column:names('history_column')||null,history_operation:names('history_operation')||'history_mean',history_min_points:Number(names('history_min_points')||1),history_hours:Number(names('history_hours')||24),
      category_column:names('category_column')||null,category_values:names('category_values'),
      features:[...form.querySelectorAll('[data-df-x]:checked')].map(x=>{const r=candidates[Number(x.dataset.dfX)];return r?.source_alias+':'+(r?.column||r?.operation)}).filter(Boolean)};
  }
  function persistDraft(){if(!pid)return Promise.resolve();
    const projectId=pid,request=ctx.req;
    const state={reviewed:reviewed.map(x=>({binding:x.binding,label:x.label})),relations:relations.map(x=>({
      name:x.name,left_alias:x.left_alias,right_alias:x.right_alias,left_key:x.left_key,
      right_key:x.right_key,cardinality:x.cardinality,temporal_join:x.temporal_join,...(x.crosswalk_id?{crosswalk_id:x.crosswalk_id}:{}),selected:!!x.selected})),
      bundle_id:bundle?.bundle_id||null,view_id:view?.view_id||null,task:taskDraft||null,
      stage:activeStep,model:view?modelDraft:null};
    saveQueue=saveQueue.catch(()=>{}).then(()=>{
      if(pid!==projectId)return null;
      return request('/projects/'+u(projectId)+'/data-foundation/workflow-draft',{
        method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({...state,expected_revision:draftRevision})});
    }).then(result=>{if(result&&pid===projectId)draftRevision=result.revision;return result;});
    return saveQueue.catch(e=>{alert('草稿保存失败：'+e.message,true);return null;});
  }
  async function restoreDraft(){let data;
    try{data=await api('/workflow-draft')}catch(e){return;}
    if(data?.status!=='restored')return;
    reviewed=data.reviewed||[];relations=data.relations||[];draftRevision=data.revision||0;
    taskDraft=data.task||null;modelDraft=data.model||null;activeStep=data.stage||(data.view_id?3:data.bundle_id?2:1);
    anchorAlias=taskDraft?.anchor_alias||reviewed[0]?.binding?.alias||null;
    targetColumn=taskDraft?.target_column||null;
    if(data.bundle_id)bundle=await api('/bundles/'+u(data.bundle_id));
    if(data.view_id){view=await api('/task-views/'+u(data.view_id));
      try{modelOptions=await api('/task-views/'+u(data.view_id)+'/model-task/preview');}
      catch(e){modelOptions=null;}
      try{const last=await api('/task-views/'+u(data.view_id)+'/model-task/latest');
        model=last?.model_task_id?last:null;await loadEvaluation();}
      catch(e){model=null;}}
  }
  async function renderPage(context,projectId){trendContext++;void closeTrendNative().catch(()=>{});if(partitionPoll)clearTimeout(partitionPoll);partitionPoll=null;partitionEpoch++;partitionAction=false;partitionRequest++;forecastRequestSequence++;workspaceArea='build';modelUseSlots=[];ctx=context;pid=projectId;partitionJobs=null;partitionTraining=null;partitionResult=null;partitionResultRequest++;partitionHistory=null;partitionCatalog=null;partitionDetail=null;partitionOffset=0;available=[];pending=null;reviewed=[];relations=[];relationAudit=null;bundle=null;view=null;model=null;evaluation=null;selectedLineage=null;evidenceError=null;preview=null;modelOptions=null;anchorAlias=null;taskDraft=null;modelDraft=null;activeStep=1;targetColumn=null;draftRevision=0;saveQueue=Promise.resolve();selectedAssetKey='';entryHint=null;enterprisePreview=null;enterpriseContractText='';enterpriseCatalog=[];enterpriseRecommend=null;enterpriseTemplateId='';enterpriseMapped={};enterpriseProfile=null;mappingSets=[];
    const locationParams=typeof location!=='undefined'&&typeof URLSearchParams!=='undefined'?new URLSearchParams(location.search):null,resultJob=locationParams?.get('partition_job_id');
    if(resultJob){
      ctx.root.innerHTML=`<div class="page-heading"><div><h1>大规模模型评价</h1><p>冻结模型、分区预测及来源证据</p></div><div class="tp-df-line"><a class="button" href="/projects/${u(pid)}/models">返回模型与实验</a><a class="button" href="/projects/${u(pid)}/data-foundation">返回创建预测任务</a></div></div><p id="tp-df-message" role="status"></p><div id="tp-df-partition-result"></div>`;
      const entryEpoch=partitionEpoch;try{if(!/^[a-f0-9]{64}$/.test(resultJob))throw Error('无效的结果任务 ID');const m=await api('/partition-training/'+u(resultJob)+'/prediction-asset');if(entryEpoch!==partitionEpoch)return;if(locationParams.has('partition_result_sha')&&m.manifest_sha256!==locationParams.get('partition_result_sha'))throw Error('目录证据已变化');await loadPartitionResult(resultJob,{entity:'',start:'',end:'',group:'entity'},0,0,m);}catch(e){if(entryEpoch===partitionEpoch)alert(e.message,true);}return;
    }
    ctx.root.innerHTML='<p class="muted">正在读取已发布的数据资产…</p>';
    try{const response=await ctx.req('/projects/'+u(pid)+'/data-catalog');
      available=(response.assets||[]).filter(x=>x.asset_id&&x.version_id&&!x.missing&&
        ['generic_table','forecast_series'].includes(x.kind)).map(x=>x.kind==='forecast_series'
          ?{...x,legacy_asset_id:x.asset_id,asset_id:'series:'+x.asset_id}:x);
      try{mappingSets=(await api('/entity-mappings')).items||[];}catch(e){mappingSets=[];}
      try{await restoreDraft();}catch(e){render();alert('已有草稿来源失效，请重新审核数据：'+e.message,true);return;}
      entryHint=resolveEntryHint();
      if(entryHint?.matched.length===1&&(!reviewed.length||!bundle)){
        const item=entryHint.matched[0];selectedAssetKey=item.asset_id+'|'+item.version_id;
      }else if(!entryHint&&available.length===1&&reviewed.length===0){
        selectedAssetKey=available[0].asset_id+'|'+available[0].version_id;
      }
      try{const catalog=await api('/enterprise-contracts/templates');enterpriseCatalog=catalog.items||[];}
      catch(e){enterpriseCatalog=[];}
      render();if(locationParams?.get('area')==='forecast'){showArea('forecast');const host=ctx.root.querySelector('#tp-df-forecast-workspace');await loadForecastWorkspace(host);if(locationParams.has('forecast_model_job'))await chooseForecastVersion(host,locationParams.get('forecast_model_job'),locationParams.get('forecast_model_sha')||'');if(locationParams.has('forecast_job_id'))await loadForecastResult(host,locationParams.get('forecast_job_id'),0,locationParams.get('forecast_manifest_sha'));}else if(locationParams?.get('area')==='large'){showArea('large');}else if(locationParams?.get('area')==='overview'){showArea('overview');await loadTaskOverview();}refreshPartitionJobs().catch(()=>{});if(!available.length)alert('当前项目没有已发布的数据资产，请先上传并发布。');}
    catch(e){ctx.root.innerHTML=head()+`<p class="helper danger">${h(e.message)}</p>`;}
  }
  async function loadTaskOverview(offset=0){
    const host=ctx.root.querySelector('#tp-df-task-index'),project=pid;if(!host)return;
    const data=await api('/task-index?limit=50&offset='+offset);if(!host.isConnected||pid!==project)return;
    const types={standardization:'数据标准化',partition_compile:'分区特征计算',feature_study:'特征实验',sequence:'序列预测',tabular:'表格训练',partition_training:'大规模回归',partition_forecast:'冻结模型预测'};
    const route=r=>r.kind==='partition_training'&&r.normalized_state==='succeeded'&&r.final_ref?`<a href="/projects/${u(pid)}/data-foundation?partition_job_id=${u(r.task_id)}">打开评价</a>`:r.kind==='partition_forecast'?`<button type="button" class="button" data-df="task-open" data-kind="partition_forecast" data-job="${h(r.task_id)}" data-ready="${r.normalized_state==='succeeded'}">查看预测任务</button>`:['partition_training','partition_compile'].includes(r.kind)?`<button type="button" class="button" data-df="task-open" data-kind="${h(r.kind)}" data-job="${h(r.task_id)}">查看计算/训练</button>`:r.kind==='standardization'?`<a href="/projects/${u(pid)}/data">数据管理</a>`:`<a href="/projects/${u(pid)}/models">模型与实验</a>`;
    host.innerHTML=`<p>共 ${h(data.total)} 条任务；当前 ${h(data.items.length)} 条。</p><div class="tp-df-table"><table class="data-table"><thead><tr><th>类型</th><th>任务ID</th><th>状态</th><th>阶段进度</th><th>更新</th><th>操作</th></tr></thead><tbody>${data.items.map(r=>`<tr><td>${h(types[r.kind]||r.kind)}</td><td><code title="${h(r.task_id)}">${h(r.task_id.slice(0,12))}</code></td><td>${h(({queued:'排队',running:'运行中',awaiting_final:'等待最终确认',succeeded:'完成',failed:'失败',cancelled:'已取消',cancelling:'正在取消'})[r.normalized_state]||r.state)}</td><td>${r.progress_total?h(r.progress_done)+' / '+h(r.progress_total):'—'}</td><td>${h(r.updated_at)}</td><td>${route(r)}</td></tr>`).join('')||'<tr><td colspan="6">暂无任务</td></tr>'}</tbody></table></div><button type="button" class="button" data-df="task-index-refresh" data-offset="${Math.max(0,offset-50)}" ${offset===0?'disabled':''}>上一页</button> <button type="button" class="button" data-df="task-index-refresh" data-offset="${offset+50}" ${offset+50>=data.total||offset+50>5000?'disabled':''}>下一页</button>`;
  }
  async function click(event){const btn=event.target.closest('[data-df]');if(!btn||!ctx)return false;event.preventDefault();
    try{btn.disabled=true;const action=btn.dataset.df;
      if(action==='task-business-template'){
        const form=btn.closest('form'),anchor=reviewed.find(x=>x.binding.alias===val(form,'anchor_alias'))||reviewed[0],template_id=form.querySelector('[data-task-business-template]').value,project=pid;
        const b=anchor.binding,t=await api('/assets/'+u(b.asset_id)+'/versions/'+u(b.version_id)+'/business-template',{template_id,semantic_sha256:b.semantic_sha256});if(project!==pid||!form.isConnected)return true;
        const note=form.querySelector('[data-task-business-note]');note.textContent=(t.mapping.target?'建议目标 '+t.mapping.target+'；':'目标未唯一识别，请手动选择；')+'候选测量字段：'+(t.suggested_features.join('、')||'请手动选择')+'。'+t.review_checklist.join('；')+'。仍需核对决策时间、训练截止和特征。';
        if(t.mapping.target&&[...form.querySelector('[name="target_column"]').options].some(o=>o.value===t.mapping.target))form.querySelector('[name="target_column"]').value=t.mapping.target;
        for(const el of form.querySelectorAll('[data-df-x]')){const f=candidates[Number(el.dataset.dfX)];if(f?.operation==='direct'&&f.source_alias===b.alias){if(f.column===t.mapping.target)el.checked=false;else if(t.suggested_features.length)el.checked=t.suggested_features.includes(f.column);}}
        const confirmation=form.querySelector('[name="confirm"]');if(confirmation)confirmation.checked=false;
      }else if(action==='trend-native'){await openTrendNative(btn);}
      else if(action==='trend-native-close'){await closeTrendNative();}
      else if(action==='workspace-area'){
        showArea(btn.dataset.area);
        if(workspaceArea==='overview')await loadTaskOverview();
        if(workspaceArea==='large')await refreshPartitionJobs();
        if(workspaceArea==='forecast'){const slot=ctx.root.querySelector('#tp-df-forecast-workspace');if(!slot?.innerHTML)await loadForecastWorkspace(slot);}
      }else if(action==='task-open'){
        if(btn.dataset.kind==='partition_forecast'){showArea('forecast');const slot=ctx.root.querySelector('#tp-df-forecast-workspace');await loadForecastWorkspace(slot);if(btn.dataset.ready==='true')await loadForecastResult(slot,btn.dataset.job);}
        else {showArea('large');await refreshPartitionJobs();}
      }else if(action.startsWith('forecast-')){
        const host=ctx.root.querySelector('#tp-df-forecast-workspace');if(!host)throw Error('预测工作台未打开');
        const get=name=>host.querySelector('[name="forecast-'+name+'"]'),value=name=>get(name)?.value.trim()||'',model=()=>get('model')?.selectedOptions[0];
        if(action==='forecast-load'){await loadForecastWorkspace(host);}
        else if(action==='forecast-config-download'){
          const input=Object.fromEntries(['kind','mapping','keys','path','pattern','cursor','initial','table','url','token'].map(k=>[k,value('capture-'+k)]));const cfg=sourceConfig(input);downloadSourceConfig(cfg);host.querySelector('[data-forecast-config-status]').textContent='配置已生成：'+cfg.kind+'，'+Object.keys(cfg.columns).length+'个字段。尚未执行采集。';
        }else if(action==='forecast-capture-import'){
          const file=get('capture-file')?.files?.[0],alias=value('capture-alias');if(!/^[A-Za-z_][A-Za-z0-9_]{0,63}$/.test(alias)||['__proto__','constructor','prototype'].includes(alias))throw Error('填写已审核数据源别名');const project=pid,claim=await capturedReceipt(file);if(project!==pid||!host.isConnected||file!==get('capture-file')?.files?.[0]||alias!==value('capture-alias'))return true;const old=JSON.parse(value('capture-receipts')||'{}');if(!old||typeof old!=='object'||Array.isArray(old))throw Error('现有凭证必须为别名对象');get('capture-receipts').value=JSON.stringify({...old,[alias]:claim},null,2);host.querySelector('[data-forecast-capture-status]').textContent=claim.receipt.kind+' · '+claim.receipt.output_rows+'行 · '+claim.connector_receipt_sha256.slice(0,16)+'…；等待后端绑定已审核数据版本。';
        }else if(action==='forecast-compare'){
          const a=get('compare-reference')?.selectedOptions[0],b=get('compare-candidate')?.selectedOptions[0];
          if(!a?.value||!b?.value||a.value===b.value)throw Error('请选择两个不同的已完成预测任务');
          const panel=host.querySelector('[data-forecast-comparison]');comparisonPreviews.delete(host);const r=await api('/forecast-comparison',{reference_job_id:a.value,reference_manifest_sha256:a.dataset.sha,candidate_job_id:b.value,candidate_manifest_sha256:b.dataset.sha,evaluation_as_of:value('compare-asof')});
          if(panel?.isConnected&&get('compare-reference')?.value===a.value&&get('compare-candidate')?.value===b.value&&value('compare-asof')===r.request.evaluation_as_of){comparisonPreviews.set(host,r);panel.innerHTML=comparisonResult(r)+maintenancePanel(r);}
        }
        else if(action==='forecast-maintenance-retain'||action==='forecast-maintenance-switch'||action==='forecast-maintenance-history'){
          const slot=get('maintenance-slot')?.selectedOptions[0];if(!slot?.value)throw Error('请选择命名使用版本');const status=host.querySelector('[data-forecast-maintenance-status]'),project=pid;
          if(action==='forecast-maintenance-history'){const r=await api('/forecast-maintenance/'+u(slot.value)+'/history');if(status?.isConnected&&project===pid)status.innerHTML=`<p>共 ${h(r.total)} 次审阅</p><ul>${r.items.map(x=>`<li>${h(x.created_at)} · ${h(x.request.decision==='switch'?'切换':'保留')} · r${h(x.previous_revision)}→r${h(x.resulting_revision)} · ${h(x.request.note)} · ${h(x.comparison.comparison_sha256.slice(0,12))}</li>`).join('')}</ul>`;}
          else{const rep=comparisonPreviews.get(host);if(!rep||rep.request.reference_job_id!==value('compare-reference')||rep.request.candidate_job_id!==value('compare-candidate')||rep.request.evaluation_as_of!==value('compare-asof'))throw Error('对照选择已改变，请重新计算证据');if(!window.confirm('确认记录维护决策？已有周期及任务保持固定版本。'))return true;const r=await api('/forecast-maintenance/reviews',{name:slot.value,expected_revision:Number(slot.dataset.revision),comparison:rep.request,comparison_sha256:rep.comparison_sha256,decision:action==='forecast-maintenance-switch'?'switch':'retain',note:value('maintenance-note'),confirm:true});if(project===pid&&status?.isConnected){status.textContent='已保存审阅 '+r.review_id.slice(0,12)+'，使用版本 r'+r.resulting_revision+'。请刷新工作台查看当前版本。';comparisonPreviews.delete(host);}}
        }else if(action==='forecast-cycle-create'){
          if(!model()?.value)throw Error('请选择冻结模型');if(!window.confirm('确认创建固定周期及模型版本？'))return true;
          const r=await api('/forecast-cycles',{name:value('cycle-name'),model_job_id:model().value,model_sha256:model().dataset.sha,first_run_at:value('cycle-first'),interval_seconds:Number(value('cycle-minutes'))*60,data_lag_seconds:Number(value('cycle-lag'))*60,min_rows_per_slot:Number(value('cycle-min-rows')),confirm:true});await refreshCycles(host,r.cycle_id);
        }else if(action==='forecast-cycle-register'){
          const id=value('cycle-id');if(!id||!value('bundle'))throw Error('请选择周期计划和已审核数据集合');if(!window.confirm('确认登记当前已审核数据版本？'))return true;
          const r=await api('/forecast-cycles/'+u(id)+'/bundles',{bundle_id:value('bundle'),replacement_reviews:JSON.parse(value('replacements')||'{}'),capture_receipts:JSON.parse(value('capture-receipts')||'{}'),confirm:true});const status=host.querySelector('[data-cycle-history]');if(status?.isConnected)status.textContent='已登记 '+r.bundle_id+'，登记时间 '+r.registered_at;
        }else if(action==='forecast-cycle-state'){
          if(!window.confirm('确认改变周期计划状态？已绑定任务不受影响。'))return true;await api('/forecast-cycles/'+u(btn.dataset.cycle)+'/state',{paused:btn.dataset.paused==='true',expected_revision:Number(btn.dataset.revision),confirm:true});await refreshCycles(host,btn.dataset.cycle);
        }else if(action==='forecast-runtime-status'){
          const panel=host.querySelector('[data-runtime-status]'),project=pid;const r=await api('/forecast-runtime-status');
          if(panel?.isConnected&&project===pid)panel.innerHTML=`<p>截至 ${h(r.as_of)} · 未暂停计划到期 ${h(r.active_due_slots)} 期 · 预测任务 ${h(Object.entries(r.forecast_jobs).map(([k,v])=>k+': '+v).join(' / ')||'无')}</p><ul>${r.cycles.map(x=>`<li>${h(x.name)} · ${x.paused?'已暂停':'运行中'} · 到期 ${h(x.due_slots)} 期${x.waiting_for_capacity?' · 等待队列容量':''} · ${h(x.next_run_at)}</li>`).join('')}</ul>`;
        }else if(action==='forecast-cycle-history'){
          const id=value('cycle-id');if(!id)throw Error('请选择周期计划');const panel=host.querySelector('[data-cycle-history]');const r=await api('/forecast-cycles/'+u(id)+'/history');if(panel?.isConnected&&value('cycle-id')===id)panel.innerHTML=`<h5>数据版本（最近100条）</h5><ul>${r.versions.map(x=>`<li>${h(x.bundle_id)} · ${h(x.registered_at)} · ${h(Object.entries(x.sources).map(([k,v])=>k+':'+v.rows+'行').join(' / '))}${x.capture_evidence?` · 接入凭证 ${h(Object.values(x.capture_evidence).map(e=>e.connector_receipt_sha256.slice(0,12)).join('、'))}`:''}</li>`).join('')}</ul><h5>周期执行（最近100条）</h5><ul>${r.slots.map(x=>`<li>${h(x.due_at)} · ${h(x.status)} · ${h(x.forecast_status||x.error||'')} ${x.forecast_status==='succeeded'?`<button class="button" data-df="forecast-open" data-job="${h(x.job_id)}">查看预测</button>`:''}</li>`).join('')}</ul>`;
        }else if(action==='forecast-cycle-monitor'){
          const id=value('cycle-id');if(!id)throw Error('请选择周期计划');const panel=host.querySelector('[data-cycle-monitor-result]');const r=await api('/forecast-cycles/'+u(id)+'/monitor',{slot_from:value('cycle-mon-first'),slot_through:value('cycle-mon-last'),evaluation_as_of:value('cycle-mon-asof'),target_before:value('cycle-mon-end'),window_seconds:Number(value('cycle-mon-minutes'))*60});if(panel?.isConnected&&value('cycle-id')===id)panel.innerHTML=monitorResult(r);
        }else if(action==='forecast-monitor'){
          const panel=host.querySelector('[data-forecast-monitor-result]');const r=await api('/partition-forecasts/'+u(btn.dataset.job)+'/monitor',{manifest_sha256:btn.dataset.sha,evaluation_as_of:value('monitor-asof'),target_before:value('monitor-end'),window_seconds:Number(value('monitor-minutes'))*60,min_matched:Number(value('monitor-min')),min_coverage:Number(value('monitor-coverage')),mae_ratio:Number(value('monitor-ratio'))});if(panel?.isConnected)panel.innerHTML=monitorResult(r);
        }else if(action==='forecast-use-slot'||action==='forecast-history-select'){
          const slot=action==='forecast-use-slot'?modelUseSlots.find(x=>x.name===value('slot')):{model_job_id:btn.dataset.job,model_sha256:btn.dataset.sha,name:btn.dataset.name};
          if(!slot)throw Error('请选择已登记版本');await chooseForecastVersion(host,slot.model_job_id,slot.model_sha256);get('use-name').value=slot.name;
        }else if(action==='forecast-save-slot'){
          if(!model()?.value||!value('use-name')||!window.confirm('确认登记或切换所选冻结模型？原预测任务仍保持固定模型。'))return true;
          const previous=modelUseSlots.find(x=>x.name===value('use-name'));const r=await api('/forecast-model-use',{name:value('use-name'),expected_revision:previous?.revision||0,model_job_id:model().value,model_sha256:model().dataset.sha,note:value('use-note'),confirm:true});if(host.isConnected){await loadForecastWorkspace(host);get('slot').value=r.name;get('model').value=r.model_job_id;get('use-name').value=r.name;}
        }else if(action==='forecast-review-history'){
          const name=value('slot');if(!name)throw Error('请选择使用名称');const panel=host.querySelector('[data-forecast-slot-history]'),project=pid;const r=await api('/forecast-maintenance/'+u(name)+'/history');if(project===pid&&panel?.isConnected&&value('slot')===name)panel.innerHTML=`<p>最近 ${h(r.items.length)} / ${h(r.total)} 次维护审阅</p><ul>${r.items.map(x=>`<li>${h(x.created_at)} · ${h(x.request.decision==='switch'?'切换':'保留')} · r${h(x.previous_revision)}→r${h(x.resulting_revision)} · ${h(x.request.note)} · ${h(x.comparison.comparison_sha256.slice(0,12))}</li>`).join('')}</ul>`;
        }else if(action==='forecast-slot-history'){
          if(!value('slot'))throw Error('请选择使用名称');const r=await api('/forecast-model-use/'+u(value('slot'))+'/history');if(host.isConnected)host.querySelector('[data-forecast-slot-history]').innerHTML=`<p>最近 ${h(r.items.length)} / ${h(r.total)} 次版本记录。回退须先选历史模型，再登记新的修订。</p><ul>${r.items.map(x=>`<li>r${h(x.revision)} · ${h(x.model_job_id.slice(0,12))} · ${h(x.updated_at)} · ${h(x.note)} <button type="button" class="button" data-df="forecast-history-select" data-name="${h(x.name)}" data-job="${h(x.model_job_id)}" data-sha="${h(x.model_sha256)}">选择此版本</button></li>`).join('')}</ul>`;
        }else if(action==='forecast-trend'){await loadTrend(btn,'/partition-forecasts/'+u(btn.dataset.job));}
        else if(action==='forecast-business-import'){const file=get('business-file')?.files?.[0];if(!file||file.size>8*1024*1024)throw Error('请选择8 MiB以内的UTF-8 CSV');const data=parseBusinessActualCsv(new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer()));if(!host.isConnected)return true;get('business-items').value=JSON.stringify(data,null,2);businessPreviews.delete(host);host.querySelector('[data-forecast-business-status]').textContent='已读取 '+data.length+' 条，请预检。';}
        else if(action==='forecast-business-preview'||action==='forecast-business-submit'){
          const q={manifest_sha256:btn.dataset.sha,evaluation_as_of:value('business-asof'),source_reference:value('business-source'),items:JSON.parse(value('business-items')),confirm:false};const url='/partition-forecasts/'+u(btn.dataset.job)+'/business-actuals';
          const signature=JSON.stringify(q);if(action==='forecast-business-preview'){businessPreviews.delete(host);const r=await api(url+'/preflight',q);if(host.isConnected){const status=host.querySelector('[data-forecast-business-status]');status.innerHTML=`<p>已匹配 ${h(r.matched_rows)}/${h(r.input_rows)}；${h(r.ready?'可确认回填，尚未写入。':r.blockers.join('；'))}</p><details><summary>前 ${h(r.preview_rows.length)} 条匹配明细</summary><div class="tp-df-table"><table class="data-table"><thead><tr><th>行号</th><th>实体</th><th>目标时点</th><th>状态</th><th>样本ID</th></tr></thead><tbody>${r.preview_rows.map(x=>`<tr><td>${h(x.row)}</td><td>${h(x.entity_id)}</td><td>${h(x.target_at)}</td><td>${h(x.status)}</td><td>${h(x.sample_id||'—')}</td></tr>`).join('')}</tbody></table></div></details>`;if(r.ready)businessPreviews.set(host,{url,signature});}}
          else{const checked=businessPreviews.get(host);if(checked?.url!==url||checked?.signature!==signature)throw Error('先对当前完整批次执行匹配预检');if(!window.confirm('确认写入已精确匹配的实际值？'))return true;await api(url,{...q,confirm:true});businessPreviews.delete(host);if(host.isConnected)await loadForecastResult(host,btn.dataset.job);}
        }else if(action==='forecast-review'){
          if(!model()?.value||!value('asset')||!window.confirm('确认使用原模型语义审核新数据版本？'))return true;
          const pickedModel=model().value,pickedSha=model().dataset.sha,pickedAsset=value('asset'),pickedVersion=get('asset').selectedOptions[0].dataset.version;
          const result=await api('/partition-forecast-models/'+u(pickedModel)+'/review-source',{asset_id:pickedAsset,version_id:pickedVersion,review_note:value('review'),confirm:true});
          if(host.isConnected&&model()?.value===pickedModel&&model()?.dataset.sha===pickedSha&&value('asset')===pickedAsset&&get('asset').selectedOptions[0]?.dataset.version===pickedVersion){get('bundle').value=result.bundle_id;get('replacements').value=JSON.stringify(result.replacement_reviews);host.querySelector('[data-forecast-status]').textContent='数据版本审核完成。';}
        }else if(action==='forecast-preflight'||action==='forecast-submit'){
          if(!model()?.value)throw Error('请选择冻结模型版本');const request={model_job_id:model().value,model_sha256:model().dataset.sha,bundle_id:value('bundle'),decision_from:value('start'),decision_before:value('end'),as_of:value('asof'),run_at:value('run-at')||null,replacement_reviews:JSON.parse(value('replacements')||'{}'),confirm:false};
          if(action==='forecast-preflight'){const r=await api('/partition-forecasts/preflight',request);if(host.isConnected)host.querySelector('[data-forecast-status]').textContent='预检通过：'+r.selected_rows+'行；原训练范围截止 '+r.original_boundary+'。'+(r.has_target_clock?'可在实际值成熟后回填。':'无明确目标时点，不能回填。');}
          else{if(!window.confirm('确认固定模型及数据版本，提交后台预测？'))return true;await api('/partition-forecasts',{...request,confirm:true});if(host.isConnected)await loadForecastWorkspace(host);}
        }else if(action==='forecast-open'||action==='forecast-page'){await loadForecastResult(host,btn.dataset.job,Number(btn.dataset.offset||0));}
        else if(action==='forecast-cancel'||action==='forecast-retry'){await api('/partition-forecasts/'+u(btn.dataset.job)+'/'+(action==='forecast-cancel'?'cancel':'retry'),{});if(host.isConnected)await loadForecastWorkspace(host);}
        else if(action==='forecast-revision-load'){
          const panel=host.querySelector('[data-actual-revision-history]'),submit=host.querySelector('[data-df="forecast-revision-submit"]'),sid=value('revision-sample'),job=btn.dataset.job,sha=btn.dataset.sha,project=pid;
          if(!/^[a-f0-9]{32}$/.test(sid))throw Error('请输入有效样本ID');actualRevisionPreviews.delete(host);submit.disabled=true;
          const r=await api('/partition-forecasts/'+u(job)+'/actuals/'+u(sid)+'/history');
          if(panel?.isConnected&&project===pid&&value('revision-sample')===sid){actualRevisionPreviews.set(host,{job,sha,sid,record:r.current_sha256,panel});get('revision-value').value=String(r.current.actual);panel.innerHTML=`<p>当前实际值 ${num(r.current.actual)} · 获知 ${h(r.current.available_at)} · r${h(r.revision)}</p><ul>${r.history.map(x=>`<li>r${h(x.revision)} · ${num(x.before.actual)} → ${num(x.after.actual)} · ${h(x.recorded_at)} · ${h(x.reason)}</li>`).join('')}</ul>`;submit.disabled=false;}
        }else if(action==='forecast-revision-submit'){
          const snap=actualRevisionPreviews.get(host),sid=value('revision-sample'),job=btn.dataset.job,sha=btn.dataset.sha;
          if(!snap?.panel?.isConnected||snap.job!==job||snap.sha!==sha||snap.sid!==sid)throw Error('样本已变化，请重新读取当前证据');
          if(!value('revision-value')||!Number.isFinite(Number(value('revision-value'))))throw Error('修订值须为有效数值');
          if(!window.confirm('确认追加历史修订并更新当前监测？原预测及过去时点评价保持不变。'))return true;
          const r=await api('/partition-forecasts/'+u(job)+'/actual-revisions',{manifest_sha256:sha,sample_id:sid,expected_record_sha256:snap.record,actual:Number(value('revision-value')),available_at:value('revision-known'),evaluation_as_of:value('revision-asof'),source_reference:value('revision-source'),reason:value('revision-reason'),confirm:true});
          actualRevisionPreviews.delete(host);if(snap.panel.isConnected){btn.disabled=true;host.querySelector('[data-actual-revision-status]').textContent='已保存修订 r'+r.revision+'，请重新读取或刷新预测结果。';}
        }
        else if(action==='forecast-actual'){if(!window.confirm('确认追加实际值监测证据？已登记的实际值不可覆盖。'))return true;await api('/partition-forecasts/'+u(btn.dataset.job)+'/actuals',{manifest_sha256:btn.dataset.sha,evaluation_as_of:value('actual-asof'),source_reference:value('actual-source'),items:JSON.parse(value('actual-items')),confirm:true});if(host.isConnected)await loadForecastResult(host,btn.dataset.job);}
      }else if(action==='partition-result-open'){
        await loadPartitionResult(btn.dataset.job,{entity:'',start:'',end:'',group:'entity'});
      }else if(action==='partition-result-trend'){await loadTrend(btn,'/partition-training/'+u(btn.dataset.job)+'/prediction-asset');
      }else if(action==='partition-result-lineage'){
        const r=partitionResult,epoch=partitionEpoch,request=partitionResultRequest;if(!r)throw Error('请先打开评价资产');
        const d=await api('/partition-training/'+u(r.job)+'/prediction-asset/lineage/'+u(btn.dataset.sample));
        if(epoch===partitionEpoch&&request===partitionResultRequest&&r===partitionResult&&d.prediction_manifest_sha256===r.manifest.manifest_sha256){const slot=ctx.root.querySelector('#tp-df-partition-lineage');if(slot)slot.textContent=JSON.stringify(d,null,2);}
      }else if(action==='partition-result-close'){
        await closeTrendNative();partitionResult=null;partitionResultRequest++;ctx.root.querySelector('#tp-df-partition-result').innerHTML='';
      }else if(['partition-result-filter','partition-result-page','partition-result-group'].includes(action)){
        if(!partitionResult)throw Error('请先打开评价资产');
        const r=partitionResult,form=ctx.root.querySelector('#tp-df-result-filter');
        const filters=action==='partition-result-filter'?Object.fromEntries(['entity','start','end','group'].map(k=>[k,form.querySelector('[name="'+k+'"]').value.trim()])):r.filters;
        await loadPartitionResult(r.job,filters,action==='partition-result-page'?Number(btn.dataset.offset):action==='partition-result-group'?r.q.offset:0,action==='partition-result-group'?Number(btn.dataset.offset):action==='partition-result-page'?r.q.group_offset:0,r.manifest);
      }else if(['partition-train-submit','partition-train-plan','partition-train-agent','partition-train-final','partition-train-retry','partition-train-refresh'].includes(action)){
        const epoch=partitionEpoch,project=pid;
        if(['partition-train-submit','partition-train-plan','partition-train-agent'].includes(action)){
          const detail=partitionDetail,form=ctx.root.querySelector('#tp-df-large-train-form');
          if(!detail||detail.partitioned_view_id!==btn.dataset.asset||!form)throw Error('请先核验资产');
          const features=Array.from(form.querySelectorAll('input[name="large-x"]:checked')).map(x=>x.value);
          const train_before=form.querySelector('[name="large-train-before"]').value.trim(),final_from=form.querySelector('[name="large-final-from"]').value.trim();
          if(!features.length||!train_before||!final_from)throw Error('请选择数值特征并填写两个带时区的时间边界');
          const mode=form.querySelector('[name="large-mode"]').value;
          const feature_strategy=mode==='auto'?(form.querySelector('[name="large-strategy"]')?.value||'pearson'):'pearson';
          const lines=name=>(form.querySelector('[name="'+name+'"]')?.value||'').split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
          const rolling_starts=lines('large-rolling'),holdout_entities=lines('large-holdout-entities');
          if(mode!=='auto'&&(rolling_starts.length||holdout_entities.length))throw Error('滚动与跨实体评价需要自动模式');
          const request={manifest_sha256:detail.manifest_sha256,features,train_before,final_from,mode,feature_strategy,rolling_starts,holdout_entities,confirm:false};
          const rawBudget=form.querySelector('[name="large-budget"]')?.value.trim();
          if(rawBudget){const n=Number(rawBudget);if(!Number.isInteger(n)||n<1||n>110)throw Error('开发评价预算须为1–110');if(action!=='partition-train-agent')request.max_candidate_evaluations=n;}
          if(action==='partition-train-agent'){
            const use_llm=window.confirm('允许已配置的大模型最多3次读取行数、特征数量、分折成员统计和策略编号？不发送数据值、字段名、实体或时间边界。取消将使用本地规划。');
            const result=await api('/partitioned-task-views/'+u(detail.partitioned_view_id)+'/training-agent-plan',{request,max_candidate_evaluations:Number(rawBudget||44),use_llm});
            if(epoch===partitionEpoch&&project===pid&&form.isConnected){const plan=result.plan;form.querySelector('[name="large-mode"]').value=plan.request.mode;form.querySelector('[name="large-strategy"]').value=plan.request.feature_strategy;form.querySelector('[name="large-budget"]').value=String(plan.budget);form.querySelector('#tp-df-large-plan').textContent=(plan.source==='llm'?'大模型规划':'本地规划')+'：'+plan.policy+'；候选-折上限 '+plan.candidate_evaluation_upper_bound+'/'+plan.budget+'；只读工具 '+plan.trace.map(x=>x.tool).join('、')+'；模型调用 '+plan.llm_calls+' 次。请核对后自行确认提交。';}
            return true;
          }
          if(action==='partition-train-plan'){
            const advanced=feature_strategy==='multi_strategy'||rolling_starts.length||holdout_entities.length;
            if(!advanced&&!window.confirm('允许向已配置的大模型服务发送行数、特征数量和当前模式？不会发送数据值、字段名或时间边界。'))return true;
            const result=await api('/partitioned-task-views/'+u(detail.partitioned_view_id)+'/training-plan',{request,...(advanced?{use_llm:false}:{use_llm:true})});
            if(epoch===partitionEpoch&&project===pid&&form.isConnected){const plan=result.plan;form.querySelector('[name="large-mode"]').value=plan.request.mode;form.querySelector('#tp-df-large-plan').textContent=(plan.source==='llm'?'大模型建议：':plan.source==='deterministic'||plan.fallback_reason==='advanced_options_require_auto'?'本地建模计划：':'模型服务不可用，采用本地计划：')+(plan.request.mode==='auto'?'自动诊断与模型比较':'Ridge 完整数值回归')+'。请核对后自行确认提交。'+(plan.membership_preview?' 各折训练/验证行数：'+plan.membership_preview.folds.map(f=>f.train+'/'+f.validation).join('；')+'。最多'+plan.max_candidate_evaluations+'个候选-折评价。':'');}
            return true;
          }
          if(!window.confirm('确认训练配置和最终留出边界？提交后该特征配方的配置将冻结。'))return true;
          await api('/partitioned-task-views/'+u(detail.partitioned_view_id)+'/training',{...request,confirm:true});
        }else if(action==='partition-train-final'){
          if(!window.confirm('确认使用已冻结方案进行最终评价？不会再选择参数。'))return true;
          await api('/partition-training/'+u(btn.dataset.job)+'/final',{development_sha256:btn.dataset.sha,confirm:true});
        }else if(action==='partition-train-retry')await api('/partition-training/'+u(btn.dataset.job)+'/retry',{});
        if(epoch===partitionEpoch&&project===pid)await refreshPartitionJobs();
      }else if(action==='partition-model-view'){
        const epoch=partitionEpoch,project=pid,detail=partitionDetail;
        if(!detail||detail.partitioned_view_id!==btn.dataset.asset)throw Error('请先核验分区资产');
        if(!window.confirm('确认以全部分区输出作为训练输入？本操作将打开该资产对应的建模工作台。'))return true;
        const published=await api('/partitioned-task-views/'+u(detail.partitioned_view_id)+'/model-view',{manifest_sha256:detail.manifest_sha256,confirm:true});
        if(epoch!==partitionEpoch||project!==pid)return true;
        const nextBundle=await api('/bundles/'+u(published.bundle_id));
        if(epoch!==partitionEpoch||project!==pid)return true;
        const nextReviewed=[];
        for(const binding of nextBundle.assets){
          const info=await api('/assets/'+u(binding.asset_id)+'/versions/'+u(binding.version_id)+'/semantics/'+u(binding.semantic_sha256));
          if(epoch!==partitionEpoch||project!==pid)return true;
          nextReviewed.push({binding,label:available.find(a=>a.asset_id===binding.asset_id&&a.version_id===binding.version_id)?.name||binding.asset_id,semantic:info.semantic});
        }
        const verified=await api('/task-views/'+u(published.view_id)+'/model-task/preview');
        if(epoch!==partitionEpoch||project!==pid)return true;
        bundle=nextBundle;reviewed=nextReviewed;relations=nextBundle.relations.map(r=>({...r,selected:true}));
        anchorAlias=detail.identity.request.specification.anchor_alias;targetColumn=detail.identity.request.specification.target_column;
        taskDraft=null;view=published;modelOptions=verified;model=null;modelDraft=null;evaluation=null;selectedLineage=null;preview=null;evidenceError=null;activeStep=3;workspaceArea='build';
        render();await persistDraft();alert('已复用完整分区特征及血缘，进入现有建模工作台。');
      }else if(['partition-jobs-refresh','partition-job-cancel','partition-job-retry'].includes(action)){
        partitionAction=true;try{if(action!=='partition-jobs-refresh')await api('/partition-jobs/'+u(btn.dataset.job)+'/'+(action==='partition-job-cancel'?'cancel':'retry'),{});}finally{partitionAction=false;}
        await refreshPartitionJobs();
      }else if(action==='partition-history'){
        const project=pid;const result=await api('/partitioned-task-views/'+u(btn.dataset.asset)+'/history');
        if(pid!==project||!btn.isConnected)return true;partitionHistory=result;ctx.root.querySelector('#tp-df-partition-catalog').innerHTML=partitionPanel();
      }else if(action==='partition-page'){partitionOffset=Number(btn.dataset.offset);ctx.root.querySelector('#tp-df-partition-catalog').innerHTML=partitionPanel();}
      else if(['partition-refresh','partition-inspect','partition-lifecycle'].includes(action)){
        const project=pid,epoch=partitionEpoch;let result;
        if(action==='partition-inspect'){
          alert('正在全量核验分区文件及来源…');result=await api('/partitioned-task-views/'+u(btn.dataset.asset));
          if(pid!==project||epoch!==partitionEpoch)return true;partitionDetail=result;partitionOffset=0;
        }else if(action==='partition-lifecycle'){
          const verb=btn.dataset.action==='archive'?'归档':'恢复';
          if(!window.confirm('确认'+verb+'该分区资产？文件和血缘不会删除。')){btn.disabled=false;return true;}
          await api('/partitioned-task-views/'+u(btn.dataset.asset)+'/lifecycle',{action:btn.dataset.action,expected_revision:Number(btn.dataset.revision),confirm:true});
          if(pid!==project||!btn.isConnected)return true;partitionDetail=null;
        }else{partitionDetail=null;}
        result=await api('/partitioned-task-views?offset='+(action==='partition-refresh'?Number(btn.dataset.offset||0):partitionCatalog?.offset||0)+'&limit=50');
        if(pid!==project||epoch!==partitionEpoch)return true;partitionCatalog=result;ctx.root.querySelector('#tp-df-partition-catalog').innerHTML=partitionPanel();alert(action==='partition-inspect'?'全量校验通过。':'分区资产目录已更新。');
      }else if(action==='inspect'){
        const raw=ctx.root.querySelector('#tp-df-asset')?.value||'';const selected=available.find(x=>x.asset_id+'|'+x.version_id===raw);
        if(!selected)throw Error('请先选择数据表');
        const info=await api('/assets/'+u(selected.asset_id)+'/versions/'+u(selected.version_id)+'/inspect');
        selectedAssetKey=selected.asset_id+'|'+selected.version_id;
        pending={...info,label:selected.name||selected.asset_id};render();
      } else if(action==='recommend-features'){
        const form=ctx.root.querySelector('#tp-df-task');if(!form||!bundle)throw Error('请先冻结数据组合');
        const hours=Number(val(form,'history_hours')||24);if(!Number.isInteger(hours)||hours<1||hours>8760)throw Error('历史回看时间须为1—8760小时');
        const independent=val(form,'anchor_kind')==='row_independent';
        const request={bundle_id:bundle.bundle_id,anchor_alias:val(form,'anchor_alias'),anchor_kind:independent?'row_independent':'temporal',anchor_id:val(form,'anchor_id')||null,decision_at:independent?null:val(form,'decision_at'),target_at:independent?null:(val(form,'target_at')||null),target_column:val(form,'target_column'),forecast_horizon_seconds:independent||!val(form,'forecast_hours')?null:Number(val(form,'forecast_hours'))*3600,calendar_horizon:independent?null:readCalendar(form),include_transforms:!!form.querySelector?.('[name=include_transforms]')?.checked,include_statistical_windows:!!form.querySelector?.('[name=include_statistical_windows]')?.checked,lookback_seconds:hours*3600};
        const projectId=pid, frozenBundle=bundle.bundle_id;
        const priorSelection=taskDraft?.candidate_mode?[...form.querySelectorAll('[data-df-x]:checked')].map(x=>candidates[Number(x.dataset.dfX)]?.name):[];
        const recommendation=await api('/feature-candidates',request);
        if(pid!==projectId||bundle?.bundle_id!==frozenBundle||ctx.root.querySelector('#tp-df-task')!==form||val(form,'target_column')!==request.target_column||val(form,'anchor_alias')!==request.anchor_alias||(!independent&&(val(form,'decision_at')!==request.decision_at||(val(form,'target_at')||null)!==request.target_at))||Number(val(form,'history_hours')||24)!==hours||(val(form,'forecast_hours')?Number(val(form,'forecast_hours'))*3600:null)!==request.forecast_horizon_seconds||JSON.stringify(readCalendar(form))!==JSON.stringify(request.calendar_horizon)||!!form.querySelector?.('[name=include_transforms]')?.checked!==request.include_transforms||!!form.querySelector?.('[name=include_statistical_windows]')?.checked!==request.include_statistical_windows)return true;
        captureDraft();taskDraft.candidate_mode=true;taskDraft.candidate_rules=(recommendation.candidates||[]).map(x=>x.rule);
        taskDraft.selected_candidate_names=priorSelection.filter(name=>taskDraft.candidate_rules.some(r=>r.name===name));
        preview=null;view=null;model=null;modelDraft=null;render();await persistDraft();alert('已生成 '+taskDraft.candidate_rules.length+' 项合同候选，请勾选并执行全量预检。');
      } else if(action==='use-standardized'){
        if(!pending?.standardized)throw Error('缺少已签名标准资产');
        if(pending.standardized.scope==='inference_only')throw Error('专用推理资产不能用于监督训练工作流');
        const item=pending.standardized,semantic=item.semantic,alias='a'+(reviewed.length+1);
        reviewed.push({binding:{alias,asset_id:semantic.asset_id,version_id:semantic.version_id,semantic_sha256:item.semantic_sha256},semantic,label:pending.label});
        pending=null;bundle=null;relations=[];relationAudit=null;view=null;preview=null;model=null;taskDraft=null;anchorAlias=null;targetColumn=null;render();await persistDraft();alert('已采用标准资产的签名语义及质量记录。');
      } else if(action==='enterprise-recommend'){
        const key=ctx.root.querySelector('#tp-df-asset')?.value||'';
        const selected=available.find(x=>x.asset_id+'|'+x.version_id===key);
        if(!selected)throw Error('请先选择项目中的数据资产');
        enterpriseRecommend=await api('/enterprise-contracts/recommend',{
          asset_id:selected.asset_id,version_id:selected.version_id});
        enterpriseTemplateId=enterpriseRecommend.items?.[0]?.template_id||enterpriseTemplateId;
        render();alert(enterpriseRecommend.items?.length?'已提出候选标准，请确认业务含义并读取模板。':'未找到足够可靠的字段匹配，请手动选择模板。');
      } else if(action==='enterprise-load'){
        enterpriseTemplateId=ctx.root.querySelector('#tp-df-enterprise-template')?.value||enterpriseTemplateId;
        if(!enterpriseTemplateId)throw Error('请先选择企业数据标准模板');
        if(!enterpriseRecommend){
          const key=ctx.root.querySelector('#tp-df-asset')?.value||'';
          const selected=available.find(x=>x.asset_id+'|'+x.version_id===key);
          if(selected)enterpriseRecommend=await api('/enterprise-contracts/recommend',{
            asset_id:selected.asset_id,version_id:selected.version_id});
        }
        const draft=await api('/enterprise-contracts/templates/'+u(enterpriseTemplateId));
        enterpriseContractText=JSON.stringify(draft,null,2);
        enterpriseMapped={...(enterpriseRecommend?.items?.find(x=>x.template_id===enterpriseTemplateId)?.matched_fields||{})};
        enterprisePreview=null;enterpriseProfile=null;enterpriseAudit=null;enterpriseImpact=null;enterpriseCrosswalkAudit=null;enterpriseCandidateText='';enterpriseCrosswalkAudit=null;enterpriseDecisionColumn='';enterprisePickedFeatures=[];render();alert('已加载草案模板，请逐字段核对映射与业务时间，再运行只读预检。');
      } else if(action==='enterprise-profile'){
        const key=ctx.root.querySelector('#tp-df-asset')?.value||'';
        const selected=available.find(x=>x.asset_id+'|'+x.version_id===key);
        enterpriseTemplateId=ctx.root.querySelector('#tp-df-enterprise-template')?.value||enterpriseTemplateId;
        if(!selected||!enterpriseTemplateId)throw Error('请先选择已发布数据资产和标准草案模板');
        enterpriseMapped={};ctx.root.querySelectorAll('[data-df-map]').forEach(node=>{
          if(node.value)enterpriseMapped[node.dataset.dfMap]=node.value;
        });
        enterpriseAudit=null;enterpriseProfile=await api('/enterprise-contracts/data-profile',{
          asset_id:selected.asset_id,version_id:selected.version_id,
          template_id:enterpriseTemplateId,column_map:enterpriseMapped,max_rows:1000});
        render();alert('只读抽样质量检查已完成，结果仅供人工审核。');
      } else if(action==='enterprise-pit'){
        const key=ctx.root.querySelector('#tp-df-asset')?.value||'';
        const selected=available.find(x=>x.asset_id+'|'+x.version_id===key);
        if(!selected)throw Error('请先选择有签名的项目资产');
        const decision=ctx.root.querySelector('#tp-df-enterprise-decision')?.value||'';
        if(!decision)throw Error('请选择预测决策时间列，不能用业务发生时间自动代替');
        const fields=[...ctx.root.querySelectorAll('[data-df-enterprise-x]:checked')].map(x=>x.dataset.dfEnterpriseX);
        if(!fields.length)throw Error('请明确勾选至少一个业务特征字段');
        enterpriseDecisionColumn=decision;enterprisePickedFeatures=fields.slice();
        const text=ctx.root.querySelector('#tp-df-enterprise-json')?.value||enterpriseContractText;
        if(!text||text.length>200000)throw Error('请先读取合法的企业合同');
        enterpriseContractText=text;
        const contract=JSON.parse(text);
        enterpriseMapped={};ctx.root.querySelectorAll('[data-df-map]').forEach(node=>{
          if(node.value)enterpriseMapped[node.dataset.dfMap]=node.value;
        });
        enterpriseAudit=await api('/enterprise-contracts/visibility-preview',{
          asset_id:selected.asset_id,version_id:selected.version_id,contract,
          column_map:enterpriseMapped,feature_fields:fields,
          decision_time_column:decision,max_rows:1000});
        render();alert('已完成按预测时点的抽样核验，请查看被排除的记录数及原因。');
      } else if(action==='enterprise-crosswalk'){
        const key=ctx.root.querySelector('#tp-df-asset')?.value||'';
        const selected=available.find(x=>x.asset_id+'|'+x.version_id===key);
        if(!selected)throw Error('请先选择有签名的项目资产');
        enterpriseCrosswalkText=ctx.root.querySelector('#tp-df-crosswalk-json')?.value||'';
        if(!enterpriseCrosswalkText||enterpriseCrosswalkText.length>1000000)
          throw Error('需要人工审核的物料映射 JSON 数组，文本不得超过 1 MB');
        const mappings=JSON.parse(enterpriseCrosswalkText);
        if(!Array.isArray(mappings)||!mappings.length||mappings.length>20000)
          throw Error('映射必须为非空 JSON 数组，最多 20,000 条');
        const columns={};ctx.root.querySelectorAll('[data-df-crosswalk-column]').forEach(el=>{
          if(el.value)columns[el.dataset.dfCrosswalkColumn]=el.value;
        });
        if(Object.keys(columns).length!==5||new Set(Object.values(columns)).size!==5)
          throw Error('请分别选择五个不同的身份和时间字段');
        enterpriseCrosswalkAudit=await api('/enterprise-contracts/crosswalk-preview',{
          asset_id:selected.asset_id,version_id:selected.version_id,mappings,columns,max_rows:1000});
        render();alert('映射审计完成；请检查晚获知、未匹配及数据范围，未执行任何映射写入。');
      } else if(action==='enterprise-impact'){
        const key=ctx.root.querySelector('#tp-df-asset')?.value||'';
        const selected=available.find(x=>x.asset_id+'|'+x.version_id===key);
        if(!selected)throw Error('请先选择本项目中已签名的数据资产');
        const previous=ctx.root.querySelector('#tp-df-enterprise-json')?.value||enterpriseContractText;
        enterpriseCandidateText=ctx.root.querySelector('#tp-df-enterprise-new-json')?.value||'';
        if(!previous||!enterpriseCandidateText||previous.length>200000||enterpriseCandidateText.length>200000)
          throw Error('需要旧版和候选新版两份有效合同 JSON（每份不超过 200 KB）');
        enterpriseContractText=previous;
        const before_contract=JSON.parse(previous),after_contract=JSON.parse(enterpriseCandidateText);
        enterpriseImpact=await api('/enterprise-contracts/change-impact',{
          asset_id:selected.asset_id,version_id:selected.version_id,
          before_contract,after_contract,column_map:enterpriseMapped});
        render();alert('已完成当前项目冻结任务的只读影响扫描；新合同仍需业务审批。');
      } else if(action==='enterprise-preview'){
        const key=ctx.root.querySelector('#tp-df-asset')?.value||'';
        const selected=available.find(x=>x.asset_id+'|'+x.version_id===key);
        if(!selected)throw Error('\u8bf7\u5148\u9009\u62e9\u5df2\u53d1\u5e03\u7684\u6570\u636e');
        enterpriseContractText=ctx.root.querySelector('#tp-df-enterprise-json')?.value||'';
        if(!enterpriseContractText.trim()||enterpriseContractText.length>200000)throw Error('Contract JSON must be nonempty and under 200 KB');
        const contract=JSON.parse(enterpriseContractText);
        if(!contract||Array.isArray(contract)||typeof contract!=='object')throw Error('Contract must be a JSON object');
        const hint=ctx.root.querySelector('#tp-df-enterprise-entity')?.value?.trim()||null;
        enterpriseMapped={};ctx.root.querySelectorAll('[data-df-map]').forEach(node=>{
          if(node.value)enterpriseMapped[node.dataset.dfMap]=node.value;
        });
        enterpriseProfile=null;enterpriseAudit=null;enterprisePreview=await api('/enterprise-contracts/preview',{
          asset_id:selected.asset_id,version_id:selected.version_id,contract,
          column_map:enterpriseMapped,entity_key_hint:hint});
        render();alert(enterprisePreview.status==='blocked'?'\u5408\u540c\u6709\u963b\u65ad\u9879\uff0c\u8bf7\u5728\u8be6\u60c5\u4e2d\u6838\u5bf9\u3002':'\u53ea\u8bfb\u9884\u68c0\u5b8c\u6210\uff0c\u5b57\u6bb5\u548c\u53d1\u5e03\u9700\u4eba\u5de5\u786e\u8ba4\u3002',enterprisePreview.status==='blocked');
      } else if(action==='load-mappings'){
        mappingSets=(await api('/entity-mappings')).items||[];render();alert('已更新映射版本清单');
      } else if(action==='register-mapping'){
        if(bundle)throw Error('请在冻结数据组合前登记和选择映射');
        const input=ctx.root.querySelector('#tp-df-mapping-file')?.files?.[0];
        if(!input||input.size>12000000)throw Error('请选择不超过 12 MB 的映射 JSON 文件');
        const v=n=>ctx.root.querySelector(`[name="mapping_${n}"]`)?.value.trim()||'';
        const confirm=!!ctx.root.querySelector('#tp-df-mapping-confirm')?.checked;
        if(!confirm)throw Error('请先核对审批和业务口径');
        await api('/entity-mappings',{name:v('name'),source_system:v('system'),source_namespace:v('source_ns'),canonical_namespace:v('canonical_ns'),approval_ref:v('approval'),review_note:v('note'),mappings:JSON.parse(await input.text()),confirm});
        mappingSets=(await api('/entity-mappings')).items||[];render();alert('映射版本已登记，请在关联设置中选择并检查匹配情况');
      } else if(action==='suggest-relations'){await loadCandidates();await persistDraft();}
      else if(action==='add-relation'){
        if(bundle)throw Error('数据集合已冻结；请清空草稿以创建新的关联版本');
        if(reviewed.length<2)throw Error('至少需要两张已审核的数据表');
        const left=reviewed.find(x=>x.binding.alias===(anchorAlias||reviewed[0].binding.alias))||reviewed[0];
        const right=reviewed.find(x=>x.binding.alias!==left.binding.alias);
        const used=new Set(relations.map(r=>r.name));let i=1;while(used.has('manual_'+i))i++;
        const l=left.semantic?.entity_key||left.semantic?.primary_key?.[0]||left.semantic?.fields?.[0]?.source_column;
        const r=right.semantic?.entity_key||right.semantic?.primary_key?.[0]||right.semantic?.fields?.[0]?.source_column;
        relations.push({name:'manual_'+i,left_alias:left.binding.alias,right_alias:right.binding.alias,
          left_key:l,right_key:r,cardinality:'many_to_one',temporal_join:'current',selected:true});
        relationAudit=null;render();await persistDraft();
      }
      else if(action==='audit-relations')await auditRelations();
      else if(action==='freeze-bundle')await freeze();
      else if(action==='go-step'){
        const wanted=Number(btn.dataset.step);
        if(![1,2,3].includes(wanted)||(wanted===2&&!bundle)||(wanted===3&&!view))throw Error('请先完成上一阶段');
        if(pending&&wanted>1)throw Error('当前还有未确认的字段解析，请先确认数据或选择放弃本次解析');
        captureDraft();captureModelDraft();activeStep=wanted;render();await persistDraft();
      }
      else if(action==='refresh-model'){
        if(!view)throw Error('没有可读取的模型任务视图');
        captureModelDraft();const last=await api('/task-views/'+u(view.view_id)+'/model-task/latest');
        model=last?.model_task_id?last:null;await loadEvaluation();render();
        alert(evidenceError?'模型状态已更新，评价证据校验失败：'+evidenceError:
          model?'已核对模型运行状态和同折评价证据。':'该视图尚未创建模型任务。',!!evidenceError);
      }
      else if(action==='study-raw-review'||action==='study-raw-predict'){
        if(!view)throw Error('请先发布样本');const project=pid,id=view.view_id,host=ctx.root.querySelector('#tp-df-study-state'),get=k=>host?.querySelector('[data-study-raw-'+k+']'),out=get('result');
        if(!out)throw Error('请先读取已冻结模型');let data;
        if(action==='study-raw-review'){
          if(!get('review-confirm').checked)throw Error('请确认新数据审核');
          data=await api('/task-views/'+u(id)+'/frozen-study/review-source',{asset_id:get('asset').value.trim(),version_id:get('version').value.trim(),review_note:get('review').value.trim(),confirm:true});
          if(pid!==project||view?.view_id!==id||!out.isConnected)return true;
          get('bundle').value=data.bundle_id;get('replacements').value=JSON.stringify(data.replacement_reviews);out.textContent=JSON.stringify(data,null,2);
        }else{
          if(!get('confirm').checked)throw Error('请确认无标签预测成员');if(get('export'))get('export').textContent='';
          const policy=get('policy')?.checked?await checkedStudyPolicy(id,btn.dataset.stateSha):null;if(pid!==project||view?.view_id!==id||!out.isConnected)return true;
          data=await api('/task-views/'+u(id)+'/frozen-study/predict-source',{bundle_id:get('bundle').value.trim(),expected_state_sha256:btn.dataset.stateSha,source_rows:JSON.parse(get('rows').value),as_of:get('cutoff').value.trim()||null,replacement_reviews:JSON.parse(get('replacements').value),...(policy?{expected_policy_sha256:policy}:{}),confirm:true});
          if(pid!==project||view?.view_id!==id||!out.isConnected)return true;
          out.textContent=JSON.stringify({result_id:data.result_sha256,rows:data.items.length,scope:data.scope,preview:data.items.slice(0,5).map(x=>({entity:x.entity,target_at:x.target_at,prediction:x.prediction,...(x.predicted_label!==undefined?{adjusted_score:x.adjusted_score,predicted_label:x.predicted_label}:{})})),classification_policy:data.classification_policy},null,2)+'\n已登记至项目预测结果目录。';
          const exportHost=get('export');if(exportHost)exportHost.innerHTML=data.classification_policy?`<a download href="/api/v1/projects/${u(pid)}/data-foundation/frozen-source-results/${u(data.result_sha256)}/classification.csv?expected_policy_sha256=${u(data.classification_policy.policy_sha256)}">下载完整分类预测 CSV（原始分数、校准分数、类别）</a>`:'';
        }
        btn.disabled=false;
      }
      else if(action==='study-frozen-predict'){
        if(!view)throw Error('请先发布样本');const project=pid,id=view.view_id,host=ctx.root.querySelector('#tp-df-study-state');
        const output=host?.querySelector('[data-study-infer-result]');if(!output||!host.querySelector('[data-study-infer-confirm]')?.checked)throw Error('请确认预计算 X 的使用范围');
        const rows=JSON.parse(host.querySelector('[data-study-infer-rows]').value);if(!Array.isArray(rows)||!rows.length||rows.length>5000)throw Error('输入1–5000行数值矩阵');
        const features=JSON.parse(btn.dataset.features);if(rows.some(r=>!Array.isArray(r)||r.length!==features.length||r.some(v=>v!==null&&(typeof v!=='number'||!Number.isFinite(v)))))throw Error('每行必须按字段顺序包含有限数值或 null');
        const policy=host.querySelector('[data-study-infer-policy]')?.checked?await checkedStudyPolicy(id,btn.dataset.stateSha):null;if(pid!==project||view?.view_id!==id||!output.isConnected)return true;
        const data=await api('/task-views/'+u(id)+'/frozen-study/predict',{expected_state_sha256:btn.dataset.stateSha,features,rows,confirm_precomputed_features:true,...(policy?{expected_policy_sha256:policy}:{})});
        if(pid!==project||view?.view_id!==id||!output.isConnected){btn.disabled=false;return true;}
        output.innerHTML=`<p>计算 ${h(data.predictions.length)} 条${data.prediction_kind==='positive_class_probability'?'正类概率':'数值预测'}（前20条）：${h(data.predictions.slice(0,20).map(num).join('、'))}。</p><p class="muted small">预计算矩阵预览；凭证 ${h(data.receipt_sha256)}。结果未登记为正式预测资产。</p>${data.classification_policy?`<p>校准分数：${h(data.adjusted_scores.slice(0,20).map(num).join('、'))}；预测类别：${h(data.predicted_labels.slice(0,20).join('、'))}；阈值 ${num(data.classification_policy.threshold)}。</p>`:''}`;btn.disabled=false;
      }
      else if(['study-refresh','study-preview','study-submit','study-final','study-recommend','study-auto-plan'].includes(action)){
        if(!view)throw Error('请先发布样本');const id=view.view_id,project=pid,root=ctx.root;
        const state=root.querySelector('#tp-df-study-state'),config=root.querySelector('#tp-df-study-config'),previewHost=root.querySelector('#tp-df-study-preview');
        if(!state||!config||!previewHost)throw Error('缺少实验配置区域');
        const endpoint='/task-views/'+u(id)+'/feature-study';
        try{
          let result;
          if(action==='study-recommend'){
            const req=studyRequest(config),snapshot=JSON.stringify(req);const advice=await api(endpoint+'/recommend',req);
            if(pid!==project||view?.view_id!==id||!config.isConnected)return true;
            if(JSON.stringify(studyRequest(config))!==snapshot)throw Error('配置已变化，请重新请求推荐');
            const host=config.querySelector('#tp-df-study-recommendation');
            const suggested=new Set(advice.suggestions.map(x=>x.recipe));
            for(const el of config.querySelectorAll('[data-study-preprocessing]'))if(suggested.has(el.value))el.checked=true;
            previewHost._studyPlan=null;previewHost.innerHTML='';
            const labels={robust:'稳健缩放',yeo_johnson:'Yeo–Johnson',pca95:'PCA 95%'};
            host.innerHTML=`<p>仅使用首个开发训练折 ${h(advice.membership.rows)} 行 X，未拟合模型。${suggested.size?'建议比较：'+h([...suggested].map(k=>labels[k]||k).join('、')):'暂未发现需要添加预处理对照的证据。'}</p><p class="muted small">可自行调整勾选，重新生成并审核实验计划；收益需实际验证。</p>`;
          }else if(action==='study-auto-plan'){
            const req=studyRequest(config),budget=Number(config.querySelector('[data-study-fit-budget]').value),request={request:req,max_development_fits:budget};
            const auto=await api(endpoint+'/auto-plan',request);
            if(pid!==project||view?.view_id!==id||!previewHost.isConnected)return true;
            previewHost._studyPlan={req,plan:auto.study_preview,auto,request};previewHost.innerHTML=`<p>开发拟合 ${h(auto.plan.development_fits)} 次 / 预算 ${h(budget)}；最终拟合单独1次。跳过建议：${h(auto.skipped.map(x=>x.recipe).join('、')||'无')}。</p>`+studyPlanPreview(auto.study_preview);
          }else if(action==='study-preview'){
            const req=studyRequest(config);const plan=await api(endpoint+'/preview',req);
            if(pid!==project||view?.view_id!==id||!previewHost.isConnected)return true;
            previewHost._studyPlan={req,plan};previewHost.innerHTML=studyPlanPreview(plan);
          }else{
            if(action==='study-submit'){
              const frozen=previewHost._studyPlan;if(!frozen||JSON.stringify(studyRequest(config))!==JSON.stringify(frozen.req))throw Error('配置已变化，请重新生成计划');
              if(!previewHost.querySelector('[data-study-confirm]').checked||!previewHost.querySelector('[data-study-unseen]').checked)throw Error('请完成两项人工确认');
              if(frozen.auto){
                if(Number(config.querySelector('[data-study-fit-budget]').value)!==frozen.request.max_development_fits)throw Error('预算已变化，请重新规划');
                result=await api(endpoint+'/auto-submit',{request:frozen.request,auto_plan_sha256:frozen.auto.auto_plan_sha256,confirm:true,confirm_test_not_used:true});
              }else result=await api(endpoint,{request:frozen.req,plan_sha256:frozen.plan.plan_sha256,confirm:true,confirm_test_not_used:true});
            }else if(action==='study-final'){
              if(!state.querySelector('[data-study-final-confirm]')?.checked)throw Error('请确认冻结方案及最终评价');
              result=await api(endpoint+'/final',{development_sha256:btn.dataset.developmentSha,confirm:true});
            }else result=await api(endpoint);
            if(pid!==project||view?.view_id!==id||!state.isConnected)return true;
            state.innerHTML=studyResult(result);config.hidden=result.status!=='not_created';
          }
        }finally{btn.disabled=false;}
      }
      else if(action==='task-index-refresh'){await loadTaskOverview(Number(btn.dataset.offset||0));}
      else if(action==='list-feature-experiments'){
        if(!view)throw Error('请先发布样本');const host=ctx.root.querySelector('#tp-df-feature-experiments');const id=view.view_id;
        const data=await api('/task-views/'+u(id)+'/feature-experiments/runs');if(!host?.isConnected||view?.view_id!==id)return true;
        const options=data.runs.map(r=>`<option value="${h(r.run_id)}">${h(r.name)} · ${h(r.features.length)} 个 X · ${h(r.validation_kind)} · ${h(r.run_id.slice(0,8))}</option>`).join('');
        host.innerHTML=data.runs.length<2?'<p class="muted">需要至少两组成功的同视图实验。</p>':`<div class="grid grid-3"><label class="field">基础组<select data-feature-base>${options}</select></label><label class="field">增强/消融组<select data-feature-variant>${options}</select></label><label class="field">固定模型<select data-feature-model><option value="linear">线性模型</option><option value="forest">随机森林</option></select></label></div><button class="button button-primary" type="button" data-df="compare-feature-experiments">执行同折对照</button><div data-feature-result></div>`;
        if(data.runs.length>=2)host.querySelector('[data-feature-variant]').selectedIndex=1;btn.disabled=false;
      }
      else if(action==='compare-feature-experiments'){
        const host=ctx.root.querySelector('#tp-df-feature-experiments'),id=view?.view_id;if(!host||!id)throw Error('缺少实验视图');
        const output=host.querySelector('[data-feature-result]');output.textContent='正在核验两组签名预测与验证折…';
        try{const result=await api('/task-views/'+u(id)+'/feature-experiments/compare',{baseline_run_id:host.querySelector('[data-feature-base]').value,candidate_run_id:host.querySelector('[data-feature-variant]').value,model:host.querySelector('[data-feature-model]').value});
          if(!host.isConnected||view?.view_id!==id)return true;
          output.innerHTML=`<p><b>${h(result.metric)}：${num(result.mean_baseline_metric)} → ${num(result.mean_candidate_metric)}</b> · 改善量 ${num(result.mean_improvement)}（正值代表改善）</p><p>增加 ${h(result.added_features.join('、')||'无')}；移除 ${h(result.removed_features.join('、')||'无')}</p><div class="tp-df-table"><table class="data-table"><thead><tr><th>验证折</th><th>训练 / 验证</th><th>基础组</th><th>对照组</th><th>改善量</th></tr></thead><tbody>${result.folds.map(f=>`<tr><td>${h(f.fold)}</td><td>${h(f.train_rows)} / ${h(f.validation_rows)}</td><td>${num(f.baseline_metric)}</td><td>${num(f.candidate_metric)}</td><td>${num(f.improvement)}</td></tr>`).join('')}</tbody></table></div><p class="muted small">仅同折回顾性验证，反复选择特征后仍需独立测试。证据签名 ${h(result.comparison_sha256)}</p>`;
        }catch(e){output.textContent='不能比较：'+e.message;}finally{btn.disabled=false;}
      }
      else if(action==='next-evaluation'){
        if(!evaluation||evaluation.status!=='verified'||evaluation.samples?.next_offset===null)throw Error('已经是验证样本最后一页');
        const next=evaluation.samples.next_offset;await loadEvaluation(next);render();
        if(evidenceError)alert('读取验证样本失败：'+evidenceError,true);
      }
      else if(action==='sample-lineage'){
        if(!view||!evaluation||evaluation.status!=='verified')throw Error('缺少已校验的验证结果');
        const sid=btn.dataset.sampleId;
        if(!evaluation.samples?.items?.some(r=>r.sample_id===sid))throw Error('样本不属于当前验证结果页');
        selectedLineage=await api('/task-views/'+u(view.view_id)+'?sample_id='+u(sid));
        render();alert('已读取冻结 TaskView 的实际来源行与签名。');
      }
      else if(action==='save-draft'){captureDraft();captureModelDraft();const saved=await persistDraft();
        if(saved)alert('项目草稿已保存；人工审批状态不会在刷新后自动恢复。');}
      else if(action==='discard-inspection'){pending=null;render();alert('已放弃本次解析；已有已审核数据不受影响。');}
      else if(action==='clear-draft'){await ctx.req(base()+'/workflow-draft',{method:'DELETE'});
        draftRevision=0;enterprisePreview=null;enterpriseProfile=null;enterpriseAudit=null;enterpriseDecisionColumn='';enterprisePickedFeatures=[];enterpriseContractText='';enterpriseTemplateId='';enterpriseRecommend=null;enterpriseMapped={};reviewed=[];relations=[];relationAudit=null;bundle=null;view=null;model=null;evaluation=null;selectedLineage=null;evidenceError=null;taskDraft=null;modelDraft=null;activeStep=1;preview=null;
        render();alert('项目草稿已清空；已发布的语义版本和模型任务不会删除。');}
    }catch(e){alert(e.message,true);}finally{if(btn.isConnected!==false)btn.disabled=false;}return true;
  }
  async function submit(event){const form=event.target;if(!/^tp-df-(semantic|task|model)$/.test(form?.id||''))return false;
    event.preventDefault();const submitter=event.submitter;const operation=submitter?.value||'preview';
    const submit=submitter||form.querySelector('[type=submit]');if(submit)submit.disabled=true;
    try{if(form.id==='tp-df-semantic')await onSemantic(form);
      else if(form.id==='tp-df-task')await onTask(form,operation);
      else await onModel(form);
    }catch(e){alert(e.message,true);}finally{if(submit&&submit.isConnected!==false)submit.disabled=false;}return true;
  }
  function change(event){const el=event.target;
    if(el?.matches?.('[name="forecast-model"],[name="forecast-asset"]')){const host=el.closest('#tp-df-forecast-workspace');if(host){host.querySelector('[name="forecast-bundle"]').value='';host.querySelector('[name="forecast-replacements"]').value='{}';host.querySelector('[data-forecast-status]').textContent='已改变模型或数据，请重新审核。';}return true;}
    if(el?.closest?.('[data-trend-form]')&&el.name?.startsWith('trend-')){const form=el.closest('[data-trend-form]');invalidateTrend(form);void closeTrendNative().catch(()=>{});form.querySelector('[data-trend-output]').textContent='筛选条件已改变，请重新计算。';return true;}

    if(el?.id==='tp-df-asset'){enterprisePreview=null;enterpriseProfile=null;enterpriseAudit=null;enterpriseDecisionColumn='';enterprisePickedFeatures=[];enterpriseRecommend=null;enterpriseMapped={};return false;}
    if(el?.id==='tp-df-enterprise-template'){enterpriseTemplateId=el.value;enterprisePreview=null;enterpriseProfile=null;enterpriseAudit=null;enterpriseDecisionColumn='';enterprisePickedFeatures=[];enterpriseDecisionColumn='';enterprisePickedFeatures=[];enterpriseContractText='';enterpriseMapped={};return true;}

    if(el?.matches?.('[data-df-rel-field]')){
      const r=relations[Number(el.dataset.dfRel)];if(!r||bundle)return true;
      const field=el.dataset.dfRelField;
      if(field==='mode'){
        const mode=relationModes.find(([v])=>v===el.value);
        if(!mode)throw Error('关联方式不受支持');
        [r.cardinality,r.temporal_join]=mode[0].split('|');if(r.cardinality!=='many_to_one'||!['current','asof_valid'].includes(r.temporal_join))r.crosswalk_id=null;
      }else if(field==='right_alias'){
        if(r.left_alias===el.value||!reviewed.some(a=>a.binding.alias===el.value))return true;
        r.right_alias=el.value;r.crosswalk_id=null;const source=reviewed.find(a=>a.binding.alias===el.value);
        r.right_key=source.semantic?.entity_key||source.semantic?.primary_key?.[0]||source.semantic?.fields?.[0]?.source_column;
      }else if(field==='crosswalk_id'){
        r.crosswalk_id=el.value||null;
      }else if(field==='left_key'||field==='right_key'){
        const src=reviewed.find(a=>a.binding.alias===(field==='left_key'?r.left_alias:r.right_alias));
        if(!(src?.semantic?.fields||[]).some(x=>x.source_column===el.value))return true;
        r[field]=el.value;
      }else return true;
      relationAudit=null;view=null;preview=null;model=null;render();void persistDraft();return true;
    }
    if(el?.matches?.('[data-df-anchor-kind]')){
      captureDraft();if(taskDraft){taskDraft.anchor_kind=el.value;taskDraft.forecast_horizon_seconds=null;taskDraft.calendar_horizon=null;taskDraft.decision_at=null;taskDraft.training_cutoff=null;taskDraft.candidate_mode=false;taskDraft.candidate_rules=[];taskDraft.selected_candidate_names=[];}
      view=null;preview=null;model=null;modelDraft=null;render();void persistDraft();return true;
    }
    if(el?.matches?.('[data-df-relation]')){const r=relations[Number(el.dataset.dfRelation)];if(r){r.selected=el.checked;bundle=null;relationAudit=null;void persistDraft();}return true;}
    if(el?.matches?.('[data-df-anchor]')){anchorAlias=el.value;targetColumn=null;taskDraft=null;modelDraft=null;preview=null;view=null;model=null;render();void persistDraft();return true;}
    if(el?.matches?.('select[name=target_column]')&&el.closest('#tp-df-task')){targetColumn=el.value;captureDraft();if(taskDraft){taskDraft.candidate_mode=false;taskDraft.candidate_rules=[];taskDraft.selected_candidate_names=[];taskDraft.features=[];if(taskDraft.history_column===el.value)taskDraft.history_column=null;if(taskDraft.category_column===el.value)taskDraft.category_column=null;}preview=null;view=null;model=null;modelDraft=null;render();void persistDraft();return true;}
    if(el?.matches?.('select[name=decision_at],select[name=target_at],select[name=anchor_id],input[name=history_hours],input[name=forecast_hours],input[name=forecast_months],select[name=forecast_month_alignment]')&&el.closest('#tp-df-task')){captureDraft();if(taskDraft?.candidate_mode){taskDraft.candidate_mode=false;taskDraft.candidate_rules=[];taskDraft.selected_candidate_names=[];taskDraft.features=[];}preview=null;view=null;model=null;modelDraft=null;modelOptions=null;evaluation=null;render();void persistDraft();return true;}
    if(el?.matches?.('[data-df-model-kind]')){captureModelDraft();render();void persistDraft();return true;}
    return false;
  }
  window.TimePilotDataFoundation={render:renderPage,click,submit,change,parseBusinessActualCsv,sourceConfig,capturedReceipt};
})();
