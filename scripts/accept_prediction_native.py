"""Prediction result release gate: real project upload -> model -> native BI.

No installation, route interception, mock database, external download or
policy bypass. Run in the target environment with a built native bundle.
Always retain independently completed stages even if another gate is blocked.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / 'scripts'))


def seed_project(client, fixture):
    """Real public HTTP routes and immutable legacy-series source; no test adapter."""
    from generate_industrial_cases_v0419 import generate, iso
    from timepilot.data_assets import asset_id_for
    from timepilot.smart_import import CSV_COLUMNS
    from timepilot.data_foundation.contracts import AssetSemantic, FieldRule
    from timepilot.data_foundation.sequence_forecast import SequenceRequest

    def checked(response, code=200):
        if response.status_code != code:
            raise AssertionError(f'HTTP {response.status_code} != {code}: {response.text[:500]}')
        return response.json()

    generate(fixture)
    file = fixture / 'legacy_reported_series.csv'
    pid = checked(client.post('/api/v1/projects', json={'name': 'Prediction native acceptance'}), 201)['id']
    other = checked(client.post('/api/v1/projects', json={'name': 'Unrelated test project'}), 201)['id']
    project = '/api/v1/projects/' + pid
    upload = checked(client.post(project + '/imports', files=[('files', (file.name, file.read_bytes(), 'text/csv'))]), 201)
    iid = upload['import_id']
    candidates = checked(client.get(project + '/imports/' + iid))['candidates']
    assert len(candidates) == 1 and candidates[0]['kind'] == 'ordinary_timeseries'
    raw = checked(client.post('/api/v1/smart-import/imports/' + iid + '/transform', json={
        'candidate_ids': [candidates[0]['candidate_id']],
        'field_mapping': {'series_id': 'device_id', 'timestamp': 'Time', 'target': 'produced_units',
                          'available_at': 'available_at', 'source_name': 'source_name'}}), 201)
    assert raw['counts']['output_rows'] == 115
    aid = asset_id_for(iid)
    vid = raw['version_id']
    checked(client.post(project + '/assets', json={'asset_id': aid, 'version_id': vid}), 201)
    source = 'series:' + aid
    base = project + '/data-foundation'
    asset = checked(client.get(base + '/assets/' + source + '/versions/' + vid + '/inspect'))
    assert asset['row_count'] == 115 and asset['source_sha256'] == raw['sha256']
    sem = AssetSemantic(asset_id=source, version_id=vid, shapes=['series'],
        grain='single reviewed daily output series', record_mode='actual', primary_key=['timestamp'],
        fields=[FieldRule(source_column=name, status='confirmed',
            physical_type='float' if name == 'target' else 'string',
            semantic_type='label' if name == 'target' else 'identifier' if name in ('series_id','entity_id')
                else 'time' if name in ('timestamp','available_at') else 'measurement',
            availability_role='postfact' if name == 'target' else 'unspecified') for name in CSV_COLUMNS],
        event_time='timestamp', known_at='available_at', label_mature_at='available_at',
        time_zone='UTC', availability='known_time', confirmed=True,
        review_note='Synthetic single series; target becomes available two days after observation')
    reviewed = checked(client.post(base + '/semantics', json=sem.model_dump(mode='json')), 201)
    request = SequenceRequest(semantic_sha256=reviewed['semantic_sha256'], target='target',
        history_start_at=iso(0), origins=[iso(i) for i in (60,70,80,90)], step_seconds=86400,
        decision_delay_seconds=172800, context_steps=14, horizons=[3,5,7], seasonal_period=7,
        models=['last_value','multioutput_ridge'], mode='development_backtest',
        evaluation_as_of=iso(130), confirm_development_only=True)
    result = checked(client.post(base + '/assets/' + source + '/versions/' + vid + '/sequence-forecast?persist=true',
                                  json=request.model_dump(mode='json')))
    assert len(result['forecasts']) == 24 and len(result['metrics']) == 6
    selection = {'kind':'sequence','reference':result['result_sha256'],
                 'expected_evidence_sha256':result['result_sha256']}
    ordinary = checked(client.post(base + '/result-slice?limit=200',json=selection))
    selection['expected_slice_sha256'] = ordinary['manifest']['slice_sha256']
    assert ordinary['manifest']['rows'] == 24 and len(ordinary['items']) == 24
    for g in ordinary['groups']:
        original = next(r for r in result['metrics'] if r['model']==g['model'] and r['horizon']==g['horizon'])
        for name,value in g['metrics'].items():
            assert math.isclose(value,original[name],rel_tol=1e-10,abs_tol=1e-10)
    report = checked(client.post(base+'/result-slice/report',json=selection))
    assert report['groups'] == ordinary['groups']
    exported = client.post(base+'/result-slice/csv',json=selection)
    assert exported.status_code == 200
    assert len(list(csv.DictReader(io.StringIO(exported.text)))) == 24
    assert exported.headers['X-Result-Slice-SHA256'] == selection['expected_slice_sha256']
    proof = checked(client.post(base+'/result-slice/lineage/'+ordinary['items'][0]['prediction_id'],json=selection))
    assert proof['prediction']==ordinary['items'][0] and proof['lineage']['prediction']['context']
    assert client.post(base.replace('/'+pid+'/', '/'+other+'/')+'/result-slice',json=selection).status_code==404
    return pid, base, selection, ordinary, result


def native_gate(client,base,selection,ordinary):
    response=client.post(base+'/result-slice/native',json=selection)
    if response.status_code==422 and 'blocked' in response.text:
        return {'status':'blocked','reason':response.json()['detail']}
    response.raise_for_status();receipt=response.json()
    native=client.post(base+'/result-slice?native=true&limit=200',json=selection)
    native.raise_for_status();data=native.json()
    assert data['items']==ordinary['items'] and data['groups']==ordinary['groups']
    assert data['manifest']==ordinary['manifest'] and data['native_aggregates_verified'] is True
    arrow=client.post(base+'/result-slice/arrow',json=selection);arrow.raise_for_status()
    assert arrow.headers['X-Result-Slice-SHA256']==selection['expected_slice_sha256']
    assert arrow.headers['X-Native-Receipt-SHA256']==receipt['receipt_sha256']
    import pyarrow as pa
    table=pa.ipc.open_stream(arrow.content).read_all()
    assert table.to_pylist()==[dict(_position=i,**r) for i,r in enumerate(ordinary['items'])]
    return {'status':'passed','rows':table.num_rows,'slice_sha256':selection['expected_slice_sha256'],
            'receipt_sha256':receipt['receipt_sha256'],'arrow_sha256':hashlib.sha256(arrow.content).hexdigest()}


def browser_gate(origin,pid,native,switches):
    from target_runtime_preflight import installed_browser
    from system_chrome import chrome_headless
    binary=installed_browser()
    if not binary:return {'status':'blocked','reason':'Installed Chrome/Chromium not found'}
    try:from playwright.sync_api import sync_playwright
    except ImportError as exc:return {'status':'blocked','reason':str(exc)}
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=binary,headless=chrome_headless(),args=['--no-sandbox','--disable-dev-shm-usage'])
        page=browser.new_page(viewport={'width':1280,'height':900});errors=[];completed=0;heaps=[]
        page.on('pageerror',lambda exc:errors.append(str(exc)))
        try:
            page.goto(origin+'/projects/'+pid+'/models',wait_until='domcontentloaded',timeout=25000)
            def open_result():
                page.wait_for_selector('#tp-result-workbench',timeout=25000)
                box=page.locator('#tp-result-workbench')
                box.locator('summary').first.click();box.locator('[data-rw=refresh]').click()
                page.wait_for_function("document.querySelector('[data-rw-result]').options.length===2")
                box.locator('[data-rw-result]').select_option('0');box.locator('[data-rw=open]').click()
                page.wait_for_function("document.querySelector('[data-rw-choice]').options.length===1")
                box.locator('[data-rw=analyze]').click()
                page.wait_for_function("document.querySelector('[data-rw-view]').textContent.includes('24 条预测位置')")
                return box
            box=open_result()
            box.locator('[data-rw=next]').click();page.wait_for_function("document.querySelector('[data-rw=prev]').disabled===false")
            box.locator('[data-rw=lineage]').first.click();page.wait_for_function("document.querySelector('[data-rw-evidence]').textContent.includes('context')")
            box.locator('[data-rw=report]').click();page.wait_for_function("document.querySelector('[data-rw-evidence]').textContent.includes('report_sha256')")
            if native:
                box.locator('[data-rw=native-query]').click()
                page.wait_for_function("!document.querySelector('[data-rw=native-bi]').disabled")
                box.locator('[data-rw=native-bi]').click()
                page.wait_for_function("document.querySelector('[data-rw-status]').textContent==='本次操作完成。' && document.querySelectorAll('[data-rw-perspective] perspective-viewer').length===1",timeout=60000)
            for _ in range(switches):
                page.locator('nav[aria-label="项目导航"] a').filter(has_text='任务记录').click()
                page.wait_for_function("location.pathname.endsWith('/tasks') && !document.querySelector('#tp-result-workbench')")
                assert page.locator('perspective-viewer').count()==0
                page.locator('nav[aria-label="项目导航"] a').filter(has_text='模型与实验').click()
                box=open_result()
                if native:
                    box.locator('[data-rw=native-query]').click();page.wait_for_function("!document.querySelector('[data-rw=native-bi]').disabled")
                    box.locator('[data-rw=native-bi]').click()
                    page.wait_for_function("document.querySelector('[data-rw-status]').textContent==='本次操作完成。' && document.querySelectorAll('[data-rw-perspective] perspective-viewer').length===1",timeout=60000)
                    assert page.locator('link[data-perspective-css]').count()==1
                    assert page.locator('perspective-viewer').count()==1
                heaps.append(page.evaluate('performance.memory?.usedJSHeapSize ?? null'));completed+=1
            assert not errors,errors[:3]
            return {'status':'passed' if native and completed>=30 else 'partial','switches':completed,'native_viewer':native,
                    'heap_samples_bytes':heaps,'browser_version':browser.version,
                    'note':'DOM/viewer singleton and route transitions; heap samples alone do not prove absence of leaks'}
        except Exception as exc:
            text=str(exc)
            return {'status':'blocked' if 'ERR_BLOCKED_BY_ADMINISTRATOR' in text else 'failed',
                    'reason':text[:800],'switches':completed,'native_viewer':False,'browser_errors':errors[:5]}
        finally:browser.close()


def run(output,switches=30):
    from target_runtime_preflight import collect
    from physical_data_gate import run as physical
    import httpx
    import uvicorn
    from timepilot.api import create_app
    receipt={'schema_version':'tp-prediction-native-gate-v1','scope':'current machine; real app, synthetic fixture',
             'runtime':collect(),'stages':{}}
    stages=receipt['stages']
    with tempfile.TemporaryDirectory(prefix='tp-prediction-native-') as folder:
        root=Path(folder);file=root/'physical.csv'
        with file.open('w',encoding='utf-8',newline='') as out:
            writer=csv.writer(out);writer.writerow(['value']);writer.writerows([(i%101,) for i in range(20000)])
        try:stages['physical_20k']=physical(file,'value',require_bundle=True)
        except Exception as exc:stages['physical_20k']={'status':'failed','reason':str(exc)[:500]}
        app=create_app(home=root/'home',embedded_worker=False)
        with socket.socket() as free:
            free.bind(('127.0.0.1',0));port=free.getsockname()[1]
        origin=f'http://127.0.0.1:{port}'
        server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,log_level='error',access_log=False))
        thread=threading.Thread(target=server.run,daemon=True);thread.start()
        try:
            with httpx.Client(base_url=origin,timeout=60,trust_env=False) as client:
                for _ in range(150):
                    try:
                        if client.get('/api/v1/health',timeout=.7).status_code==200:break
                    except httpx.HTTPError:pass
                    time.sleep(.08)
                else:raise AssertionError('Uvicorn server did not start')
                pid,base,selection,ordinary,result=seed_project(client,root/'fixture')
                stages['real_project']={'status':'passed','source_rows':115,'predictions':24,'models':2,'origins':4,'fit_count':len(result['fits']),
                                        'slice_sha256':selection['expected_slice_sha256'],'metrics':ordinary['groups']}
                try:stages['native_result']=native_gate(client,base,selection,ordinary)
                except Exception as exc:stages['native_result']={'status':'failed','reason':str(exc)[:500]}
                try:stages['browser']=browser_gate(origin,pid,stages['native_result']['status']=='passed' and receipt['runtime']['checks']['signed_native_js_wasm']['status']=='passed',switches)
                except Exception as exc:stages['browser']={'status':'failed','reason':type(exc).__name__+': '+str(exc)[:500],'switches':0}
        except Exception as exc:stages['real_project']={'status':'failed','reason':type(exc).__name__+': '+str(exc)[:700]}
        finally:server.should_exit=True;thread.join(timeout=15)
    statuses=[receipt['runtime']['status'],*[s['status'] for s in stages.values()]]
    receipt['status']='failed' if 'failed' in statuses else 'passed' if len(stages)==4 and all(s=='passed' for s in statuses) else 'blocked'
    output.parent.mkdir(parents=True,exist_ok=True);output.write_text(json.dumps(receipt,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return receipt


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out',type=Path,required=True);parser.add_argument('--switches',type=int,default=30)
    args=parser.parse_args()
    if not 1<=args.switches<=30:parser.error('switches must be 1..30; full acceptance requires 30')
    try:result=run(args.out,args.switches)
    except Exception as exc:
        result={'schema_version':'tp-prediction-native-gate-v1','status':'failed','reason':type(exc).__name__+': '+str(exc)[:700]}
        args.out.parent.mkdir(parents=True,exist_ok=True);args.out.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'status':result['status'],'stages':{k:v['status'] for k,v in result.get('stages',{}).items()}},ensure_ascii=False))
    return {'passed':0,'blocked':2,'failed':1}[result['status']]


if __name__=='__main__':raise SystemExit(main())
