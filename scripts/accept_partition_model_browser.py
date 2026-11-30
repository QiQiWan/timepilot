"""Real HTTP + system browser acceptance of the focused partition evaluation workbench."""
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
from test_release_v04224 import fixture
from timepilot.data_foundation.partition_training import PartitionTraining, PartitionTrainFinal
from timepilot.data_foundation.api import create_data_foundation_router
from target_runtime_preflight import installed_browser
from accept_partition_browser import HTML, ROOT


def run():
    executable=installed_browser()
    if not executable:return {'status':'blocked','reason':'System browser unavailable'}
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:return {'status':'blocked','reason':str(exc)}
    with tempfile.TemporaryDirectory() as folder:
        f,d,aid,req=fixture(Path(folder));q=PartitionTraining(f);jid=q.submit('factory',aid,req)['job_id']
        assert q.work_once();dev=q.get('factory',jid)
        q.confirm_final('factory',jid,PartitionTrainFinal(development_sha256=dev['development_sha256'],confirm=True))
        assert q.work_once();state=q.get('factory',jid);assert state['status']=='completed',state
        sha=state['result']['prediction_asset']['manifest_sha256'];app=FastAPI();app.include_router(create_data_foundation_router(f))
        @app.get('/')
        def index():return HTMLResponse(HTML)
        @app.get('/data-foundation-ui.js')
        def ui():return FileResponse(ROOT/'src/timepilot/static/data-foundation-ui.js',media_type='text/javascript')
        with socket.socket() as listener:
            listener.bind(('127.0.0.1',0));listener.listen();port=listener.getsockname()[1]
            server=uvicorn.Server(uvicorn.Config(app,log_level='error'));worker=threading.Thread(target=server.run,kwargs={'sockets':[listener]},daemon=True);worker.start();steps=[];errors=[]
            try:
                for _ in range(100):
                    if server.started:break
                    time.sleep(.05)
                with sync_playwright() as pw:
                    browser=pw.chromium.launch(executable_path=executable,headless=True,args=['--no-sandbox','--disable-dev-shm-usage']);page=browser.new_page(accept_downloads=True);page.set_default_timeout(8000);page.on('pageerror',lambda e:errors.append(str(e)))
                    page.goto(f'http://127.0.0.1:{port}/?partition_job_id={jid}&partition_result_sha={sha}',wait_until='domcontentloaded')
                    steps.append('http_navigation');page.get_by_text('匹配 4200 行',exact=False).wait_for();steps.append('full_result_loaded')
                    page.locator('[data-df=partition-result-lineage]').first.click();page.locator('#tp-df-partition-lineage').filter(has_text='sample_id').wait_for();steps.append('sample_evidence')
                    page.locator('[data-df=partition-result-page]').last.click();page.get_by_text('51–100 / 4200').wait_for();steps.append('pagination')
                    with page.expect_download() as download:page.get_by_role('link',name='下载冻结数值模型 JSON').click()
                    assert json.loads(download.value.path().read_text());steps.append('model_download');browser.close()
                assert not errors,errors
                return {'status':'passed','steps':steps,'page_errors':errors,'scope':'focused partition result page, synthetic source, real HTTP; not native BI'}
            except Exception as exc:return {'status':'blocked' if 'ERR_BLOCKED_BY_ADMINISTRATOR' in str(exc) else 'failed','steps':steps,'page_errors':errors,'reason':str(exc)}
            finally:server.should_exit=True;worker.join(timeout=5)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--out',type=Path,required=True);a=p.parse_args();result=run();a.out.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n');print(json.dumps(result,ensure_ascii=False));raise SystemExit({'passed':0,'blocked':2,'failed':1}[result['status']])
