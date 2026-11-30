import csv
import io
import shutil
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.model_assets import ModelAssets
from timepilot.data_foundation.result_workbench import ResultSelection, page, report, export_csv, lineage, native_snapshot, native_page, native_arrow, summarize, collect
from timepilot.data_foundation.sequence_forecast import run
from timepilot.data_foundation.contracts import FoundationError, content_sha
from test_sequence_forecast import setup


def real_result(tmp_path,inference=False):
    f,q,s=setup(tmp_path,inference=inference)
    if not inference:q=q.model_copy(update={'models':['last_value','multioutput_ridge']})
    registry=ModelAssets(f);r=run(f,'a','actual','v1',q);rid=registry.save_result('a','sequence',r)
    return f,registry,r,ResultSelection(kind='sequence',reference=rid),s


def test_real_sequence_slice_report_export_lineage(tmp_path):
    f,m,r,q,s=real_result(tmp_path)
    first=page(m,'a',q,0,7);man=first['manifest'];assert man['rows']==24
    q=q.model_copy(update={'expected_slice_sha256':man['slice_sha256'],'expected_evidence_sha256':man['evidence_sha256']})
    later=page(m,'a',q,7,7);assert later['manifest']==man and later['groups']==first['groups']
    assert not {v['prediction_id'] for v in first['items']}&{v['prediction_id'] for v in later['items']}
    assert report(m,'a',q)['groups']==first['groups']
    assert all(sum(b['count'] for b in g['diagnostics']['bins'])==g['scored'] for g in first['groups'])
    for g in first['groups']:
        original=next(x for x in r['metrics'] if x['model']==g['model'] and x['horizon']==g['horizon'])
        for k,v in g['metrics'].items():assert v==pytest.approx(original[k])
    a,text=export_csv(m,'a',q);rows=list(csv.DictReader(io.StringIO(text)))
    assert a==man and len(rows)==24 and float(rows[0]['prediction'])==first['items'][0]['prediction']
    proof=lineage(m,'a',q,first['items'][0]['prediction_id']);assert proof['lineage']['prediction']['context']
    assert proof['lineage']['prediction']['prediction']==first['items'][0]['prediction']
    # Identity does not depend on extra display filters.
    narrow=q.model_copy(update={'entity':'000','model':'last_value','horizon':1,'expected_slice_sha256':None})
    filtered=page(m,'a',narrow);assert filtered['manifest']['rows']==2
    assert all(x['entity']=='000' and x['horizon']==1 for x in filtered['items'])
    assert filtered['items'][0]['prediction_id'] in {x['prediction_id'] for x in collect(m,'a',q)[1]}
    with pytest.raises(FoundationError,match='changed'):page(m,'a',q.model_copy(update={'entity':'001'}))
    with pytest.raises(KeyError):page(m,'b',q)
    s.files['actual'][0].write_text('tampered')
    with pytest.raises(FoundationError):report(m,'a',q)


def test_api_future_no_error_and_native_gate(tmp_path):
    f,m,r,q,_=real_result(tmp_path,True);a=FastAPI();a.include_router(create_data_foundation_router(f));c=TestClient(a)
    base='/api/v1/projects/a/data-foundation'
    directory=c.get(base+'/result-directory').json();assert directory['total']==1
    entry=directory['items'][0];assert entry['reference']==q.reference
    choices=c.get(base+'/result-options',params={k:entry[k] for k in ('kind','reference','version_ref')}).json()['choices']
    req=q.model_copy(update={'expected_evidence_sha256':choices[0]['evidence_sha256']}).model_dump(mode='json')
    res=c.post(base+'/result-slice',json=req);assert res.status_code==200,res.text;d=res.json();assert d['manifest']['rows']==6
    assert all(g['metrics'] is None and g['scored']==0 for g in d['groups'])
    req['expected_slice_sha256']=d['manifest']['slice_sha256']
    assert c.post(base+'/result-slice/report',json=req).json()['groups']==d['groups']
    md=c.post(base+'/result-slice/report-md',json=req);assert md.status_code==200 and req['expected_slice_sha256'] in md.text and '尚无真实值' in md.text
    out=c.post(base+'/result-slice/csv',json=req);assert out.headers['X-Result-Slice-SHA256']==req['expected_slice_sha256']
    assert c.post(base.replace('/a/','/b/')+'/result-slice',json=req).status_code==404
    import importlib.util
    if not all(importlib.util.find_spec(x) for x in ('pyarrow','duckdb')):
        blocked=c.post(base+'/result-slice/native',json=req);assert blocked.status_code==422 and 'blocked' in blocked.text


