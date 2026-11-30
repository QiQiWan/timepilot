"""Actual Chromium component and real FastAPI TestClient (no socket navigation).
Only the enclosing catalog list is provided by the fixture; all foundation
calls, including draft persistence and preview, execute real backend handlers.
"""
import json
import shutil
from pathlib import Path
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import WorkflowDraftInput
from test_feature_proposals_v0423 import fixture


def test_browser_recommendation_save_restore_and_compile(tmp_path):
    playwright=pytest.importorskip('playwright.sync_api')
    binary=shutil.which('chromium') or shutil.which('chromium-browser')
    if not binary:pytest.skip('System Chromium absent')
    service,req=fixture(tmp_path);pid='project-a';bundle=service.bundle(pid,req.bundle_id)
    reviewed=[{'binding':a,'label':a['alias']} for a in bundle['assets']]
    service.save_workflow_draft(pid,WorkflowDraftInput(reviewed=reviewed,relations=[{**r,'selected':True} for r in bundle['relations']],bundle_id=req.bundle_id,stage=2,task={'anchor_alias':'panel','anchor_id':'id','decision_at':'event','target_column':'y','training_cutoff':'2026-01-15T00:00:00Z','history_hours':240}))
    app=FastAPI();app.include_router(create_data_foundation_router(service));client=TestClient(app)
    requests=[]
    def dispatch(_source,url,opts):
        if url.endswith('/data-catalog'):
            return {'assets':[{'asset_id':a['asset_id'],'version_id':a['version_id'],'kind':'generic_table','name':a['alias']} for a in bundle['assets']]}
        body=json.loads(opts['body']) if opts.get('body') else None
        requests.append((url,body))
        r=client.request(opts.get('method','GET'),'/api/v1'+url,json=body)
        return r.json() if r.is_success else {'_http_error':str(r.status_code)+' '+r.text}
    with playwright.sync_playwright() as p:
        browser=p.chromium.launch(executable_path=binary,headless=True,args=['--no-sandbox','--disable-dev-shm-usage'])
        try:
            page=browser.new_page(viewport={'width':1280,'height':900});page.set_default_timeout(8000)
            page.expose_binding('backend',dispatch)
            page.set_content('<!doctype html><main id="root"></main>')
            source=Path(__file__).resolve().parents[1]/'src/timepilot/static/data-foundation-ui.js'
            page.add_script_tag(content=source.read_text())
            page.evaluate('''() => {const root=document.querySelector('#root');const api=window.TimePilotDataFoundation;root.addEventListener('click',e=>api.click(e));root.addEventListener('submit',e=>api.submit(e));root.addEventListener('change',e=>api.change(e));window.start=()=>api.render({root,req:async(url,opts={})=>{const result=await window.backend(url,opts);if(result._http_error)throw Error(result._http_error);return result;},toast(){}},'project-a');return window.start();}''')
            page.locator('button[data-df="recommend-features"]').click()
            page.wait_for_function("document.querySelector('.tp-df-feature-list').textContent.includes('amount') && document.querySelector('#root').textContent.includes('已采用后端合同候选')")
            doc=next(body for path,body in reversed(requests) if path.endswith('/feature-candidates'))
            assert doc['lookback_seconds']==864000
            from timepilot.data_foundation.feature_proposals import proposals,FeatureProposalInput
            candidates=proposals(service,pid,FeatureProposalInput.model_validate(doc))['candidates']
            indices=[i for i,x in enumerate(candidates) if x['rule']['column']=='amount' and x['rule']['operation'] in ('direct','history_mean')]
            assert len(indices)==2
            expected={candidates[i]['rule']['name'] for i in indices}
            for i in indices:page.locator(f'[data-df-x="{i}"]').check()
            page.locator('button[data-df="save-draft"]').click()
            page.wait_for_function("document.querySelector('#tp-df-message').textContent.includes('保存')")
            saved=service.get_workflow_draft(pid)['task'];assert set(saved['selected_candidate_names'])==expected
            page.evaluate('window.start()')
            assert page.locator('[data-df-x]:checked').count()==2
            for i in indices:assert page.locator(f'[data-df-x="{i}"]').is_checked()
            assert not page.locator('#tp-df-task input[name="confirm"]').is_checked()
            page.locator('#tp-df-task input[name="confirm"]').check()
            page.locator('#tp-df-task button[value="preview"]').click()
            page.wait_for_function("document.querySelector('#tp-df-message').textContent.includes('6 个样本')")
            body=next(body for path,body in reversed(requests) if path.endswith('/task-views/preview'))
            assert {r['name'] for r in body['features']}==expected
            assert all('label' not in rule for rule in body['features'])
            assert service.get_workflow_draft(pid)['task']['confirmed'] is False
        finally:browser.close()
