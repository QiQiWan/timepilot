/* Signed, exploratory single-series diagnostics. No automatic feature approval. */
(() => {
  'use strict';
  const h=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const n=x=>typeof x==='number'&&Number.isFinite(x)?(x!==0&&Math.abs(x)<.0001?x.toExponential(4):Number(x.toPrecision(7)).toLocaleString('zh-CN',{maximumSignificantDigits:7})):'—';
  function graph(values,caption,{bars=false}={}){
    if(!Array.isArray(values)||!values.length||!values.every(Number.isFinite))return '';
    const w=650,ht=145,p=16,lo=Math.min(0,...values),hi=Math.max(0,...values),range=hi-lo||1;
    const y=v=>p+(hi-v)*(ht-2*p)/range,dx=(w-2*p)/Math.max(1,values.length-1),zero=y(0);
    // Keep full data in export; chart alone is decimated with explicit notice.
    const stride=Math.max(1,Math.ceil(values.length/500)),indices=values.map((_,i)=>i).filter(i=>i%stride===0||i===values.length-1);
    const shapes=bars?indices.map(i=>`<line x1="${p+i*dx}" x2="${p+i*dx}" y1="${zero}" y2="${y(values[i])}" stroke="#548f83" stroke-width="${Math.max(1,Math.min(9,dx*.75))}"/>`).join(''):`<polyline points="${indices.map(i=>`${p+i*dx},${y(values[i])}`).join(' ')}" stroke="#548f83" stroke-width="1.5" fill="none"/>`;
    return `<figure><figcaption>${h(caption)} · ${n(values.length)} 点${stride>1?'（图形抽稀，计算未抽样）':''} · 范围 ${n(Math.min(...values))} 至 ${n(Math.max(...values))}</figcaption><svg viewBox="0 0 ${w} ${ht}" role="img" aria-label="${h(caption)}" style="width:100%;max-height:180px"><line x1="${p}" x2="${w-p}" y1="${zero}" y2="${zero}" stroke="currentColor" opacity=".25"/>${shapes}</svg></figure>`;
  }
  function methodResult(r){
    let extra='';
    if(r.status!=='computed')extra=`<p class="helper">不适用：${h(r.reason)}</p>`;
    else {
      if(r.lag)extra+=graph(r.values,'滞后 0 至 '+r.max_lag+' 步',{bars:true})+`<div class="table-wrap"><table class="data-table"><thead><tr><th>滞后步</th><th>系数</th></tr></thead><tbody>${r.lag.map((k,i)=>`<tr><td>${k}</td><td>${n(r.values[i])}</td></tr>`).join('')}</tbody></table></div>`;
      if(r.statistic!=null){const bound=r.p_value_bound==='upper'?'≤ ':r.p_value_bound==='lower'?'≥ ':'';extra+=`<p>统计量 ${n(r.statistic)}；p ${bound}${n(r.p_value)}（边际，未校正）；${r.reject_null===null?'表格边界不足以判定':r.reject_null?'在声明假设下拒绝 H₀':'证据不足以拒绝 H₀'}。${r.used_lag!=null?'实际滞后 '+n(r.used_lag)+'；':''}${r.max_lag!=null?'最大/检验滞后 '+n(r.max_lag)+'；':''}${r.regression?'确定性项 '+h(r.regression)+'；':''}${r.effective_n!=null?'有效样本 '+n(r.effective_n)+'；':''}</p>`;}
      if(r.critical_values)extra+=`<p>临界值：${Object.entries(r.critical_values).map(([k,v])=>`${h(k)}: ${n(v)}`).join('；')}</p>`;
      if(r.peaks)extra+=graph(r.relative_power,'线性去趋势相对功率谱（频率从低到高）')+`<p>候选周期（采样步；非显著性结论）</p><table class="data-table"><thead><tr><th>周期步数</th><th>频率</th><th>相对功率</th></tr></thead><tbody>${r.peaks.map(p=>`<tr><td>${n(p.period_steps)}</td><td>${n(p.frequency_cycles_per_step)}</td><td>${n(100*p.relative_power)}%</td></tr>`).join('')}</tbody></table>`;
      if(r.method==='welch')extra+=graph(r.relative_power,'Welch 正频率相对能量')+`<p>谱熵 ${n(r.spectral_entropy)}；低频能量占比 ${n(100*r.low_frequency_fraction)}%；分段 ${n(r.nperseg)} 步，重叠 ${n(r.noverlap)} 步。</p>`;
      if(r.method==='robust_mad')extra+=`<p>中位数 ${n(r.median)}；MAD ${n(r.mad)}；离群候选 ${n(r.candidate_count)} 项；最多展示100项的零基观测序号：${r.candidate_indices.map(n).join('、')}。不自动删除。</p>`;
      if(r.method==='block_bootstrap_mean')extra+=`<p>均值 ${n(r.mean)}；${n(100*r.confidence_level)}% 近似区间 [${r.confidence_interval.map(n).join(', ')}]；块长 ${n(r.block_length)}；重采样 ${n(r.bootstrap_reps)} 次。依赖平稳与弱相关假设。</p>`;
      if(r.method==='cusum')extra+=`<p>第 ${n(r.split_after_count)} 个观测之后的变化候选；前段均值 ${n(r.before_mean)}，后段均值 ${n(r.after_mean)}；无显著性结论。</p>`;
      if(r.trend)extra+=`<p>周期 ${n(r.period_steps)} 步；双侧平滑，仅供回顾性分解。</p>`+graph(r.trend,'趋势')+graph(r.seasonal,'季节项')+graph(r.residual,'残差');
      if(r.warnings?.length)extra+=`<p class="helper">计算提示：${r.warnings.map(h).join('；')}</p>`;
    }
    return `<details class="helper" data-temporal-method-result><summary>${h(r.title)} · ${r.status==='computed'?'已计算':'不适用'}</summary>${r.null_hypothesis?`<p>H₀：${h(r.null_hypothesis)}</p>`:''}<p class="muted small">${h(r.assumptions)}</p>${extra}</details>`;
  }
  async function mount(host,columns,getMethods,execute,getContext){
    if(!host)return;
    host.innerHTML='<h2>时序统计分析</h2><p class="muted small">使用已审核的实际观测、单实体和明确采样周期进行诊断；与预测训练折隔离。</p><button type="button" class="button" data-temporal-open>展开时序分析</button><div data-temporal-body></div>';
    const button=host.querySelector('[data-temporal-open]'),body=host.querySelector('[data-temporal-body]');
    button.onclick=async()=>{
      button.disabled=true;
      try{
        const [catalog,context]=await Promise.all([getMethods(),getContext()]);if(!host.isConnected)return;
        const revisions=(context.revisions||[]).filter(r=>r.confirmed&&r.event_time&&r.availability==='known_time'&&['actual','observed'].includes(r.record_mode)&&r.shapes?.some(s=>['series','panel'].includes(s))&&!r.shapes?.some(s=>['event','edge','external','hierarchy','media_ref'].includes(s)));
        if(!catalog.backend_available||!revisions.length){body.textContent=!catalog.backend_available?'需要安装 statsmodels 运行依赖。':'暂无符合要求的审核语义。请先确认实际观测、业务时间、获知时间和实体字段。';return;}
        let last=null;
        const opts=columns.map(c=>`<option value="${h(c)}">${h(c)}</option>`).join('');
        body.innerHTML=`<div class="helper"><label class="field"><span>已审核语义版本</span><select data-temporal-semantic>${revisions.length>1?'<option value="">请选择</option>':''}${revisions.map(r=>`<option value="${h(r.semantic_sha256)}">${h(r.semantic_sha256.slice(0,12))} · ${h(r.grain)}</option>`).join('')}</select></label><p data-temporal-context class="muted small"></p><label class="field"><span>数值字段</span><select data-temporal-column>${opts}</select></label><label class="field" data-temporal-entity-wrap><span>实体准确编码</span><input data-temporal-entity placeholder="保留前导零"></label><div class="grid grid-2"><label class="field"><span>开始时刻（可选）</span><input data-temporal-start placeholder="2024-01-01T00:00:00+08:00"></label><label class="field"><span>分析截止/获知时刻（必填）</span><input data-temporal-cutoff placeholder="2026-01-01T00:00:00+08:00"></label></div><div class="grid grid-2"><label class="field"><span>采样周期</span><select data-temporal-cadence><option value="fixed_seconds">固定秒数</option><option value="month_start">自然月初</option><option value="month_end">自然月末</option></select></label><label class="field" data-temporal-step-wrap><span>采样间隔（秒）</span><input data-temporal-step type="number" min="1" max="31536000" value="86400"></label></div><div class="grid grid-2"><label class="field"><span>最大滞后/检验滞后（步）</span><input data-temporal-lag type="number" min="1" max="${catalog.max_lag}" value="12"></label><label class="field"><span>ADF / KPSS 确定性项</span><select data-temporal-regression><option value="c">常数</option><option value="ct">常数和线性趋势</option></select></label><label class="field"><span>STL 周期（仅选 STL 时填写）</span><input data-temporal-period type="number" min="2" max="365"></label><label class="field"><span>边际显著性水平</span><select data-temporal-alpha><option value="0.05">0.05</option><option value="0.01">0.01</option><option value="0.10">0.10</option></select></label></div><label class="field"><span>Bootstrap 块长（采样步；预先确认）</span><input data-temporal-block type="number" min="2" max="256" value="8"></label><p>分析方法</p><div class="grid grid-2">${catalog.methods.map(m=>`<label class="check-row"><input type="checkbox" data-temporal-method value="${h(m.id)}" ${['acf','pacf','periodogram'].includes(m.id)?'checked':''}>${h(m.title)}</label>`).join('')}</div><p class="muted small">不自动填补缺失、合并重复时间或使用晚到观测；同一次分析不提供多重比较校正。若要据此选择预测特征，应限定训练区间并在独立验证中重测。</p><button type="button" class="button button-primary" data-temporal-run>计算时序统计</button> <button type="button" class="button" data-temporal-export disabled>导出证据 JSON</button><div data-temporal-result role="status"></div></div>`;
        const q=s=>body.querySelector('[data-temporal-'+s+']'), rev=()=>revisions.find(r=>r.semantic_sha256===q('semantic').value), showContext=()=>{const r=rev();q('context').textContent=r?`时间字段：${r.event_time}；实体字段：${r.entity_key||'无'}；源时区：${r.time_zone}`:'请选择语义版本';q('entity-wrap').hidden=!r?.entity_key;if(!r?.entity_key)q('entity').value='';};
        q('semantic').onchange=showContext;showContext();q('cadence').onchange=()=>{q('step-wrap').hidden=q('cadence').value!=='fixed_seconds';};
        const result=q('result'),run=q('run'),exp=q('export');
        run.onclick=async()=>{
          last=null;exp.disabled=true;run.disabled=true;result.textContent='正在执行签名数据分析…';
          try{
            const r=rev(),methods=[...body.querySelectorAll('[data-temporal-method]:checked')].map(el=>el.value);
            if(!r||!methods.length||!q('cutoff').value.trim()||(r.entity_key&&!q('entity').value.trim()))throw Error('请填写语义、实体、截止时间及分析方法');
            const num=(id)=>{const el=q(id);if(!el.value||!el.checkValidity())throw Error('数值参数无效：'+id);return Number(el.value);};
            const payload={semantic_sha256:r.semantic_sha256,column:q('column').value,as_of:q('cutoff').value.trim(),cadence:q('cadence').value,methods,max_lag:num('lag'),regression:q('regression').value,alpha:Number(q('alpha').value)};
            if(r.entity_key)payload.entity_value=q('entity').value;
            if(q('start').value.trim())payload.start_at=q('start').value.trim();
            if(payload.cadence==='fixed_seconds')payload.step_seconds=num('step');
            if(methods.includes('stl'))payload.seasonal_period=num('period');if(methods.includes('block_bootstrap_mean'))payload.block_length=num('block');
            const a=await execute(payload);if(!host.isConnected)return;last=a;exp.disabled=false;
            result.innerHTML=`<p><b>已使用 ${n(a.rows_used)} / ${n(a.rows_scanned)} 行</b> · 单位 ${h(a.unit||'未声明')} · ${h(a.first_event_at)} 至 ${h(a.last_event_at)}</p><p>排除其他实体 ${n(a.excluded.other_entity)}；区间外 ${n(a.excluded.outside_interval)}；未获知 ${n(a.excluded.not_yet_visible)}；未成熟标签 ${n(a.excluded.immature_label)}。</p>${graph(a.observed_values,'实际观测（时间顺序）')}${a.results.map(methodResult).join('')}<p class="muted small">${h(a.notice)}<br>证据 SHA256：${h(a.analysis_sha256)}</p>`;
          }catch(e){if(host.isConnected)result.textContent=e.message||String(e);}finally{run.disabled=false;}
        };
        exp.onclick=()=>{if(!last)return;const url=URL.createObjectURL(new Blob([JSON.stringify(last,null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download='temporal-analysis.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);};
      }catch(e){if(host.isConnected)body.textContent=e.message||String(e);button.disabled=false;}
    };
  }
  window.TimePilotTemporalAnalysis={mount};
})();