def test_classification_metrics_and_scope_separation():
    base=dict(scope='study_final',prediction_kind='positive_class_probability',model='forest',variant='all',unit=None,horizon=None)
    rs=[dict(base,actual=y,prediction=p) for y,p in [(0,.2),(1,.8),(1,.2),(0,.8)]]
    rs.append(dict(base,scope='future_inference',actual=None,prediction=.5))
    g,unscored=summarize(rs);assert g['metrics']['tp']==g['metrics']['fp']==g['metrics']['tn']==g['metrics']['fn']==1
    assert g['metrics']['average_precision']==pytest.approx(.5) and g['metrics']['brier']==pytest.approx(.34)
    assert 'mae' not in g['metrics'] and unscored['metrics'] is None
    assert sum(b['count'] for b in g['diagnostics']['bins'])==4 and g['diagnostics']['bins'][2]['positive_fraction']==.5
    zero=[dict(base,prediction_kind='numeric_forecast',actual=0.,prediction=2.)]
    assert summarize(zero)[0]['metrics']['wape'] is None


def test_real_native_parquet_parity(tmp_path):
    pytest.importorskip('pyarrow');pytest.importorskip('duckdb')
    f,m,r,q,_=real_result(tmp_path)
    first=page(m,'a',q,0,5);q=q.model_copy(update={'expected_slice_sha256':first['manifest']['slice_sha256']})
    receipt=native_snapshot(m,'a',q);assert receipt==native_snapshot(m,'a',q)
    native=native_page(m,'a',q,0,5);assert native['items']==first['items'] and native['groups']==first['groups']
    assert native['backend']=='pyarrow_parquet_duckdb' and native['native_aggregates_verified'] is True
    q=q.model_copy(update={'expected_evidence_sha256':first['manifest']['evidence_sha256']})
    import pyarrow as pa
    manifest,receipt2,stream=native_arrow(m,'a',q)
    assert manifest==first['manifest'] and receipt2==receipt
    assert pa.ipc.open_stream(stream).read_all().to_pylist()==[dict(_position=i,**r) for i,r in enumerate(collect(m,'a',q)[1])]
    file=next(tmp_path.glob('prediction_result_slices/*/*/predictions.parquet'));file.write_bytes(file.read_bytes()+b'tampered')
    with pytest.raises(FoundationError,match='checksum'):native_page(m,'a',q,0,5)
    with pytest.raises(FoundationError,match='checksum'):native_arrow(m,'a',q)


