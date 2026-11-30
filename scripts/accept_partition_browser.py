"""Exercise the production partition UI with system Chromium and real HTTP routes.

Only the project catalog/source connector are synthetic fixtures. No native BI
or complete application release claim. Requires Playwright and installed Chrome.
"""
from pathlib import Path
import argparse
import json
import socket
import tempfile
import threading
import time
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, FileResponse
import uvicorn
from test_release_v04220 import build_scale
from timepilot.data_foundation.partitioned_views import create, PartitionedViewInput
from timepilot.data_foundation.api import create_data_foundation_router
from playwright.sync_api import sync_playwright
from target_runtime_preflight import installed_browser

ROOT=Path(__file__).resolve().parents[1]
HTML='''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><div id="root"></div><script src="/data-foundation-ui.js"></script><script>
const root=document.querySelector('#root');const ctx={root,toast:console.log,req:async(path,opts={})=>{const r=await fetch('/api/v1'+path,opts);const d=await r.json();if(!r.ok)throw Error(d.detail||r.status);return d;}};
root.addEventListener('click',e=>{void TimePilotDataFoundation.click(e)});root.addEventListener('submit',e=>{void TimePilotDataFoundation.submit(e)});root.addEventListener('change',e=>{TimePilotDataFoundation.change(e)});
TimePilotDataFoundation.render(ctx,'factory');
</script></html>'''


def run():
    browser_path=installed_browser()
    if not browser_path:return {'status':'blocked','reason':'System browser unavailable'}
    with tempfile.TemporaryDirectory() as folder:
        f,spec=build_scale(Path(folder),310);d=create(f,'factory',PartitionedViewInput(specification=spec,partition_rows=100));aid=d['partitioned_view_id']
        app=FastAPI();app.include_router(create_data_foundation_router(f))
        @app.get('/')
        def index():return HTMLResponse(HTML)
        @app.get('/data-foundation-ui.js')
        def ui():return FileResponse(ROOT/'src/timepilot/static/data-foundation-ui.js',media_type='text/javascript')
        @app.get('/api/v1/projects/factory/data-catalog')
        def assets():return {'assets':[]}
        with socket.socket() as listener:
            listener.bind(('127.0.0.1',0));listener.listen();port=listener.getsockname()[1]
            server=uvicorn.Server(uvicorn.Config(app,log_level='error'));worker=threading.Thread(target=server.run,kwargs={'sockets':[listener]},daemon=True);worker.start()
            steps=[];errors=[]
            try:
                for _ in range(100):
                    if server.started:break
                    time.sleep(.05)
                with sync_playwright() as pw:
                    browser=pw.chromium.launch(executable_path=browser_path,headless=True,args=['--no-sandbox','--disable-dev-shm-usage']);page=browser.new_page(accept_downloads=True);page.set_default_timeout(8000);page.on('pageerror',lambda e:errors.append(str(e)));page.on('dialog',lambda d:d.accept());page.goto(f'http://127.0.0.1:{port}/',wait_until='domcontentloaded')
                    page.locator('[data-df=workspace-area][data-area=large]').click();page.locator('[data-df=partition-refresh]').first.click();page.locator('[data-df=partition-inspect]').wait_for();steps.append('catalog_loaded')
                    page.locator('[data-df=partition-inspect]').click();page.get_by_text('全量校验通过 · 310 行').wait_for();steps.append('full_integrity_verified')
                    with page.expect_download() as download:page.get_by_role('link',name='CSV',exact=True).first.click()
                    file=download.value.path();assert file.read_text().startswith('sample_id,');steps.append('actual_csv_download')
                    page.locator('[data-df=partition-lifecycle][data-action=archive]').click();page.locator('[data-df=partition-lifecycle][data-action=restore]').wait_for();steps.append('archived')
                    page.locator('[data-df=partition-lifecycle][data-action=restore]').click();page.locator('[data-df=partition-lifecycle][data-action=archive]').wait_for();steps.append('restored')
                    page.reload();page.locator('[data-df=workspace-area][data-area=large]').click();page.locator('[data-df=partition-refresh]').first.click();page.locator('[data-df=partition-inspect]').wait_for();steps.append('reload_persistence');browser.close()
                assert not errors,errors
                return {'status':'passed','steps':steps,'page_errors':errors,'scope':'system Chromium, actual HTTP partition routes, synthetic source connector; not native BI'}
            except Exception as exc:
                return {'status':'blocked' if 'ERR_BLOCKED_BY_ADMINISTRATOR' in str(exc) else 'failed','steps':steps,'page_errors':errors,'reason':str(exc),'scope':'system browser partition workflow'}
            finally:
                server.should_exit=True;worker.join(timeout=5)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--out',type=Path,required=True);a=p.parse_args();result=run();a.out.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n');print(json.dumps(result,ensure_ascii=False));raise SystemExit({'passed':0,'blocked':2,'failed':1}[result['status']])
