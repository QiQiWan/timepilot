"""v0.42.23 large numeric regression, checkpoint replay and disk relation audit."""
from datetime import timedelta
import json
import os
from pathlib import Path
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.data_foundation import partitioned_views as pv,partition_jobs as jobs,partition_training as pt
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import FoundationError,DatasetBundleInput,RelationRule,AssetBinding
from test_release_v04222 import make_queue
from test_release_v04220 import build_scale
from generate_scale_data import START,stable_row


def test_streamed_training_http_freeze_and_corruption(tmp_path):
    f,spec=build_scale(tmp_path,20001);spec=spec.model_copy(update={'training_cutoff':stable_row(20000)['label_mature_at']})
    q=pv.PartitionedViewInput(specification=spec,partition_rows=5000);d=pv.create(f,'factory',q);aid=d['partitioned_view_id']
    d2=pv.create(f,'factory',q.model_copy(update={'partition_rows':6000}))
    req=pt.PartitionTrainRequest(manifest_sha256=d['manifest_sha256'],features=['temperature_x','load_x'],train_before=(START+timedelta(minutes=12000)).isoformat(),final_from=(START+timedelta(minutes=16000)).isoformat(),confirm=True)
    app=FastAPI();app.include_router(create_data_foundation_router(f));c=TestClient(app);root='/api/v1/projects/factory/data-foundation';queue=pt.PartitionTraining(f)
    payload=req.model_dump(mode='json');r=c.post(root+'/partitioned-task-views/'+aid+'/training',json=payload);assert r.status_code==202,r.text
    jid=r.json()['job_id'];url=root+'/partition-training/'+jid
    assert c.get(url.replace('/factory/','/other/')).status_code==404
    assert c.post(root+'/partitioned-task-views/'+d2['partitioned_view_id']+'/training',json={**payload,'manifest_sha256':d2['manifest_sha256']}).json()['job_id']==jid
    assert c.post(root+'/partitioned-task-views/'+aid+'/training',json={**payload,'alphas':[0.2]}).status_code==422
    assert c.post(url+'/final',json={'development_sha256':'0'*64,'confirm':True}).status_code==422
    assert queue.work_once();state=c.get(url).json();assert state['status']=='development_ready',state
    assert state['development']['membership']=={'train':11881,'validation':3881,'final':4001,'embargo_train':119,'embargo_validation':119}
    assert state['development']['final_labels_scored'] is False and 'result' not in state
    assert len(state['development']['candidates'])==3 and not queue.work_once()
    confirmation={'development_sha256':state['development_sha256'],'confirm':True};assert c.post(url+'/final',json=confirmation).status_code==202
    assert c.post(url+'/final',json=confirmation).json()['status']=='final_queued'
    # Changed bytes must block final scoring. Retrying after exact restoration
    # is allowed only for the original frozen coefficients and membership.
    file=pv._root(f,'factory')/aid/'00004.csv';original=file.read_bytes();file.write_bytes(original+b'\n')
    assert queue.work_once();state=c.get(url).json();assert state['status']=='final_failed' and 'result' not in state
    file.write_bytes(original);assert c.post(url+'/retry').status_code==202;assert queue.work_once()
    state=c.get(url).json();assert state['status']=='completed' and state['result']['final']['rows']==4001
    assert state['result']['development_sha256']==confirmation['development_sha256']
    assert c.post(url+'/final',json=confirmation).json()==state and not queue.work_once()
    assert c.get(root+'/partition-training').json()['items'][0]['job_id']==jid
    indexed=c.get(root+'/task-index').json()['items'];assert any(x['task_id']==jid and x['kind']=='partition_training' and x['normalized_state']=='succeeded' for x in indexed)


def test_actual_checkpoint_reuses_completed_partitions(tmp_path,monkeypatch):
    import multiprocessing as mp
    if 'fork' not in mp.get_all_start_methods():pytest.skip('Process kill acceptance uses Linux fork')
    f,q,req=make_queue(tmp_path);jid=q.submit('factory',req)['job_id']
    def child():
        real=jobs.create
        def crash(*a,progress,**kw):
            def wrapped(phase,done,total):
                progress(phase,done,total)
                if phase=='compiling' and done==200:os._exit(74)
            return real(*a,progress=wrapped,**kw)
        jobs.create=crash;jobs.PartitionJobs(f).work_once()
    process=mp.get_context('fork').Process(target=child);process.start();process.join(20)
    if process.is_alive():process.kill();process.join();pytest.fail('Crash injection not reached')
    assert process.exitcode==74 and q.get('factory',jid)['status']=='running'
    folder=pv.checkpoint_root(f,'factory',jid);assert sorted(x.name for x in folder.iterdir())==['000000001','000000101']
    real=pv.compile_task_view;compiled=[]
    def spy(*a,**kw):
        rows=kw.get('rows',{}).get(req.specification.anchor_alias,[])
        if rows:compiled.append((rows[0][0],rows[-1][0]))
        return real(*a,**kw)
    monkeypatch.setattr(pv,'compile_task_view',spy)
    assert jobs.PartitionJobs(f).work_once();state=q.get('factory',jid);assert state['status']=='succeeded',state
    assert compiled==[(201,300),(301,310)] and not folder.exists()
    d=pv.get(f,'factory',state['result']['partitioned_view_id']);assert d['rows']==310
    assert not list(pv._root(f,'factory').glob('.staging-*'))
    # Independent synchronous recompile, different partition size; row-level values
    # and original lineage must match despite recovery and repacking.
    from test_release_v04221 import read_parts
    r=pv.create(f,'factory',req.model_copy(update={'partition_rows':157}))
    assert read_parts(f,'factory',d)==read_parts(f,'factory',r)


