"""Optional real-Chromium DOM smoke for the v0.41.4 three-stage flow.

Requires separately installed playwright and an existing system Chromium.
Mocks project API responses; it is NOT a real backend/network/Perspective E2E run.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print('[BLOCKED] Python playwright package absent')
        return 2
    chromium = shutil.which('chromium') or shutil.which('chromium-browser')
    if not chromium:
        print('[BLOCKED] System Chromium absent; no download attempted')
        return 2
    src = (ROOT / 'src/timepilot/static/data-foundation-ui.js').read_text(encoding='utf-8')
    css = (ROOT / 'src/timepilot/static/data-foundation-ui.css').read_text(encoding='utf-8')
    mock = '''() => {
      const root=document.querySelector('#root');
      const ref=[{binding:{alias:'orders',asset_id:'orders',version_id:'v1',semantic_sha256:'a'.repeat(64)},label:'Factory',semantic:{
        fields:[{source_column:'id',physical_type:'string'},{source_column:'decision_at',physical_type:'datetime'},
        {source_column:'defect',physical_type:'integer'},{source_column:'load',physical_type:'float'}],
        primary_key:['id'],event_time:'decision_at',known_at:'known_at'}}];
      const request=async(url,opts={})=>{
        if(url.endsWith('/data-catalog'))return {assets:[{asset_id:'orders',version_id:'v1',kind:'generic_table',name:'Factory'}]};
        if(url.endsWith('/workflow-draft')&&opts.method==='POST')return {revision:3,status:'saved'};
        if(url.endsWith('/workflow-draft'))return {status:'restored',reviewed:ref,relations:[],revision:2,
          bundle_id:'b'.repeat(24),view_id:'c'.repeat(24),stage:3,model:null,
          task:{anchor_alias:'orders',anchor_id:'id',decision_at:'decision_at',target_column:'defect',
            training_cutoff:'2026-11-20T00:00:00Z',features:[],confirmed:true}};
        if(url.endsWith('/bundles/'+'b'.repeat(24)))return {bundle_id:'b'.repeat(24),assets:ref.map(x=>x.binding),relations:[]};
        if(url.endsWith('/task-views/'+'c'.repeat(24)))return {view_id:'c'.repeat(24),bundle_id:'b'.repeat(24),row_count:100};
        if(url.endsWith('/model-task/preview'))return {numeric_features:['load'],row_count:100,
          distinct_decision_times:50,target_distinct_count:2,target_values:['0','1'],
          recommendation:{task_kind:'tabular_classification',numeric_features:['load'],positive_values:['1'],
            negative_values:['0'],reason:'目标有两个观测类别',validation_kind:'temporal_holdout'}};
        if(url.includes('/model-task/evaluation?'))return {status:'verified', fold_count:1,
          paired_validation_rows:20,unique_sample_count:20,primary_metric:'average_precision',
          paired_loss_name:'brier_probability_loss',evaluation_sha256:'f'.repeat(64),source_sha256:'a'.repeat(64),
          fold_comparisons:[{fold:1,train_rows:80,validation_rows:20,
            primary_metric:{baseline:0.5,linear:0.65,forest:0.62},
            paired_loss:{linear:{mean_loss_improvement_vs_baseline:0.05},forest:{mean_loss_improvement_vs_baseline:0.02}}}],
          samples:{offset:0,limit:12,total:20,next_offset:12,items:[{sample_id:'d'.repeat(32),fold:1,
            actual:1,predictions:{baseline:0.5,linear:0.8,forest:0.7}}]}};
        if(url.includes('sample_id='))return {sample_lineage:{sample_id:'d'.repeat(32),
          source_rows:[{alias:'orders',source_row:1,relation:'anchor',source_sha256:'a'.repeat(64)}]}};
        if(url.endsWith('/model-task/latest'))return {model_task_id:'existing1',status:'approved',
          run:{run_id:'run1',state:'succeeded',effective_state:'succeeded',primary_metric:'average_precision',
            best_observed_model:'linear',summary:{baseline:{average_precision:0.5},
              linear:{average_precision:0.65},forest:{average_precision:0.62}}}};
        throw new Error('Unexpected request '+url);
      };
      root.addEventListener('click',e=>{window.TimePilotDataFoundation.click(e)});
      root.addEventListener('submit',e=>{window.TimePilotDataFoundation.submit(e)});
      window.tpSmoke={root,request};
      return window.TimePilotDataFoundation.render({root,req:request,toast(){}} ,'proj');
    }'''
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=chromium, headless=True,
                args=['--no-sandbox', '--disable-dev-shm-usage'])
            page = browser.new_page(viewport={'width': 1280, 'height': 900})
            page.set_content('<!doctype html><html lang="zh-CN"><body><main id="root"></main></body></html>')
            page.add_style_tag(content=css)
            page.add_script_tag(content=src)
            page.evaluate(mock)
            page.wait_for_selector('nav.tp-df-steps button')
            assert page.locator('nav.tp-df-steps button').count() == 3
            options=page.locator('#tp-df-model select[name="validation_kind"] option').all_text_contents()
            assert any('跨设备留出' in label for label in options)
            assert any('跨月份留出' in label for label in options)
            assert any('按时间前向留出' in label for label in options)
            assert page.locator('[data-stage-pane="3"]').is_visible()
            assert not page.locator('[data-stage-pane="1"]').is_visible()
            assert page.locator('input[name="confirm_target"]').is_checked() is False
            assert page.locator('input[name="confirm"]').is_checked() is False
            assert '0.6500' in page.locator('.tp-df-result').inner_text()
            assert page.locator('.tp-df-evaluation').is_visible()
            page.locator('button[data-df="go-step"][data-step="2"]').click()
            assert page.locator('[data-stage-pane="2"]').is_visible()
            assert not page.locator('[data-stage-pane="3"]').is_visible()
            assert page.locator('input[name="confirm"]').is_checked() is False
            page.locator('button[data-df="go-step"][data-step="3"]').click()
            assert page.locator('[data-stage-pane="3"]').is_visible()
            page.locator('button[data-df="refresh-model"]').click()
            assert '同折评价证据' in page.locator('#tp-df-message').inner_text()
            assert page.locator('input[name="confirm_target"]').is_checked() is False
            result={'status':'passed','browser':browser.version,'checks':14,
                    'scope':'real Linux Chromium DOM, mocked API; no native Perspective or real API E2E'}
            browser.close()
        print(json.dumps(result,ensure_ascii=False))
        return 0
    except Exception as exc:
        print('[FAILED] Chromium DOM smoke:', type(exc).__name__, str(exc))
        return 1


if __name__ == '__main__':
    sys.exit(main())
