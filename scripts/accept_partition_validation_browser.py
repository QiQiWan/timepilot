"""Actual advanced training controls with installed Chrome and HTTP routes."""
from __future__ import annotations
import argparse,json,socket,tempfile,threading,time
from pathlib import Path
from datetime import timedelta
from fastapi import FastAPI
from fastapi.responses import HTMLResponse,FileResponse
import uvicorn
from test_release_v04224 import fixture
from generate_scale_data import START
from timepilot.data_foundation.partition_training import PartitionTraining
from timepilot.data_foundation.api import create_data_foundation_router
from target_runtime_preflight import installed_browser
from accept_partition_browser import HTML,ROOT


def run():
    executable=installed_browser()
    if not executable:return {'status':'blocked','reason':'System browser unavailable','steps':[]}
    try:from playwright.sync_api import sync_playwright
    except ImportError as e:return {'status':'blocked','reason':str(e),'steps':[]}
    with tempfile.TemporaryDirectory() as directory:
        f,d,aid,req=fixture(Path(directory));q=PartitionTraining(f);app=FastAPI();app.include_router(create_data_foundation_router(f));steps=[];errors=[]
        @app.get('/')
        def index():return HTMLResponse(HTML)
        @app.get('/data-foundation-ui.js')
        def ui():return FileResponse(ROOT/'src/timepilot/static/data-foundation-ui.js',media_type='text/javascript')
        @app.get('/api/v1/projects/factory/data-catalog')
        def assets():return {'assets':[]}
        with socket.socket() as listener:
            listener.bind(('127.0.0.1',0));listener.listen();port=listener.getsockname()[1]
            server=uvicorn.Server(uvicorn.Config(app,log_level='error'));worker=threading.Thread(target=server.run,kwargs={'sockets':[listener]},daemon=True);worker.start()
            try:
                for _ in range(100):
                    if server.started:break
                    time.sleep(.05)
                with sync_playwright() as pw:
                    browser=pw.chromium.launch(executable_path=executable,headless=True,args=['--no-sandbox','--disable-dev-shm-usage']);page=browser.new_page();page.set_default_timeout(15000);page.on('pageerror',lambda e:errors.append(str(e)));page.on('dialog',lambda dialog:dialog.accept())
                    page.goto(f'http://127.0.0.1:{port}/',wait_until='domcontentloaded');steps.append('http_navigation')
                    page.locator('[data-df=workspace-area][data-area=large]').click();page.locator('[data-df=partition-refresh]').first.click();page.locator('[data-df=partition-inspect]').first.click()
                    form=page.locator('#tp-df-large-train-form');form.wait_for();steps.append('advanced_form_opened')
                    for field in req.features:form.locator(f'input[name="large-x"][value="{field}"]').check()
                    form.locator('[name="large-mode"]').select_option('auto');form.locator('[name="large-strategy"]').select_option('multi_strategy')
                    form.locator('[name="large-train-before"]').fill(req.train_before);form.locator('[name="large-final-from"]').fill(req.final_from)
                    form.locator('[name="large-rolling"]').fill('\n'.join((START+timedelta(minutes=n)).isoformat() for n in (4200,8400)))
                    form.locator('[name="large-holdout-entities"]').fill('M00\nM01\nM02\nM03')
                    form.locator('[data-df=partition-train-plan]').click();page.locator('#tp-df-large-plan').filter(has_text='4081/4081').wait_for();assert q.list('factory')['items']==[];steps.append('readonly_membership_preview')
                    form.locator('[data-df=partition-train-submit]').click();page.get_by_text('等待Worker',exact=False).first.wait_for();assert len(q.list('factory')['items'])==1
                    assert q.work_once();item=q.list('factory')['items'][0];assert item['status']=='development_ready',item;assert 'result' not in item
                    page.locator('[data-df=partition-train-refresh]').click();page.get_by_text('滚动时间评价（3折）',exact=True).wait_for();page.get_by_text('跨实体独立诊断',exact=True).wait_for();page.get_by_text('高级统计证据与特征消融',exact=True).wait_for();steps.append('rolling_and_entity_evidence_loaded')
                    page.locator('[data-df=partition-train-final]').click();page.get_by_text('最终评价排队',exact=False).first.wait_for();assert q.work_once();page.locator('[data-df=partition-train-refresh]').click();page.locator('[data-df=partition-result-open]').wait_for();steps.append('separate_final_confirmed');browser.close()
                assert not errors,errors
                return {'status':'passed','steps':steps,'page_errors':errors,'scope':'system Chromium and actual advanced partition HTTP routes; synthetic data only'}
            except Exception as exc:return {'status':'blocked' if 'ERR_BLOCKED_BY_ADMINISTRATOR' in str(exc) else 'failed','steps':steps,'page_errors':errors,'reason':str(exc),'scope':'advanced partition UI system browser'}
            finally:server.should_exit=True;worker.join(timeout=5)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--out',type=Path,required=True);a=p.parse_args();r=run();a.out.write_text(json.dumps(r,ensure_ascii=False,indent=2)+'\n');print(json.dumps(r,ensure_ascii=False));raise SystemExit({'passed':0,'blocked':2,'failed':1}[r['status']])