def test_browser_result_workbench(tmp_path):
    playwright=pytest.importorskip('playwright.sync_api');binary=shutil.which('chromium') or shutil.which('chromium-browser')
    if not binary:pytest.skip('System Chromium unavailable')
    from pathlib import Path
    f,m,r,q,_=real_result(tmp_path);a=FastAPI();a.include_router(create_data_foundation_router(f));c=TestClient(a);base='/api/v1/projects/a/data-foundation'
    def request(_,path,body=None):
        res=c.get(base+path) if body is None else c.post(base+path,json=body)
        assert res.is_success,res.text
        return res.json()
    with playwright.sync_playwright() as p:
        b=p.chromium.launch(executable_path=binary,headless=True,args=['--no-sandbox','--disable-dev-shm-usage'])
        try:
            tab=b.new_page();tab.set_content('<main id="rw"></main>');tab.expose_binding('request',request)
            tab.add_script_tag(content=(Path(__file__).resolve().parents[1]/'src/timepilot/static/result-workbench-ui.js').read_text())
            tab.evaluate("TimePilotResultWorkbench.mount(document.querySelector('#rw'),(path,body)=>request(path,body),()=>{})")
            tab.locator('summary').first.click();tab.locator('[data-rw=refresh]').click();tab.wait_for_function("document.querySelector('[data-rw-result]').options.length===2")
            tab.locator('[data-rw-result]').select_option('0');tab.locator('[data-rw=open]').click();tab.wait_for_function("document.querySelector('[data-rw-choice]').options.length===1")
            tab.locator('[data-rw=analyze]').click();tab.wait_for_function("document.querySelector('[data-rw-view]').textContent.includes('24 条预测位置')")
            tab.locator('[data-rw=next]').click();tab.wait_for_function("document.querySelector('[data-rw=prev]').disabled===false")
            tab.locator('[data-rw=lineage]').first.click();tab.wait_for_function("document.querySelector('[data-rw-evidence]').textContent.includes('context')")
            tab.locator('[data-rw=report]').click();tab.wait_for_function("document.querySelector('[data-rw-evidence]').textContent.includes('report_sha256')")
        finally:b.close()


def test_result_selection_schema_and_bound(tmp_path):
    from pathlib import Path
    import json
    p=Path(__file__).resolve().parents[1]/'contracts/data_foundation/result_selection.schema.json'
    assert json.loads(p.read_text())==ResultSelection.model_json_schema()
    f,m,_,q,_=real_result(tmp_path)
    from unittest.mock import patch
    with patch('timepilot.data_foundation.result_workbench.MAX_ROWS',10):
        with pytest.raises(FoundationError,match='exceeds'):collect(m,'a',q)


def test_arrow_endpoint_requires_pinned_evidence_and_existing_snapshot(tmp_path):
    f,m,_,q,_=real_result(tmp_path)
    a=FastAPI();a.include_router(create_data_foundation_router(f));c=TestClient(a)
    base='/api/v1/projects/a/data-foundation/result-slice'
    response=c.post(base+'/arrow',json=q.model_dump(mode='json'))
    assert response.status_code==422 and 'Pin result' in response.text
    d=c.post(base,json=q.model_dump(mode='json')).json()['manifest']
    pinned=q.model_copy(update={'expected_slice_sha256':d['slice_sha256'],'expected_evidence_sha256':d['evidence_sha256']})
    response=c.post(base+'/arrow',json=pinned.model_dump(mode='json'))
    assert response.status_code==422 and 'publish first' in response.text
    assert c.post(base.replace('/a/','/b/')+'/arrow',json=pinned.model_dump(mode='json')).status_code==404
    wrong=pinned.model_copy(update={'expected_slice_sha256':'0'*64})
    assert c.post(base+'/arrow',json=wrong.model_dump(mode='json')).status_code==422


def test_sequence_collection_verifies_once_and_matches_original_adapter(tmp_path):
    from unittest.mock import patch
    f,m,_,q,_=real_result(tmp_path)
    expected=m.rows('a','sequence',q.reference,limit=200)['items']
    with patch.object(m,'result',wraps=m.result) as read:
        _,rows=collect(m,'a',q)
        assert read.call_count==1
    from timepilot.data_foundation.model_assets import ROW_FIELDS
    assert [{k:r[k] for k in ROW_FIELDS} for r in rows]==expected
    with pytest.raises(FoundationError,match='changed'):
        collect(m,'a',q.model_copy(update={'expected_evidence_sha256':'0'*64}))


