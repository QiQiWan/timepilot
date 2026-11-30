"""Actual HTTP asset, immutable results, prepared inference and recovery tests."""
import csv
import hashlib
import io
import json
from datetime import timedelta
from pathlib import Path
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.data_foundation import partition_training as pt, partition_model_results as pm, prepared_partition_inference as pi
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import FoundationError
from timepilot.data_foundation.service import hash_file
from test_release_v04224 import fixture
from generate_scale_data import START,stable_row


def test_result_asset_http_and_replay(tmp_path,monkeypatch):
    f,d,aid,req=fixture(tmp_path);q=pt.PartitionTraining(f);jid=q.submit('factory',aid,req)['job_id'];app=FastAPI();app.include_router(create_data_foundation_router(f));c=TestClient(app);url='/api/v1/projects/factory/data-foundation/partition-training/'+jid+'/prediction-asset'
    assert c.get(url).status_code==422 and q.work_once();state=q.get('factory',jid);assert state['status']=='development_ready'
    assert c.get(url).status_code==422
    q.confirm_final('factory',jid,pt.PartitionTrainFinal(development_sha256=state['development_sha256'],confirm=True))
    real=pm.ResultWriter.finish
    class Crash(BaseException):pass
    def crash(self,result):real(self,result);raise Crash()
    monkeypatch.setattr(pm.ResultWriter,'finish',crash)
    with pytest.raises(Crash):q.work_once()
    assert q.get('factory',jid)['status']=='final_running' and c.get(url).status_code==422
    monkeypatch.setattr(pm.ResultWriter,'finish',real);assert q.work_once();state=q.get('factory',jid);assert state['status']=='completed',state
    assert c.get(url.replace('/factory/','/other/')).status_code==404
    m=c.get(url).json();assert m['rows']==4200 and m['manifest_sha256']==state['result']['prediction_asset']['manifest_sha256'];assert not m['production_eligible']
    model=c.get(url+'/model');assert hashlib.sha256(model.content).hexdigest()==m['model_sha256']
    report=c.get(url+'/report');assert hashlib.sha256(report.content).hexdigest()==m['report_sha256']
    rows=[]
    for p in m['parts']:
        data=c.get(url+'/parts/'+str(p['partition']));assert hashlib.sha256(data.content).hexdigest()==p['sha256'];rows.extend(csv.DictReader(io.StringIO(data.text)))
    assert len(rows)==4200 and [int(r['source_row']) for r in rows]==list(range(16801,21001))
    x=np.array([[float(stable_row(i)['temperature_c']),float(stable_row(i)['load_kw'])] for i in range(16800,21000)]);actual=np.array([float(stable_row(i)['produced_units']) for i in range(16800,21000)])
    np.testing.assert_allclose(pm.predict(model.json(),x),[float(r['prediction']) for r in rows],rtol=1e-12);np.testing.assert_allclose(actual,[float(r['actual']) for r in rows]);np.testing.assert_allclose([float(r['prediction'])-float(r['actual']) for r in rows],[float(r['residual']) for r in rows])
    allq=c.get(url+'/query').json();assert allq['summary']['rows']==4200 and allq['summary']['mae']==pytest.approx(state['result']['final']['mae']) and sum(b['rows'] for b in allq['histogram'])==4200
    link=c.get(url+'/lineage/'+rows[0]['sample_id']).json();assert link['sample_id']==rows[0]['sample_id'] and link['lineage']['sample_id']==rows[0]['sample_id'] and link['feature_manifest_sha256']==d['manifest_sha256']
    root='/api/v1/projects/factory/data-foundation';listing=c.get(root+'/result-directory').json();entry=next(r for r in listing['items'] if r['kind']=='partition_final');assert entry['reference']==jid and entry['version_ref']==m['manifest_sha256']
    options=c.get(root+'/result-options',params={'kind':'partition_final','reference':jid,'version_ref':m['manifest_sha256']}).json();assert options['reader']=='partition_prediction_asset' and options['choices'][0]['evidence_sha256']==m['manifest_sha256']
    entity=rows[0]['entity_id'];filtered=[r for r in rows if r['entity_id']==entity];query=c.get(url+'/query',params={'entity':entity,'group':'month','limit':10}).json();assert query['summary']['rows']==len(filtered) and query['summary']['mae']==pytest.approx(np.mean([abs(float(r['residual'])) for r in filtered]));assert len(query['items'])==10
    assert c.get(url+'/query',params={'entity':"' OR 1=1 --"}).json()['summary']['rows']==0
    assert c.get(url+'/query',params={'start':'2025-01-01','end':'2025-01-02'}).status_code==422
    assert c.get(url+'/query',params={'limit':201}).status_code==422
    assert c.get(url+'/query',params={'group_offset':50}).json()['groups'] and allq['total_groups']==64
    # Time filtering preserves inclusive start/exclusive end and exact totals.
    sub=c.get(url+'/query',params={'start':rows[10]['decision_at'],'end':rows[20]['decision_at']}).json();assert sub['summary']['rows']==10
    folder=pm._root(f,'factory')/jid;part=folder/f"{m['parts'][0]['partition']:05}.csv";raw=part.read_bytes();part.write_bytes(raw+b'\n')
    assert c.get(url).status_code==422 and c.get(url+'/parts/'+str(m['parts'][0]['partition'])).status_code==422
    part.write_bytes(raw);idx=folder/'index.sqlite';raw=idx.read_bytes();idx.write_bytes(raw+b'x');assert c.get(url+'/query').status_code==422;idx.write_bytes(raw)
    assert c.get(url).status_code==200 and not list(pm._root(f,'factory').glob('.staging-*'))
    # Prepared input uses downloaded frozen numeric model and no Y columns.
    inp=tmp_path/'prepared.csv';out=tmp_path/'pred';clock=(START+timedelta(days=40)).isoformat()
    def make(rows,known=clock,extra=False):
        with inp.open('w',newline='') as stream:
            w=csv.writer(stream);w.writerow([*pi.INPUT_META,*req.features,*(['target'] if extra else [])]);w.writerows([str(i),'M',clock,clock,known,18,5,*([9] if extra else [])] for i in rows)
    model_path=folder/'model.json';opts={'model_sha256':m['model_sha256'],'partition_rows':100}
    make(range(501));manifest=pi.run(model_path,inp,out,input_sha256=hash_file(inp),**opts);assert manifest['rows']==501 and len(manifest['parts'])==6
    for p in manifest['parts']:
        file=out/f"{p['partition']:05}.csv";assert hash_file(file)==p['sha256']
        with file.open(newline='') as stream:assert all(float(r['prediction'])==pytest.approx(pm.predict(model.json(),[[18,5]])[0]) for r in csv.DictReader(stream))
    for i,(members,known,extra) in enumerate([([0,0],clock,False),([0],(START+timedelta(days=41)).isoformat(),False),([0],clock,True)]):
        make(members,known,extra);bad=tmp_path/f'bad{i}'
        with pytest.raises(FoundationError):pi.run(model_path,inp,bad,input_sha256=hash_file(inp),**opts)
        assert not bad.exists()
    with pytest.raises(FoundationError):pi.run(model_path,inp,tmp_path/'wrong-hash',input_sha256='0'*64,**opts)
    # Old completed receipts still readable; absence of row artifacts does not reopen final.
    from timepilot.data_foundation.contracts import content_sha
    from timepilot.data_foundation.service import json_text
    legacy=dict(state['result']);legacy.pop('prediction_asset')
    with f.catalog._db() as db:db.execute('UPDATE df_partition_training SET result=?,result_sha256=? WHERE job_id=?',(json_text(legacy),content_sha(legacy),jid))
    assert q.get('factory',jid)['status']=='completed' and c.get(url).status_code==404 and not q.work_once()
