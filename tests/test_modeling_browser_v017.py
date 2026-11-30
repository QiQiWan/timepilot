"""Offline Chromium smoke test for the *current* modeling task-first drawer.

Runs the actual shipped UI and mock server API. Never installs a browser.
The legacy `recommend` button was removed when the UI became task-first;
this test follows the current chooser -> mapping -> preflight -> approval path.
"""
from pathlib import Path
import shutil
import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_modeling_drawer_browser_without_downloads():
    playwright = pytest.importorskip('playwright.sync_api')
    chrome = shutil.which('chromium') or shutil.which('google-chrome')
    if not chrome:
        pytest.skip('No existing Chrome/Chromium installed')
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, headless=True,
                                     args=['--no-sandbox', '--disable-dev-shm-usage'])
        try:
            page = browser.new_page()
            page.set_default_timeout(7000)
            page.on('dialog', lambda dialog: dialog.accept())
            page.set_content('<!doctype html><html><body><main id="app"></main></body></html>')
            page.add_script_tag(content=(ROOT / 'src/timepilot/static/modeling-ui.js').read_text(encoding='utf-8'))
            page.evaluate('''() => {
                window.calls=[];window.modelSpec=null;window.draftBody=null;
                window.ctx={toast:()=>{},req:async(path,opts={})=>{
                    const method=opts.method||'GET';window.calls.push([path,method]);
                    if(path.includes('/suggestions?'))return {profile:{source_rows:210,sample_rows:210,
                        fields:[{name:'设备编号'},{name:'采集时间'},{name:'温度(℃)'}],
                        recommendation:{time:'采集时间',entity:'设备编号',target:'温度(℃)',
                            frequency:{frequency:'h'}}},task_designer:{
                              tasks:[{id:'continuous_forecast',title:'设备温度趋势预测',
                                subtitle:'时序预测',explanation:'预测设备温度',runnable:true}],
                              role_candidates:[],suggested_features:[]}};
                    if(path.endsWith('/model-tasks') && method==='GET')return {items:[]};
                    if(path.endsWith('/model-tasks') && method==='POST'){
                        window.modelSpec=JSON.parse(opts.body);
                        return {task_id:'task1',revision:1,status:'review_required',spec:window.modelSpec};
                    }
                    if(path.endsWith('/model-tasks/task1/preflight'))return {ready:true,blockers:[]};
                    if(path.endsWith('/model-tasks/task1/temporal-link'))return {status:'linked'};
                    if(path.endsWith('/model-tasks/task1/approve'))return {
                        task_id:'task1',revision:2,status:'approved',spec:window.modelSpec};
                    if(path.endsWith('/model-tasks/task1/evidence'))return {status:'verified',validation_protocol:'rolling_origin'};
                    if(path.endsWith('/drafts') && method==='POST'){
                        window.draftBody=JSON.parse(opts.body);
                        return {...window.draftBody,draft_id:'11111111-1111-4111-8111-111111111111',
                            revision:1,status:'review_required'};
                    }
                    if(path.endsWith('/preflight'))return {ready:true,source_rows:210,
                        selected_rows:105,eligible_rows:105,series_count:1,feature_count:0,
                        evaluation:{validation_windows:3,test_horizon:3,primary_metric:'MAE'},
                        blockers:[],warnings:[]};
                    if(path.endsWith('/approve'))return {...window.draftBody,
                        draft_id:'11111111-1111-4111-8111-111111111111',revision:2,
                        status:'approved',preflight:{ready:true,source_rows:210,
                        selected_rows:105,eligible_rows:105,series_count:1,feature_count:0,
                        blockers:[],warnings:[]}};
                    throw new Error('Unexpected '+method+' '+path);
                }};
                document.addEventListener('click',e=>{
                    if(e.target.closest('[data-modeling]'))window.TimePilotModeling.click(e)
                });
                document.addEventListener('submit',e=>{
                    if(e.target.id==='tp-modeling-form')window.TimePilotModeling.submit(e)
                });
                document.addEventListener('change',e=>window.TimePilotModeling.change(e));
            }''')
            page.evaluate("TimePilotModeling.open({ctx:window.ctx,projectId:'aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa',assetId:'bbbbbbbb-bbbb-4bbb-bbbb-bbbbbbbbbbbb',versionId:'base'})")
            assert page.locator('[data-testid="model-task-selector"]').count() == 1
            page.locator('button[data-modeling="choose-task"][data-mode="continuous_forecast"]').click()
            form = page.locator('#tp-modeling-form')
            form.wait_for()
            assert form.locator('select[name="target"]').input_value() == '温度(℃)'
            assert form.locator('select[name="time"]').input_value() == '采集时间'
            assert form.locator('select[name="entity"]').input_value() == '设备编号'
            assert form.locator('select[name="frequency"]').input_value() == 'h'
            assert form.locator('input[name="target_unit"]').input_value() == '℃'
            form.locator('select[name="availability_policy"]').select_option('declared_lag')
            form.locator('input[name="publication_lag_days"]').fill('0')
            assert form.locator('input[name="confirm_scope"]').is_checked()
            form.locator('button[type="submit"]').click()
            page.locator('button[data-modeling="approve"]').wait_for()
            spec = page.evaluate('window.modelSpec')
            payload = page.evaluate('window.draftBody')
            assert spec['target']['column'] == '温度(℃)'
            assert spec['time']['event_time_column'] == '采集时间'
            assert spec['time']['publication_lag_days'] == 0
            assert payload['mapping']['availability_policy'] == 'declared_lag'
            assert payload['mapping']['target_unit'] == '℃'
            assert payload['plan']['task_family'] == 'equipment_state'
            assert payload['confirm_scope'] is True
            page.locator('button[data-modeling="approve"]').click()
            page.locator('button[data-modeling="start-unified"]').wait_for()
            assert page.locator('#tp-modeling-body').count() == 1
        finally:
            browser.close()