def test_browser_native_lifecycle_interface_contract(tmp_path):
    """Actual Chromium DOM, explicitly simulated native transport/module only."""
    playwright=pytest.importorskip('playwright.sync_api');binary=shutil.which('chromium') or shutil.which('chromium-browser')
    if not binary:pytest.skip('System Chromium unavailable')
    from pathlib import Path
    _,m,_,q,_=real_result(tmp_path)
    ordinary=page(m,'a',q,0,20)
    native={**ordinary,'backend':'pyarrow_parquet_duckdb','native_receipt_sha256':'a'*64}
    entry={'kind':'sequence','reference':q.reference,'version_ref':q.reference,'updated_at':'2026-01-01'}
    with playwright.sync_playwright() as p:
        browser=p.chromium.launch(executable_path=binary,headless=True,args=['--no-sandbox','--disable-dev-shm-usage'])
        try:
            tab=browser.new_page();tab.set_content('<main id="rw"></main>')
            static=Path(__file__).resolve().parents[1]/'src/timepilot/static'
            # Run the actual ownership loader; substitute only the external WASM module import.
            loader=(static/'perspective-loader.js').read_text()
            assert loader.count('import(ENTRY)')==1
            tab.add_script_tag(content=loader.replace('import(ENTRY)', 'Promise.resolve(window.__tpNativeFixture)'))
            tab.add_script_tag(content=(static/'result-workbench-ui.js').read_text())
            outcome=tab.evaluate('''async ({entry,native})=>{
                let mounts=0,releases=0,active=0,peak=0,aborts=0,started=false,delay=false;
                window.fetch=async(url)=>{if(url!=='/assets/native-bi/perspective-build.json')throw Error('unexpected fetch');return {ok:true,json:async()=>({files:{'perspective-entry.js':{sha256:'a'.repeat(64)}}})};};
                window.__tpNativeFixture={
                    mountPerspective:async(slot,bytes,options)=>{options.ownerCheck();if(bytes.byteLength!==1)throw Error('bad bytes');active++;peak=Math.max(peak,active);mounts++;slot.appendChild(document.createElement('perspective-viewer'));},
                    mountPerspectiveRemote:async()=>{throw Error('unexpected remote mount');},
                    mountFeatureComparison:async()=>{throw Error('unexpected comparison mount');},
                    disposePerspective:async()=>{if(active!==1)throw Error('unbalanced release');active--;releases++;}
                };
                const host=document.querySelector('#rw');
                const api=async(path)=>path.startsWith('/result-directory')?{items:[entry],total:1}:path.startsWith('/result-options')?{choices:[{variant:null,fold:null,evidence_sha256:native.manifest.evidence_sha256}]}:native;
                const arrow=async(selection,receipt,signal)=>{
                    if(selection.expected_slice_sha256!==native.manifest.slice_sha256||receipt!==native.native_receipt_sha256)throw Error('unpinned');
                    if(delay){started=true;await new Promise((resolve,reject)=>signal.addEventListener('abort',()=>{aborts++;reject(Error('aborted'));},{once:true}));}
                    return new Uint8Array([1]).buffer;
                };
                async function action(name){const target=host.querySelector('[data-rw="'+name+'"]');await host.onclick({target,preventDefault(){}});}
                async function configure(){TimePilotResultWorkbench.mount(host,api,()=>{},arrow);await action('refresh');host.querySelector('[data-rw-result]').value='0';await action('open');await action('analyze');}
                for(let i=0;i<30;i++){await configure();await action('native-bi');if(active!==1)throw Error('mount failed '+host.textContent);await TimePilotResultWorkbench.dispose();if(active!==0||host.querySelector('perspective-viewer'))throw Error('stale viewer');}
                await configure();delay=true;const loading=action('native-bi');while(!started)await new Promise(r=>setTimeout(r,0));await TimePilotResultWorkbench.dispose();await loading;
                return {mounts,releases,active,peak,aborts};
            }''', {'entry':entry,'native':native})
            assert outcome=={'mounts':30,'releases':30,'active':0,'peak':1,'aborts':1}
        finally:browser.close()
