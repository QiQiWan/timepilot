"""Real Chromium -> local Uvicorn -> real FastAPI smoke; no API interception.

Covers navigation and live project/data-foundation loading. Training is checked
separately by accept_industrial_workflow_v0419; native BI remains gated.
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))


def main() -> int:
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--screenshot',type=Path)
    args=parser.parse_args()
    args.out.parent.mkdir(parents=True,exist_ok=True)
    from target_runtime_preflight import installed_browser
    from system_chrome import chrome_headless
    binary=installed_browser()
    try:
        import uvicorn
        import httpx
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        args.out.write_text(json.dumps({'status':'blocked','reason':'Missing Python package: '+str(exc)})+'\n')
        return 2
    if not binary:
        args.out.write_text(json.dumps({'status':'blocked','reason':'No installed system Chromium'})+'\n')
        return 2
    from timepilot.api import create_app
    with tempfile.TemporaryDirectory(prefix='tp-browser-backend-') as folder:
        app=create_app(home=Path(folder),embedded_worker=False)
        with socket.socket() as free:
            free.bind(('127.0.0.1',0));port=free.getsockname()[1]
        origin=f'http://127.0.0.1:{port}'
        server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,
                                            log_level='error',access_log=False))
        thread=threading.Thread(target=server.run,daemon=True)
        thread.start()
        try:
            for _ in range(150):
                try:
                    health=httpx.get(origin+'/api/v1/health',timeout=0.7)
                    if health.status_code==200:break
                except httpx.HTTPError:
                    pass
                time.sleep(.08)
            else:raise AssertionError('Real Uvicorn server could not start')
            assert health.json()['status']=='ok'
            response=httpx.post(origin+'/api/v1/projects',json={'name':'真实浏览器验收示例'},timeout=10)
            assert response.status_code==201,response.text
            pid=response.json()['id']
            with sync_playwright() as p:
                browser=p.chromium.launch(executable_path=binary,headless=chrome_headless(),
                    args=['--no-sandbox','--disable-dev-shm-usage'])
                page=browser.new_page(viewport={'width':1280,'height':900})
                errors=[]
                page.on('pageerror',lambda err:errors.append(str(err)))
                page.goto(origin+'/projects',wait_until='domcontentloaded',timeout=25000)
                page.wait_for_selector('nav[aria-label="主导航"]',timeout=25000)
                page.wait_for_function("document.getElementById('app').textContent.includes('真实浏览器验收示例')",timeout=25000)
                page.goto(origin+f'/projects/{pid}/data-foundation',wait_until='domcontentloaded',timeout=25000)
                page.wait_for_selector('#tp-df-asset',timeout=30000)
                step_count=page.locator('nav.tp-df-steps button').count()
                assert step_count==3,step_count
                assert page.locator('[data-stage-pane="1"]').is_visible()
                assert page.locator('[data-stage-pane="2"]').is_visible() is False
                assert page.locator('input[name="confirm"]').count()==0
                page.reload(wait_until='domcontentloaded')
                page.wait_for_selector('#tp-df-asset',timeout=30000)
                assert page.locator('[data-stage-pane="1"]').is_visible()
                if args.screenshot:
                    args.screenshot.parent.mkdir(parents=True,exist_ok=True)
                    page.screenshot(path=str(args.screenshot),full_page=True)
                assert errors == [],'Frontend JS exceptions: '+str(errors[:3])
                result={'status':'passed','scope':'real Chromium + Uvicorn + FastAPI; no mock API',
                        'checks':['health HTTP 200','project POST 201',
                                  'project list rendered real project',
                                  'data-foundation real project loads',
                                  'three stages visible in DOM','no auto confirmation',
                                  'page reload restores valid initial stage',
                                  'no uncaught browser JS exception'],
                        'browser_version':browser.version,'project_id':pid,
                        'native_bi_and_training_not_in_browser_scope':True}
                browser.close()
        except Exception as exc:
            description=type(exc).__name__+': '+str(exc)
            if 'ERR_BLOCKED_BY_ADMINISTRATOR' in description:
                result={'status':'blocked','reason':'Browser administrator blocks local HTTP navigation',
                        'scope':'Real Uvicorn and project HTTP passed; browser navigation blocked',
                        'browser_error':description[:500]}
                args.out.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
                return 2
            result={'status':'failed','reason':description}
            args.out.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
            raise
        finally:
            server.should_exit=True
            thread.join(timeout=15)
    args.out.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'status':result['status'],'checks':len(result['checks'])},ensure_ascii=False))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
