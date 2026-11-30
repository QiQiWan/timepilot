"""Real application HTTP acceptance for internal pilot frozen model deployment.

Uses isolated temporary application storage, real CSV import, immutable semantic
source and actual model fits. Restarts Uvicorn on the same storage before batch
inference. No mocks or target-environment/native-BI acceptance claims.
"""
from __future__ import annotations
import argparse
from contextlib import contextmanager
import json
import math
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'));sys.path.insert(0,str(ROOT/'scripts'))
from accept_prediction_native import seed_project
from generate_industrial_cases_v0419 import iso

@contextmanager
def application(home):
    import httpx,uvicorn
    from timepilot.api import create_app
    app=create_app(home=home,embedded_worker=False)
    with socket.socket() as free:free.bind(('127.0.0.1',0));port=free.getsockname()[1]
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
            else:raise AssertionError('Server failed to start')
            yield client
    finally:
        server.should_exit=True;thread.join(timeout=15)
        if thread.is_alive():raise RuntimeError('Application shutdown failed')


def checked(response):
    assert response.status_code==200,f'{response.status_code}: {response.text[:500]}'
    return response.json()


def run():
    receipt={'format':'tp-model-deployment-gate-v1','scope':'actual HTTP, temporary synthetic project, internal pilot only','stages':{}}
    with tempfile.TemporaryDirectory(prefix='tp-deployment-') as d:
        root=Path(d);home=root/'home'
        with application(home) as c:
            pid,base,_,_,seed=seed_project(c,root/'fixture');aid=seed['asset_id'];vid=seed['version_id'];req=seed['request'];path=base+'/assets/'+aid+'/versions/'+vid
            receipt['stages']['source']={'rows':115,'initial_predictions':24,'source_sha256':seed['source_sha256']}
            def cfg(origin):return {**req,'mode':'future_inference','models':['multioutput_ridge'],'origins':[iso(origin)],'evaluation_as_of':None,'confirm_development_only':False}
            ids=[];vs=[]
            for origin in (50,55):
                fit=checked(c.post(path+'/freeze-ridge',json={'request':cfg(origin),'confirm':True}));mid=fit['model_id'];ids.append(mid)
                q={**cfg(origin),'mode':'development_backtest','origins':[iso(70),iso(75)],'evaluation_as_of':iso(110),'confirm_development_only':True}
                v=checked(c.post(base+'/model-assets/'+mid+'/validate',json={'prediction':{'asset_id':aid,'version_id':vid,'request':q},'max_mae':10.,'confirm_internal_evaluation':True}));assert v['state']=='validated',v
                actual=checked(c.get(base+'/model-results/'+v['validation']['result_id']))['document'];assert not actual['fits'] and len(actual['forecasts'])==6
                approved=checked(c.post(base+'/model-assets/'+mid+'/approve-pilot',json={'validation_sha256':v['validation']['validation_sha256'],'note':'Synthetic internal pilot acceptance','confirm_internal_pilot':True}));assert not approved['production_eligible'];vs.append(v['validation']['metrics'])
            slot=base+'/deployments/daily'
            def change(c,rev,mid):return checked(c.post(slot,json={'expected_revision':rev,'model_id':mid,'note':'Synthetic internal pilot version change','confirm_internal_pilot':True}))
            assert change(c,0,ids[0])['revision']==1
            assert change(c,1,ids[1])['revision']==2
            receipt['stages']['validation']={'fitted_models':2,'internal_validation_predictions':12,'metrics':vs,'active_revision':2}
        # Actual application restart on the same disk, no reinitialization of data.
        with application(home) as c:
            current=checked(c.get(slot));assert current['revision']==2 and current['active']['model_id']==ids[1]
            requests=[{'asset_id':aid,'version_id':vid,'request':cfg(i)} for i in (90,91)]
            batch=checked(c.post(slot+'/predict',json={'expected_revision':2,'requests':requests}));assert batch['predictions']==6
            rid=batch['result_ids'][0];before=checked(c.get(base+'/model-results/'+rid));assert before['document']['fits']==[] and all('actual' not in p for p in before['document']['forecasts'])
            early=checked(c.post(slot+'/monitor',json={'result_id':rid,'version_id':vid,'semantic_sha256':req['semantic_sha256'],'as_of':iso(94)}));assert sum(m['matched'] for m in early['metrics'])==0
            mature=checked(c.post(slot+'/monitor',json={'result_id':rid,'version_id':vid,'semantic_sha256':req['semantic_sha256'],'as_of':iso(110)}));assert sum(m['matched'] for m in mature['metrics'])==3
            for m in mature['metrics']:
                errors=[abs(v['prediction']-v['actual']) for v in mature['items'] if v['horizon']==m['horizon']];assert math.isclose(m['mae'],sum(errors)/len(errors),abs_tol=1e-9)
            assert checked(c.get(slot+'/batches/'+batch['batch_sha256']))==batch
            assert checked(c.get(slot+'/monitor/'+mature['monitor_sha256']))==mature
            assert checked(c.get(base+'/model-results/'+rid))==before
            assert change(c,2,ids[0])['active']['model_id']==ids[0]
            assert c.post(slot+'/predict',json={'expected_revision':2,'requests':requests}).status_code==422
            assert change(c,3,None)['active'] is None
            assert checked(c.get(slot+'/receipts'))['total']==3
            assert checked(c.get(base+'/model-results/'+rid))==before
            receipt['stages']['deployment']={'restarted_application':True,'batch_predictions':6,'batch_sha256':batch['batch_sha256'],'initial_matched':0,'mature_matched':3,'metrics':mature['metrics'],'final_revision':4,'historical_result_unchanged':True}
    receipt['status']='passed';return receipt


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--out',required=True,type=Path);a=p.parse_args()
    try:r=run()
    except Exception as exc:r={'format':'tp-model-deployment-gate-v1','status':'failed','reason':type(exc).__name__+': '+str(exc)[:1200]}
    a.out.parent.mkdir(parents=True,exist_ok=True);a.out.write_text(json.dumps(r,ensure_ascii=False,indent=2)+'\n',encoding='utf-8');print(r['status']);return 0 if r['status']=='passed' else 1
if __name__=='__main__':raise SystemExit(main())