def test_corrupt_checkpoint_fails_closed(tmp_path,monkeypatch):
    f,q,req=make_queue(tmp_path);jid=q.submit('factory',req)['job_id'];real=jobs.create
    class Crash(BaseException):pass
    def crash(*a,progress,**kw):
        def wrapped(phase,done,total):
            progress(phase,done,total)
            if phase=='compiling' and done==100:raise Crash()
        return real(*a,progress=wrapped,**kw)
    monkeypatch.setattr(jobs,'create',crash)
    with pytest.raises(Crash):q.work_once()
    folder=pv.checkpoint_root(f,'factory',jid);(folder/'000000001'/'data.csv').write_text('tampered')
    monkeypatch.setattr(jobs,'create',real);assert q.work_once();state=q.get('factory',jid)
    assert state['status']=='failed' and 'checkpoint checksum' in state['error'] and not folder.exists()
    assert pv.list_assets(f,'factory')['total']==0
    q.retry('factory',jid);assert q.work_once() and q.get('factory',jid)['status']=='succeeded'


def test_relation_audit_exceeds_legacy_caps(tmp_path):
    # Two alias scans of the same reviewed synthetic panel deliberately exercise
    # exact high-multiplicity raw key counts, not temporal eligibility.
    n=300001;f,spec=build_scale(tmp_path,n);binding=f.bundle('factory',spec.bundle_id)['assets'][0]
    a=AssetBinding.model_validate(binding);b=a.model_copy(update={'alias':'right'});rel=RelationRule(name='event_counts',left_alias=a.alias,right_alias=b.alias,left_key='device_id',right_key='device_id',cardinality='one_to_many_event_count',temporal_join='lookback_event_count')
    request=DatasetBundleInput(name='Large structural audit',assets=[a,b],relations=[rel],confirm=True)
    d=f.preview_relation_quality('factory',request);r=d['relations'][0];q,m=divmod(n,64)
    assert d['checked_source_rows']==2*n and d['audit_backend']=='sqlite_disk_full_scan'
    assert r['matched_left_rows_by_key']==n and r['unmatched_left_rows_by_key']==0 and r['potential_raw_pairs']==m*(q+1)**2+(64-m)*q*q and r['max_right_rows_per_key']==q+1
    assert d['status']=='review_required' and d['writes_performed']==0
    assert f.create_bundle('factory',request)['status']=='frozen'


def test_known_linear_signal_and_exact_schema(tmp_path,monkeypatch):
    import csv,hashlib
    import numpy as np
    import test_release_v04220 as fixture_module
    from generate_scale_data import generate
    # Construct a different signed source with known linear target. No scoring
    # function or model is mocked; only the synthetic source values change.
    def signal(folder,n):
        result=generate(folder,n);path=folder/result['dataset'];temp=path.with_suffix('.new')
        with path.open(newline='') as inp,temp.open('w',newline='') as out:
            reader=csv.DictReader(inp);writer=csv.DictWriter(out,fieldnames=reader.fieldnames);writer.writeheader()
            for i,r in enumerate(reader):r['produced_units']=str(100+4*(i%47)+3*(i%31));writer.writerow(r)
        temp.replace(path);result['sha256']=hashlib.sha256(path.read_bytes()).hexdigest();return result
    monkeypatch.setattr(fixture_module,'generate',signal)
    f,spec=build_scale(tmp_path,21000);spec=spec.model_copy(update={'training_cutoff':stable_row(20999)['label_mature_at']})
    d=pv.create(f,'factory',pv.PartitionedViewInput(specification=spec,partition_rows=3333));req=pt.PartitionTrainRequest(manifest_sha256=d['manifest_sha256'],features=['temperature_x','load_x'],train_before=(START+timedelta(minutes=12600)).isoformat(),final_from=(START+timedelta(minutes=16800)).isoformat(),confirm=True)
    dev=pt.develop(f,'factory',d['partitioned_view_id'],req);end=pt.evaluate(f,'factory',d['partitioned_view_id'],req,dev)
    assert dev['winner']['model']['alpha']==0.0001
    np.testing.assert_allclose(dev['winner']['model']['coef'],[16.,24.],rtol=0.001)
    assert end['final']['r2']>0.99999 and end['final']['mae']<0.02 and end['mean_baseline']['mae']>20
    root=Path(__file__).resolve().parents[1]/'contracts/data_foundation'
    for name,cls in [('partition_train_request',pt.PartitionTrainRequest),('partition_train_final',pt.PartitionTrainFinal)]:assert json.loads((root/(name+'.schema.json')).read_text())==cls.model_json_schema()
