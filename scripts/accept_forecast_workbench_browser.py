"""Real HTTP browser check of the prediction workbench and optional native trend."""
from pathlib import Path
import argparse,csv,io,json,socket,tempfile,threading,time
from datetime import datetime,timezone,timedelta
from fastapi import FastAPI
from fastapi.responses import HTMLResponse,FileResponse
from fastapi.staticfiles import StaticFiles
import uvicorn
from test_release_v04227 import fixture
from timepilot.data_foundation.partition_forecasts import PartitionForecasts,ForecastRequest
from timepilot.data_foundation.api import create_data_foundation_router
from target_runtime_preflight import installed_browser
from accept_partition_browser import HTML,ROOT

def run(native=False):
    browser_path=installed_browser()
    if not browser_path:return {'status':'blocked','reason':'System browser unavailable'}
    try:from playwright.sync_api import sync_playwright
    except ImportError as exc:return {'status':'blocked','reason':str(exc)}
    with tempfile.TemporaryDirectory() as tmp:
        f,c,root,payload,j,_,_=fixture(Path(tmp));q=PartitionForecasts(f);jid=q.submit('factory',ForecastRequest.model_validate(payload))['job_id'];assert q.work_once();d=q.manifest('factory',jid)
        app=FastAPI();app.include_router(create_data_foundation_router(f))
        app.mount('/assets',StaticFiles(directory=ROOT/'src/timepilot/static'),name='assets')
        page_html=HTML.replace('<script src="/data-foundation-ui.js"></script>','<script src="/assets/perspective-loader.js"></script><script src="/assets/result-workbench-ui.js"></script><script src="/data-foundation-ui.js"></script>')
        @app.get('/')
        def index():return HTMLResponse(page_html)
        @app.get('/data-foundation-ui.js')
        def ui():return FileResponse(ROOT/'src/timepilot/static/data-foundation-ui.js',media_type='text/javascript')
        @app.get('/api/v1/projects/factory/data-catalog')
        def assets():return {'assets':[]}
        with socket.socket() as listener:
            listener.bind(('127.0.0.1',0));listener.listen();port=listener.getsockname()[1];server=uvicorn.Server(uvicorn.Config(app,log_level='error'));worker=threading.Thread(target=server.run,kwargs={'sockets':[listener]},daemon=True);worker.start();steps=[];errors=[]
            try:
                for _ in range(100):
                    if server.started:break
                    time.sleep(.05)
                with sync_playwright() as pw:
                    browser=pw.chromium.launch(executable_path=browser_path,headless=True,args=['--no-sandbox','--disable-dev-shm-usage']);page=browser.new_page();page.set_default_timeout(10000);page.on('pageerror',lambda e:errors.append(str(e)));page.on('dialog',lambda x:x.accept());page.goto(f'http://127.0.0.1:{port}/?area=forecast&forecast_job_id={jid}&forecast_manifest_sha={d["manifest_sha256"]}',wait_until='domcontentloaded');steps.append('http_navigation')
                    page.get_by_text('数据接入配置（管理员本地采集）',exact=True).click()
                    page.locator('[name=forecast-capture-path]').fill('/tmp/reviewed-source')
                    page.locator('[name=forecast-capture-keys]').fill('id')
                    page.locator('[name=forecast-capture-mapping]').fill('id=source_id\nvalue=amount')
                    with page.expect_download() as download:
                        page.locator('[data-df=forecast-config-download]').click()
                    config=json.loads(Path(download.value.path()).read_text());assert config['primary_key']==['id'] and config['columns']=={'id':'source_id','value':'amount'};steps.append('source_config_download')
                    page.locator('[data-df=forecast-trend]').wait_for();page.locator('[data-df=forecast-trend]').click();page.get_by_text('匹配范围 401 条',exact=False).wait_for();steps.append('complete_trend')
                    # Submit real CSV through the actual UI, verify the server before and after approval.
                    sample=q.query('factory',jid)['items'][0];sid=sample['sample_id'];available=(datetime.fromisoformat(sample['target_at'])+timedelta(minutes=1)).isoformat();cutoff=datetime.now(timezone.utc).isoformat()
                    stream=io.StringIO();writer=csv.DictWriter(stream,fieldnames=['entity_id','target_at','actual','available_at','business_key','decision_at']);writer.writeheader();writer.writerow({'entity_id':sample['entity_id'],'target_at':sample['target_at'],'actual':sample['prediction']+2,'available_at':available,'business_key':sample['business_key'],'decision_at':sample['decision_at']})
                    page.get_by_text('按业务键回填（无需样本ID）',exact=True).click();page.locator('[name=forecast-business-file]').set_input_files({'name':'actuals.csv','mimeType':'text/csv','buffer':stream.getvalue().encode()});page.locator('[data-df=forecast-business-import]').click();page.get_by_text('已读取 1 条，请预检。',exact=True).wait_for();page.locator('[name=forecast-business-source]').fill('Synthetic browser outcome receipt');page.locator('[name=forecast-business-asof]').fill(cutoff);page.locator('[data-df=forecast-business-preview]').click();page.get_by_text('已匹配 1/1',exact=False).wait_for();assert q.query('factory',jid)['monitoring']['matched']==0
                    page.locator('[data-df=forecast-business-submit]').click();page.get_by_text('已回填 1，待回填 400',exact=False).wait_for();assert abs(q.query('factory',jid)['monitoring']['mae']-2)<1e-9;steps.append('business_actual_csv_preview_commit')
                    page.get_by_text('修订已登记的实际值',exact=True).click();page.locator('[name=forecast-revision-sample]').fill(sid);page.locator('[data-df=forecast-revision-load]').click();page.locator('[data-actual-revision-history]').get_by_text('r0',exact=False).wait_for()
                    page.locator('[name=forecast-revision-value]').fill(str(sample['prediction']+6));page.locator('[name=forecast-revision-known]').fill((datetime.fromisoformat(available)+timedelta(minutes=1)).isoformat());page.locator('[name=forecast-revision-asof]').fill(datetime.now(timezone.utc).isoformat());page.locator('[name=forecast-revision-source]').fill('Synthetic corrected receipt');page.locator('[name=forecast-revision-reason]').fill('Corrected supplier invoice after reconciliation');page.locator('[data-df=forecast-revision-submit]').click();page.get_by_text('已保存修订 r1',exact=False).wait_for();assert abs(q.query('factory',jid)['monitoring']['mae']-6)<1e-9;steps.append('actual_revision')
                    page.locator('[data-df=forecast-trend]').click();page.get_by_text('匹配范围 401 条',exact=False).wait_for()
                    if native:
                        for _ in range(3):
                            page.locator('[data-df=trend-native]').click();page.wait_for_function("document.querySelector('[data-df=trend-native]')?.disabled===false && document.querySelectorAll('[data-trend-perspective] perspective-viewer').length===1",timeout=60000)
                            config=page.locator('[data-trend-perspective] perspective-viewer').evaluate('async el=>await el.saveWorkspace()');assert config.get('panels');assert page.locator('link[data-perspective-css]').count()==1
                            page.locator('[data-df=trend-native-close]').click();page.wait_for_function("document.querySelectorAll('[data-trend-perspective] perspective-viewer').length===0")
                        steps.append('native_trend_three_open_close_cycles')
                    page.locator('[data-df=workspace-area][data-area=overview]').click();page.locator('#tp-df-task-index').get_by_text('冻结模型预测',exact=True).wait_for();steps.append('task_overview')
                    page.locator('[data-df=workspace-area][data-area=forecast]').click();page.locator('[data-df=forecast-trend]').wait_for();steps.append('repeat_navigation');browser.close()
                assert not errors,errors
                return {'status':'passed','steps':steps,'page_errors':errors,'scope':'synthetic source catalog and actual HTTP','native_trend_requested':native,'native_trend_passed':native and 'native_trend_three_open_close_cycles' in steps}
            except Exception as exc:return {'status':'blocked' if 'ERR_BLOCKED_BY_ADMINISTRATOR' in str(exc) else 'failed','steps':steps,'page_errors':errors,'reason':str(exc),'scope':'system browser workbench'}
            finally:server.should_exit=True;worker.join(timeout=5)
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--out',type=Path,required=True);p.add_argument('--native',action='store_true');a=p.parse_args();r=run(native=a.native);a.out.write_text(json.dumps(r,ensure_ascii=False,indent=2)+'\n');print(json.dumps(r,ensure_ascii=False));raise SystemExit({'passed':0,'blocked':2,'failed':1}[r['status']])
