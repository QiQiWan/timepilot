/* Model Hub custom Python package editor and local inference workbench. */
(() => {
  'use strict';
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const enc = value => encodeURIComponent(String(value));
  const post = body => ({method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
  const defaultSource = `class Predictor:\n    def load(self, context):\n        self.offset = 1.0\n\n    def predict(self, batch, context):\n        values = batch.features["x"]\n        return {"predictions": [float(value) * 2.0 + self.offset for value in values]}\n\n    def health(self):\n        return {"ready": True}\n\n    def close(self):\n        pass\n`;
  const inputSchema = {type:'object',properties:{features:{type:'object',properties:{x:{type:'array',items:{type:'number'}}},required:['x'],additionalProperties:false},index:{type:'array'},schema:{type:'object'},metadata:{type:'object'}},required:['features'],additionalProperties:false};
  const outputSchema = {type:'object',properties:{predictions:{type:'array',items:{type:'number'}},metadata:{type:'object'}},required:['predictions'],additionalProperties:false};
  const sampleInput = {features:{x:[1,2,3]},index:['sample-1','sample-2','sample-3'],metadata:{}};

  async function mount(host, context, projectId) {
    if (!host) return;
    const base = `/projects/${enc(projectId)}/data-foundation/model-hub`;
    const api = (path, options={}) => context.req(base + path, options);
    let busy = false;
    let modelList = [];

    host.innerHTML = `
      <div class="section-row"><div><h2>Model Hub · 外部模型中心</h2><p class="muted small">登记已训练模型，管理代码、权重、运行环境和推理记录。支持完整 ZIP 模型包或单文件代码编辑。运行时默认关闭，生产请由管理员配置 OCI。</p></div><button class="button button-small" type="button" data-mh-action="refresh">刷新</button></div>
      <form class="panel mh-zip-upload" data-mh-zip-form>
        <div class="section-row"><div><b>上传完整模型包 ZIP</b><p class="muted tiny">适合包含多文件源码、预处理模块、多个权重和依赖清单的模型项目。</p></div><div class="action-row"><input name="package" type="file" accept=".zip,application/zip" required><button class="button button-primary" type="submit">上传并登记 ZIP</button></div></div>
        <p class="muted tiny" data-mh-zip-status role="status">ZIP 根目录必须包含 manifest.yaml；平台只做静态校验，不在登记时执行代码。</p>
      </form>
      <div class="mh-editor-grid">
        <form class="mh-editor panel" data-mh-form>
          <h3>登记自定义 Python 模型</h3>
          <div class="grid grid-2">
            <label class="field"><span>模型名称</span><input name="name" required maxlength="120" value="demo-custom-regressor"></label>
            <label class="field"><span>版本</span><input name="version" required value="1.0.0" pattern="[0-9]+\\.[0-9]+\\.[0-9]+"></label>
          </div>
          <div class="grid grid-2">
            <label class="field"><span>框架标记</span><select name="framework"><option value="python">Python / NumPy</option><option value="pytorch">PyTorch</option><option value="tensorflow">TensorFlow</option><option value="jax">JAX</option><option value="onnx">ONNX Runtime</option><option value="custom">自定义框架</option></select></label>
            <label class="field"><span>源代码文件（可选）</span><input name="source_file" type="file" accept=".py,text/x-python"></label>
          </div>
          <div class="grid grid-3">
            <label class="field"><span>CPU 核数</span><input name="cpu" type="number" min="0.25" max="64" step="0.25" value="1"></label>
            <label class="field"><span>内存上限（MiB）</span><input name="memory_mb" type="number" min="256" max="131072" step="256" value="2048"></label>
            <label class="field"><span>GPU 数量（当前 CPU 优先，保持 0）</span><input name="gpu_count" type="number" min="0" max="0" step="1" value="0" readonly></label>
          </div>
          <div class="grid grid-2">
            <label class="field"><span>推理超时（秒）</span><input name="timeout_seconds" type="number" min="1" max="3600" value="60"></label>
            <label class="field"><span>最大批量样本数</span><input name="max_batch_size" type="number" min="1" max="1000000" value="256"></label>
          </div>
          <label class="field"><span>模型入口代码 · src/model.py</span><textarea name="source_code" data-mh-code rows="15" spellcheck="false" class="mh-code">${esc(defaultSource)}</textarea></label>
          <div class="grid grid-2">
            <label class="field"><span>权重文件（可选）</span><input name="weight" type="file"></label>
            <label class="field"><span>依赖锁文件（可选）</span><input name="requirements_file" type="file" accept=".txt,.lock"></label>
          </div>
          <label class="field"><span>requirements.lock 内容（可选，OCI 构建要求带哈希锁定）</span><textarea name="requirements_lock" rows="3" spellcheck="false" class="mh-code" placeholder="package==version --hash=sha256:..."></textarea></label>
          <details><summary>输入输出合同（JSON Schema）</summary>
            <label class="field"><span>输入合同</span><textarea name="input_schema" rows="8" class="mh-code" spellcheck="false">${esc(JSON.stringify(inputSchema,null,2))}</textarea></label>
            <label class="field"><span>输出合同</span><textarea name="output_schema" rows="7" class="mh-code" spellcheck="false">${esc(JSON.stringify(outputSchema,null,2))}</textarea></label>
          </details>
          <div class="action-row"><button class="button button-primary" type="submit">检查并登记模型包</button><button class="button" type="button" data-mh-action="reset-code">恢复示例代码</button></div>
          <p class="muted tiny" data-mh-form-status role="status">登记阶段只检查包结构和接口签名，不执行代码。</p>
        </form>
        <div class="mh-registry-column">
          <section class="panel"><div class="section-row"><h3>模型资产与版本</h3><span class="muted tiny" data-mh-count>读取中</span></div><div data-mh-models><p class="muted">正在读取模型资产…</p></div></section>
          <section class="panel mh-binding-panel"><div class="section-row"><div><h3>数据资产绑定与批量推理</h3><p class="muted tiny">选择已物化的 TaskView，将字段映射到模型输入合同。当前按 CPU 分块推理，标签仅用于结果评价，不会送入模型输入。</p></div><button class="button button-small" type="button" data-mh-action="refresh-bindings">刷新</button></div>
            <label class="field"><span>模型版本</span><select data-mh-bind-model><option value="">先登记模型</option></select></label>
            <label class="field"><span>数据资产（TaskView）</span><select data-mh-bind-source><option value="">读取中</option></select></label>
            <label class="field"><span>字段映射 JSON</span><textarea data-mh-bind-mapping rows="6" class="mh-code" spellcheck="false">${esc(JSON.stringify({feature_map:{x:'sales_lag_1'},unit:'vehicles',horizon:1},null,2))}</textarea></label>
            <div class="action-row"><button class="button button-small" type="button" data-mh-action="auto-map">自动匹配字段</button><button class="button button-primary" type="button" data-mh-action="create-binding">创建数据绑定</button></div>
            <p class="muted tiny" data-mh-binding-status role="status">先选择模型版本和 TaskView，再配置模型特征与数据列的对应关系。</p>
            <div data-mh-bindings><p class="muted small">读取绑定中…</p></div>
            <pre class="mh-output" data-mh-binding-output aria-live="polite">绑定预览和批量推理结果显示在这里。</pre>
            <div class="section-row"><h4>批量推理批次</h4><button class="button button-small" type="button" data-mh-action="refresh-binding-runs">刷新批次</button></div>
            <div data-mh-binding-runs><p class="muted small">读取中…</p></div>
          </section>
          <section class="panel"><div class="section-row"><h3>后台推理任务</h3><button class="button button-small" type="button" data-mh-action="refresh-jobs">刷新任务</button></div><div data-mh-jobs><p class="muted">读取中…</p></div></section>
          <section class="panel"><div class="section-row"><h3>长驻模型实例</h3><button class="button button-small" type="button" data-mh-action="refresh-instances">刷新实例</button></div><div data-mh-instances><p class="muted">读取中…</p></div></section>
          <section class="panel"><div class="section-row"><h3>最近推理记录</h3><button class="button button-small" type="button" data-mh-action="refresh-runs">刷新记录</button></div><div data-mh-runs><p class="muted">读取中…</p></div></section>
        </div>
      </div>
      <section class="panel mh-inference" data-mh-inference hidden><div class="section-row"><h3>模型推理测试</h3><span class="muted tiny" data-mh-target></span></div><div class="grid grid-2"><label class="field"><span>推理设备</span><select data-mh-device><option value="cpu">CPU（当前默认运行方式）</option></select></label><div></div></div><label class="field"><span>输入 JSON</span><textarea data-mh-input rows="8" class="mh-code" spellcheck="false">${esc(JSON.stringify(sampleInput,null,2))}</textarea></label><div class="action-row"><button class="button button-primary" data-mh-action="predict" type="button">同步测试</button><button class="button" data-mh-action="queue-predict" type="button">提交后台推理</button><button class="button" data-mh-action="close-inference" type="button">关闭</button></div><pre class="mh-output" data-mh-output aria-live="polite">等待执行</pre></section>`;

    const form = host.querySelector('[data-mh-form]');
    const zipForm = host.querySelector('[data-mh-zip-form]');
    const zipStatus = host.querySelector('[data-mh-zip-status]');
    const formStatus = host.querySelector('[data-mh-form-status]');
    const modelsHost = host.querySelector('[data-mh-models]');
    const runsHost = host.querySelector('[data-mh-runs]');
    const jobsHost = host.querySelector('[data-mh-jobs]');
    const instancesHost = host.querySelector('[data-mh-instances]');
    const bindingHost = host.querySelector('[data-mh-bindings]');
    const bindingRunsHost = host.querySelector('[data-mh-binding-runs]');
    const bindingStatus = host.querySelector('[data-mh-binding-status]');
    const bindingOutput = host.querySelector('[data-mh-binding-output]');
    const inferenceHost = host.querySelector('[data-mh-inference]');
    let inferenceTarget = null;

    async function refreshBindingSources() {
      const [sources, models] = await Promise.all([api('/data-sources'), api('/models?offset=0&limit=100')]);
      const sourceSelect = host.querySelector('[data-mh-bind-source]');
      const modelSelect = host.querySelector('[data-mh-bind-model]');
      const usable = (sources.items || []).filter(x => x.state === 'available');
      sourceSelect.innerHTML = usable.length ? usable.map(x => `<option value="${esc(x.view_id)}">${esc(x.view_id)} · ${esc(x.row_count)} 行 · ${esc(x.columns?.length||0)} 列</option>`).join('') : '<option value="">暂无可用 TaskView</option>';
      const versions = [];
      for (const model of (models.items || [])) {
        const data = await api(`/models/${enc(model.model_id)}/versions`);
        for (const v of (data.versions || [])) versions.push({model_id:model.model_id,name:model.name,version:v.version});
      }
      modelSelect.innerHTML = versions.length ? versions.map(x => `<option value="${esc(x.model_id)}@${esc(x.version)}">${esc(x.name)} · ${esc(x.version)}</option>`).join('') : '<option value="">暂无模型版本</option>';
    }

    async function refreshBindings() {
      const result = await api('/bindings?limit=50');
      const items = result.items || [];
      bindingHost.innerHTML = items.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>模型版本</th><th>数据快照</th><th>状态</th><th>操作</th></tr></thead><tbody>${items.map(x=>`<tr><td>${esc(x.model_id)}<small class="muted">${esc(x.version)}</small></td><td>${esc(x.source_ref)}<small class="muted">${esc(String(x.source_sha256).slice(0,12))}…</small></td><td>${esc(x.status)}</td><td><button class="button button-small" data-mh-action="preview-binding" data-binding="${esc(x.binding_id)}">预览</button> <button class="button button-small" data-mh-action="submit-binding" data-binding="${esc(x.binding_id)}">全量 CPU 推理</button></td></tr>`).join('')}</tbody></table></div>` : '<p class="muted small">暂无数据绑定。</p>';
    }

    async function refreshBindingRuns() {
      const result = await api('/binding-runs?limit=20');
      const items = result.items || [];
      bindingRunsHost.innerHTML = items.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>批次</th><th>状态</th><th>完成</th><th>失败</th><th>操作</th></tr></thead><tbody>${items.map(x=>`<tr><td class="mono">${esc(String(x.binding_run_id).slice(0,12))}…</td><td>${esc(x.status)}</td><td>${esc(x.completed_chunks)}/${esc(x.chunk_count)}<small class="muted">待提交 ${esc(x.pending_chunks||0)}</small></td><td>${esc(x.failed_chunks)}</td><td><button class="button button-small" data-mh-action="refresh-binding-run" data-binding-run="${esc(x.binding_run_id)}">详情</button> ${['queued','running'].includes(x.status)?`<button class="button button-small" data-mh-action="cancel-binding-run" data-binding-run="${esc(x.binding_run_id)}">取消排队部分</button>`:''} ${['failed','partially_cancelled','cancelled'].includes(x.status)?`<button class="button button-small" data-mh-action="retry-binding-run" data-binding-run="${esc(x.binding_run_id)}">重试未完成分块</button>`:''}</td></tr>`).join('')}</tbody></table></div>` : '<p class="muted small">暂无批量推理批次。</p>';
    }

    async function refreshRuns() {
      const result = await api('/runs?limit=20');
      const items = result.items || [];
      runsHost.innerHTML = items.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>模型</th><th>版本</th><th>状态</th><th>耗时</th><th>时间</th></tr></thead><tbody>${items.map(x=>`<tr><td>${esc(x.model_id)}</td><td>${esc(x.version)}</td><td>${esc(x.status)}</td><td>${x.latency_ms==null?'—':esc(x.latency_ms)+' ms'}</td><td>${esc(x.created_at)}</td></tr>`).join('')}</tbody></table></div>` : '<p class="muted small">暂无推理记录。</p>';
    }

    async function refreshJobs() {
      const result = await api('/jobs?limit=30');
      const items = result.items || [];
      jobsHost.innerHTML = items.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>模型</th><th>版本</th><th>状态</th><th>阶段</th><th>提交时间</th><th>操作</th></tr></thead><tbody>${items.map(x=>`<tr><td>${esc(x.model_id)}</td><td>${esc(x.version)}</td><td>${esc(x.status)}</td><td>${esc(x.phase)}</td><td>${esc(x.created_at)}</td><td>${x.status==='queued'?`<button class="button button-small" data-mh-action="cancel-job" data-job="${esc(x.job_id)}">取消</button>`:esc(x.result_run_id||x.error||'—')}</td></tr>`).join('')}</tbody></table></div>` : '<p class="muted small">暂无后台推理任务。</p>';
    }

    async function refreshInstances() {
      const result = await api('/runtime-instances?limit=30');
      const items = result.items || [];
      const cpuSummary = `<p class="muted tiny">当前项目 CPU 预留 ${esc(Number(result.project_cpu_reserved_cores||0).toFixed(2))} 核 · 全局预留 ${esc(Number(result.global_cpu_reserved_cores||0).toFixed(2))} / ${esc(Number(result.cpu_budget_cores||0).toFixed(2))} 核 · 全局活跃推理 ${esc(result.global_active_requests||0)}</p>`;
      instancesHost.innerHTML = cpuSummary + (items.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>模型</th><th>版本</th><th>设备</th><th>CPU 请求</th><th>活跃请求</th><th>状态</th><th>请求数</th><th>预热数</th><th>最近延迟</th></tr></thead><tbody>${items.map(x=>`<tr><td>${esc(x.model_id)}</td><td>${esc(x.version)}</td><td>${esc(x.device)}</td><td>${esc(x.cpu_request||1)}</td><td>${esc(x.active_requests||0)}</td><td>${esc(x.status)}</td><td>${esc(x.request_count)}</td><td>${esc(x.warmup_count||0)}</td><td>${x.last_latency_ms==null?'—':esc(x.last_latency_ms)+' ms'}</td></tr>`).join('')}</tbody></table></div>` : '<p class="muted small">尚无长驻模型实例。后台任务首次执行时会自动启动实例。</p>');
    }

    async function refreshModels() {
      const result = await api('/models?limit=100');
      modelList = result.items || [];
      host.querySelector('[data-mh-count]').textContent = `${result.total || 0} 个模型`;
      if (!modelList.length) {
        modelsHost.innerHTML = '<p class="muted small">尚未登记外部模型。可以在左侧填写 Python 接口代码，或上传现有模型包 ZIP（API 支持）。</p>';
        return;
      }
      const groups = await Promise.all(modelList.map(async model => {
        const versions = await api(`/models/${enc(model.model_id)}/versions`);
        return {model, versions:versions.versions || []};
      }));
      modelsHost.innerHTML = groups.map(({model,versions}) => `<article class="mh-model-card"><div class="section-row"><div><b>${esc(model.name)}</b><small class="muted">${esc(model.model_id)} · 最新 ${esc(model.latest_version)}</small></div><span class="badge success">${versions.length} 个版本</span></div>${versions.map(v=>`<div class="mh-version-row"><div><b>v${esc(v.version)}</b><small class="muted">SHA256 ${esc(String(v.package_sha256).slice(0,16))}… · ${Number(v.total_bytes||0).toLocaleString()} B · ${v.runtime_builds?.some(b=>b.status==='ready')?'运行环境已就绪':'尚未构建'}</small></div><div class="action-row"><button class="button button-small" data-mh-action="build" data-model="${esc(model.model_id)}" data-version="${esc(v.version)}">构建运行环境</button><button class="button button-small" data-mh-action="infer-open" data-model="${esc(model.model_id)}" data-version="${esc(v.version)}">推理测试</button></div></div>`).join('')}</article>`).join('');
    }

    form.addEventListener('change', async event => {
      if (event.target.name === 'source_file') {
        const file = event.target.files?.[0];
        if (file) {
          if (file.size > 2 * 1024 * 1024) { formStatus.textContent = 'Python 源代码文件超过 2 MiB'; event.target.value=''; return; }
          host.querySelector('[data-mh-code]').value = await file.text();
        }
      }
      if (event.target.name === 'requirements_file') {
        const file = event.target.files?.[0];
        if (file) {
          if (file.size > 256 * 1024) { formStatus.textContent = '依赖锁文件超过 256 KiB'; event.target.value=''; return; }
          form.elements.requirements_lock.value = await file.text();
        }
      }
    });

    zipForm.addEventListener('submit', async event => {
      event.preventDefault();
      if (busy) return;
      const file = zipForm.elements.package.files?.[0];
      if (!file) { zipStatus.textContent = '请选择模型包 ZIP 文件。'; return; }
      if (file.size > 512 * 1024 * 1024) { zipStatus.textContent = '模型包超过 512 MiB。'; return; }
      busy = true;
      const button = zipForm.querySelector('[type="submit"]'); button.disabled = true;
      zipStatus.textContent = '正在上传并校验模型包…';
      try {
        const body = new FormData(); body.append('package', file, file.name);
        const result = await api('/packages', {method:'POST', body});
        zipStatus.textContent = `ZIP 登记成功：${result.model_id} · ${result.version} · ${result.artifact_integrity || '已登记'}。请继续构建运行环境。`;
        context.toast?.('模型包已登记');
        await refreshModels();
      } catch (error) { zipStatus.textContent = `ZIP 登记失败：${error.message || error}`; }
      finally { busy = false; button.disabled = false; }
    });

    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (busy) return;
      busy = true;
      const submit = form.querySelector('[type="submit"]'); submit.disabled = true;
      formStatus.textContent = '正在校验合同并登记模型包…';
      try {
        const data = new FormData(form);
        const weight = form.elements.weight.files?.[0];
        const body = new FormData();
        for (const key of ['name','version','source_code','input_schema','output_schema','framework','requirements_lock','cpu','memory_mb','gpu_count','timeout_seconds','max_batch_size']) body.append(key, data.get(key) || '');
        if (weight) body.append('weight', weight, weight.name);
        const result = await api('/custom-packages', {method:'POST', body});
        formStatus.textContent = `登记成功：${result.model_id} · ${result.version} · SHA256 ${String(result.package_sha256).slice(0,16)}…。尚未执行代码，请构建运行环境。`;
        context.toast?.('模型包已登记');
        await refreshModels();
      } catch (error) {
        formStatus.textContent = `登记失败：${error.message || error}`;
      } finally { busy = false; submit.disabled = false; }
    });

    host.addEventListener('click', async event => {
      const button = event.target.closest('[data-mh-action]');
      if (!button || busy) return;
      const action = button.dataset.mhAction;
      if (action === 'reset-code') { form.elements.source_code.value = defaultSource; formStatus.textContent='已恢复示例代码。'; return; }
      if (action === 'close-inference') { inferenceHost.hidden=true; inferenceTarget=null; return; }
      if (action === 'infer-open') {
        inferenceTarget = {model:button.dataset.model,version:button.dataset.version};
        host.querySelector('[data-mh-target]').textContent = `${inferenceTarget.model} · ${inferenceTarget.version}`;
        inferenceHost.hidden=false; host.querySelector('[data-mh-output]').textContent='等待执行';
        inferenceHost.scrollIntoView({behavior:'smooth',block:'nearest'}); return;
      }
      if (!['refresh','refresh-runs','refresh-jobs','refresh-instances','refresh-bindings','refresh-binding-runs','auto-map','create-binding','preview-binding','submit-binding','refresh-binding-run','cancel-binding-run','retry-binding-run','build','predict','queue-predict','cancel-job'].includes(action)) return;
      busy=true; button.disabled=true;
      try {
        if (action === 'refresh' || action === 'refresh-runs' || action === 'refresh-jobs' || action === 'refresh-instances' || action === 'refresh-bindings' || action === 'refresh-binding-runs') {
          if (action==='refresh') await refreshModels();
          if (action==='refresh-runs' || action==='refresh') await refreshRuns();
          if (action==='refresh-jobs' || action==='refresh') await refreshJobs();
          if (action==='refresh-instances' || action==='refresh') await refreshInstances();
          if (action==='refresh-bindings' || action==='refresh') { await refreshBindingSources(); await refreshBindings(); }
          if (action==='refresh-binding-runs' || action==='refresh') await refreshBindingRuns();
        } else if (action === 'auto-map') {
          const selected = host.querySelector('[data-mh-bind-model]').value;
          const split = selected.lastIndexOf('@');
          if (split < 1) throw new Error('请先选择模型版本');
          const model = selected.slice(0, split), version = selected.slice(split + 1);
          const source = host.querySelector('[data-mh-bind-source]').value;
          if (!source) throw new Error('请先选择可用 TaskView');
          const query = new URLSearchParams({model_id:model,version,source_view_id:source});
          const suggestion = await api(`/binding-template?${query.toString()}`);
          host.querySelector('[data-mh-bind-mapping]').value = JSON.stringify(suggestion.mapping, null, 2);
          bindingOutput.textContent = JSON.stringify(suggestion, null, 2);
          bindingStatus.textContent = `自动匹配 ${suggestion.matched_features.length}/${suggestion.model_features.length} 个特征；未匹配必需字段 ${suggestion.unmatched_required_features.join(', ') || '无'}。系统只按字段名精确匹配，不猜测语义。`;
        } else if (action === 'create-binding') {
          const selected = host.querySelector('[data-mh-bind-model]').value;
          const split = selected.lastIndexOf('@');
          if (split < 1) throw new Error('请先选择模型版本');
          const model = selected.slice(0, split), version = selected.slice(split + 1);
          const source_view_id = host.querySelector('[data-mh-bind-source]').value;
          if (!source_view_id) throw new Error('请先选择可用 TaskView');
          const mapping = JSON.parse(host.querySelector('[data-mh-bind-mapping]').value);
          const result = await api('/bindings', post({model_id:model,version,source_view_id,mapping}));
          bindingStatus.textContent = `数据绑定已创建：${result.binding_id} · 来源 ${result.source_ref}`;
          await refreshBindings();
        } else if (action === 'preview-binding') {
          const result = await api(`/bindings/${enc(button.dataset.binding)}/preview?limit=10`, post({}));
          bindingOutput.textContent = JSON.stringify(result, null, 2);
          bindingStatus.textContent = '输入预览完成。actual 标签仅保留在平台血缘中，不会进入模型输入。';
        } else if (action === 'submit-binding') {
          bindingStatus.textContent = '正在按模型最大批量分块并提交 CPU 推理任务…';
          const result = await api(`/bindings/${enc(button.dataset.binding)}/jobs`, post({parameters:{}}));
          bindingOutput.textContent = JSON.stringify(result, null, 2);
          bindingStatus.textContent = `已提交批量推理：${result.binding_run_id} · ${result.total_rows} 行 · ${result.chunk_count} 个批次`;
          await refreshBindingRuns(); await refreshJobs();
        } else if (action === 'refresh-binding-run') {
          const result = await api(`/binding-runs/${enc(button.dataset.bindingRun)}`);
          bindingOutput.textContent = JSON.stringify(result, null, 2);
          bindingStatus.textContent = result.status === 'succeeded' ? '批量推理完成。请在上方“项目预测结果与分析报告”中刷新结果目录并选择 Model Hub 批次。' : `批量推理状态：${result.status}`;
          await refreshBindingRuns();
        } else if (action === 'cancel-binding-run') {
          const result = await api(`/binding-runs/${enc(button.dataset.bindingRun)}/cancel`, post({}));
          bindingOutput.textContent = JSON.stringify(result, null, 2);
          bindingStatus.textContent = `批量任务取消请求已处理：${result.status}。已运行的推理块不会被强制终止。`;
          await refreshBindingRuns(); await refreshJobs();
        } else if (action === 'retry-binding-run') {
          const result = await api(`/binding-runs/${enc(button.dataset.bindingRun)}/retry`, post({}));
          bindingOutput.textContent = JSON.stringify(result, null, 2);
          bindingStatus.textContent = `已重新提交未完成分块：${result.binding_run_id}`;
          await refreshBindingRuns(); await refreshJobs();
        } else if (action === 'build') {
          const {model,version}=button.dataset;
          const result=await api(`/models/${enc(model)}/versions/${enc(version)}/build`,post({}));
          context.toast?.(`运行环境已就绪：${result.provider}`);
          button.textContent='运行环境已就绪'; button.disabled=true;
          await refreshRuns();
        } else if (action === 'predict' || action === 'queue-predict') {
          if (!inferenceTarget) throw new Error('请先选择模型版本');
          const input=JSON.parse(host.querySelector('[data-mh-input]').value);
          const output=host.querySelector('[data-mh-output]'); output.textContent=action==='predict'?'正在执行同步推理…':'正在提交后台推理任务…';
          const device=host.querySelector('[data-mh-device]').value;
          const path=`/models/${enc(inferenceTarget.model)}/versions/${enc(inferenceTarget.version)}`;
          const result=action==='predict'?await api(path+'/predict',post({input,device})):await api(path+'/jobs',post({input,device}));
          output.textContent=JSON.stringify(result,null,2);
          await refreshRuns();
          await refreshJobs();
          await refreshInstances();
        } else if (action === 'cancel-job') {
          const result=await api(`/jobs/${enc(button.dataset.job)}/cancel`,post({}));
          context.toast?.(`任务状态：${result.status}`);
          await refreshJobs();
        }
      } catch (error) {
        const output=host.querySelector('[data-mh-output]');
        if (['auto-map','create-binding','preview-binding','submit-binding','refresh-binding-run','cancel-binding-run','retry-binding-run'].includes(action)) {
          bindingStatus.textContent = `数据绑定操作失败：${error.message||error}`;
          bindingOutput.textContent = String(error.message||error);
        } else if (action==='predict' && output) output.textContent=`推理失败：${error.message||error}`;
        else context.toast?.(error.message||String(error));
      } finally { busy=false; button.disabled=false; }
    });

    try { await refreshModels(); await refreshRuns(); await refreshJobs(); await refreshInstances(); await refreshBindingSources(); await refreshBindings(); await refreshBindingRuns(); }
    catch (error) { modelsHost.textContent=`模型中心读取失败：${error.message||error}`; }
  }

  window.TimePilotModelHub = {mount};
})();
