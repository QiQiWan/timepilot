"""Partition job durability, multi-source PIT, ownership and history gates."""
import json
import os
from pathlib import Path
from threading import Thread, Event
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.data_foundation import partitioned_views as pv, partition_jobs as jobs
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import FoundationError
from test_release_v04220 import build_scale
from test_release_v04221 import read_parts, csv_rows
from test_data_foundation_v0410 import Sources, fixture as dimension_fixture
from test_data_foundation_v0413 import mesh as advanced_fixture


@pytest.mark.parametrize('builder,source_name,feature,expected',[
    (dimension_fixture,'orders','repairs_last_week',[1,3,0]),
    (advanced_fixture,'samples','weather_forecast',['10','12',None,'14']),
])
def test_multi_source_across_partitions(tmp_path,monkeypatch,builder,source_name,feature,expected):
    add=Sources.add
    def expand(self,aid,rows,**kw):
        if aid==source_name:
            key='order_id' if aid=='orders' else 'id'
            rows=[{**row,key:f'{row[key]}_{i}'} for i in range(101) for row in rows]
        return add(self,aid,rows,**kw)
    monkeypatch.setattr(Sources,'add',expand)
    f,_,_,spec,*_=builder.__wrapped__(tmp_path)
    _,oracle=f._prepare('project-a',spec)
    # Independent checks use known fixture decisions, including late publications.
    assert [r[feature] for r in oracle['rows']]==expected*101
    for n in (100,211):
        d=pv.create(f,'project-a',pv.PartitionedViewInput(specification=spec,partition_rows=n))
        rows,links=read_parts(f,'project-a',d)
        assert d['identity']['format']=='partitioned-task-view-v3'
        assert rows==csv_rows(oracle['rows']) and links==oracle['lineage'] and d['issues']==oracle['issues']
        assert d['rows']==len(expected)*101 and len(d['partitions'])>1
        assert all(r['feature_available_at']<=r['decision_at'] for r in rows)
    # Every right-source hash is verified after publication as well.
    right=next(a for a in f.bundle('project-a',spec.bundle_id)['assets'] if a['alias']!=spec.anchor_alias)
    _,src,_=f.semantic('project-a',right['asset_id'],right['version_id'],right['semantic_sha256'])
    with src['path'].open('a') as fp:fp.write('\n')
    with pytest.raises(FoundationError):pv.get(f,'project-a',d['partitioned_view_id'])


def make_queue(tmp_path):
    f,spec=build_scale(tmp_path,310)
    q=jobs.PartitionJobs(f)
    return f,q,pv.PartitionedViewInput(specification=spec,partition_rows=100)


def test_http_queue_cancel_retry_and_history(tmp_path):
    f,q,req=make_queue(tmp_path)
    app=FastAPI();app.include_router(create_data_foundation_router(f,partition_jobs=q));c=TestClient(app)
    url='/api/v1/projects/factory/data-foundation/partition-jobs';payload=req.model_dump(mode='json')
    response=c.post(url,json=payload);assert response.status_code==202,response.text
    j=response.json();jid=j['job_id'];u=url+'/'+jid
    assert j['status']=='queued' and c.post(url,json=payload).json()['job_id']==jid
    assert c.get(u.replace('/factory/','/other/')).status_code==404
    assert c.get(url).json()['items'][0]['job_id']==jid
    assert c.post(u+'/cancel').json()['status']=='cancelled'
    assert not q.work_once()
    assert c.post(u+'/retry').json()['status']=='queued'
    assert q.work_once();d=c.get(u).json();assert d['status']=='succeeded',d
    assert d['done']==d['total']==310 and d['attempts']==1
    assert c.post(url,json=payload).json()['result']==d['result'] and not q.work_once()
    aid=d['result']['partitioned_view_id'];asset=url.replace('partition-jobs','partitioned-task-views')+'/'+aid
    assert c.get(asset+'/history').json()['history'][0]['revision']==0
    for revision,action in enumerate(('archive','restore','archive','restore')):
        assert c.post(asset+'/lifecycle',json={'action':action,'expected_revision':revision,'confirm':True}).status_code==200
    history=c.get(asset+'/history').json()['history']
    assert [x['revision'] for x in history]==list(range(5))
    assert [x['action'] for x in history]==['created','archive','restore','archive','restore']
    assert c.get(asset).status_code==200
    path=pv._root(f,'factory')/aid/'lifecycle.json';doc=json.loads(path.read_text());doc['history'][1]['action']='fake';path.write_text(json.dumps(doc))
    assert c.get(asset+'/history').status_code==422


def test_running_cancel_atomic_cleanup(tmp_path,monkeypatch):
    f,q,req=make_queue(tmp_path);jid=q.submit('factory',req)['job_id']
    real=jobs.create
    reached=Event();proceed=Event()
    def pause(*a,progress,**kw):
        def wrapped(phase,done,total):
            if phase=='compiling' and done==100:reached.set();assert proceed.wait(10)
            progress(phase,done,total)
        return real(*a,progress=wrapped,**kw)
    monkeypatch.setattr(jobs,'create',pause)
    thread=Thread(target=q.work_once);thread.start()
    try:
        assert reached.wait(10);assert not q.work_once()
        d=q.cancel('factory',jid);assert d['status']=='running' and d['cancel_requested']==1
    finally:proceed.set();thread.join(15)
    assert not thread.is_alive() and q.get('factory',jid)['status']=='cancelled'
    assert pv.list_assets(f,'factory')['total']==0
    assert not list(pv._root(f,'factory').glob('.staging-*'))
    monkeypatch.setattr(jobs,'create',real);q.retry('factory',jid);assert q.work_once()
    assert q.get('factory',jid)['status']=='succeeded'


def test_interrupted_attempt_and_published_receipt_replay(tmp_path,monkeypatch):
    f,q,req=make_queue(tmp_path);jid=q.submit('factory',req)['job_id']
    real=jobs.create
    class Crash(BaseException):pass
    def interrupt(*a,progress,**kw):
        def wrapped(phase,done,total):
            progress(phase,done,total)
            if phase=='compiling' and done==100:raise Crash()
        return real(*a,progress=wrapped,**kw)
    monkeypatch.setattr(jobs,'create',interrupt)
    with pytest.raises(Crash):q.work_once()
    assert q.get('factory',jid)['status']=='running'
    root=pv._root(f,'factory');stale=root/('.staging-'+jid+'-crash');stale.mkdir();(stale/'partial').write_text('incomplete')
    def after_commit(*a,**kw):
        d=real(*a,**kw)
        with pytest.raises(FoundationError,match='cancelled'):q.cancel('factory',jid)
        raise Crash()
    monkeypatch.setattr(jobs,'create',after_commit)
    with pytest.raises(Crash):jobs.PartitionJobs(f).work_once()
    assert not stale.exists() and q.get('factory',jid)['phase']=='publishing'
    assets=pv.list_assets(f,'factory')['items'];assert len(assets)==1
    monkeypatch.setattr(jobs,'create',real)
    restarted=jobs.PartitionJobs(f);assert restarted.work_once()
    final=restarted.get('factory',jid);assert final['status']=='succeeded' and final['attempts']==3
    assert final['result']['partitioned_view_id']==assets[0]['partitioned_view_id']
    assert pv.list_assets(f,'factory')['total']==1


def test_relation_budget_failure_and_retry(tmp_path,monkeypatch):
    from timepilot.data_foundation import task_views
    f,_,_,spec=dimension_fixture.__wrapped__(tmp_path)
    q=jobs.PartitionJobs(f);req=pv.PartitionedViewInput(specification=spec,partition_rows=100)
    jid=q.submit('project-a',req)['job_id'];monkeypatch.setattr(task_views,'MAX_CANDIDATE_PAIRS',1)
    assert q.work_once();d=q.get('project-a',jid);assert d['status']=='failed' and 'candidate budget' in d['error']
    assert pv.list_assets(f,'project-a')['total']==0
    monkeypatch.setattr(task_views,'MAX_CANDIDATE_PAIRS',1000000);q.retry('project-a',jid);assert q.work_once()
    assert q.get('project-a',jid)['status']=='succeeded'


def test_partition_model_handoff_no_recompile_and_real_study(tmp_path,monkeypatch):
    from timepilot.data_foundation.feature_studies import FeatureStudies, StudyRequest, StudySubmission, FinalConfirmation
    f,spec=build_scale(tmp_path,650);req=pv.PartitionedViewInput(specification=spec,partition_rows=100)
    d=pv.create(f,'factory',req);aid=d['partitioned_view_id'];real_prepare=f._prepare
    d2=pv.create(f,'factory',req.model_copy(update={'partition_rows':211}))
    def forbid(*a,**k):raise AssertionError('No raw feature recompile in model handoff')
    monkeypatch.setattr(f,'_prepare',forbid)
    app=FastAPI();app.include_router(create_data_foundation_router(f));c=TestClient(app)
    url='/api/v1/projects/factory/data-foundation/partitioned-task-views/'
    for asset in (d,d2):
        endpoint=url+asset['partitioned_view_id']+'/model-view';p={'manifest_sha256':asset['manifest_sha256'],'confirm':True}
        response=c.post(endpoint,json=p);assert response.status_code==201,response.text
        result=response.json()
        assert result['partition_origin']['rows']==650
        if asset==d:ordinary=result
        else:assert result['view_id']==ordinary['view_id'] and result['data_sha256']==ordinary['data_sha256'] and result['lineage_sha256']==ordinary['lineage_sha256']
    assert len(f.view('factory',ordinary['view_id'])['partition_origins'])==2
    monkeypatch.setattr(f,'_prepare',real_prepare)
    canonical=f.publish_view('factory',spec);assert canonical['view_id']==ordinary['view_id'] and canonical['data_sha256']==ordinary['data_sha256'] and canonical['lineage_sha256']==ordinary['lineage_sha256']
    queue=FeatureStudies(f);vid=ordinary['view_id'];r=StudyRequest(baseline=['temperature_x'],candidates=['load_x'])
    plan=queue.preview('factory',vid,r);queue.submit('factory',vid,StudySubmission(request=r,plan_sha256=plan['plan_sha256'],confirm=True,confirm_test_not_used=True));assert queue.work_once()
    state=queue.get('factory',vid);assert state['status']=='development_ready',state
    queue.confirm_final('factory',vid,FinalConfirmation(development_sha256=state['development_sha256'],confirm=True));assert queue.work_once()
    state=queue.get('factory',vid);assert state['status']=='completed' and state['plan']['membership']['final_test']['rows']==130
    # Parent archive blocks new promotion but never deletes the independent model input.
    pv.lifecycle(f,'factory',aid,pv.PartitionLifecycleInput(action='archive',expected_revision=0,confirm=True))
    assert c.post(url+aid+'/model-view',json={'manifest_sha256':d['manifest_sha256'],'confirm':True}).status_code==422
    assert f.view('factory',vid)['row_count']==650


def test_real_worker_process_crash(tmp_path):
    import multiprocessing as mp
    if 'fork' not in mp.get_all_start_methods():pytest.skip('Actual forced process exit acceptance uses Linux fork')
    f,q,req=make_queue(tmp_path);jid=q.submit('factory',req)['job_id']
    def child():
        original=jobs.create
        def crash(*a,progress,**kw):
            def wrapped(phase,done,total):
                progress(phase,done,total)
                if phase=='compiling' and done==100:os._exit(73)
            return original(*a,progress=wrapped,**kw)
        jobs.create=crash
        jobs.PartitionJobs(f).work_once()
    process=mp.get_context('fork').Process(target=child);process.start();process.join(20)
    if process.is_alive():process.kill();process.join();pytest.fail('Worker failed to reach crash injection')
    assert process.exitcode==73 and q.get('factory',jid)['status']=='running'
    root=pv._root(f,'factory');assert list(root.glob('.staging-'+jid+'-*'))
    assert pv.list_assets(f,'factory')['total']==0
    assert jobs.PartitionJobs(f).work_once()
    assert not list(root.glob('.staging-'+jid+'-*')) and q.get('factory',jid)['status']=='succeeded'
    assert q.get('factory',jid)['attempts']==2 and pv.list_assets(f,'factory')['total']==1


def test_enterprise_job_owner_and_revoked_role(tmp_path):
    from test_external_frozen_evaluation import attach_enterprise,as_user
    from test_fixed_horizon_v0423 import setup
    from timepilot.enterprise_security import SecurityError
    from timepilot.data_foundation.contracts import DatasetBundleInput,AssetBinding
    f,_,_,_,spec=setup(tmp_path,explicit=True)
    old=f.bundle('a',spec.bundle_id)['assets'][0];sem,_,_=f.semantic('a','series','v1',old['semantic_sha256'])
    security,pid,owner,custodian,admin,viewer=attach_enterprise(f,tmp_path)
    physical=f.platform._physical;f.platform._physical=lambda p,*args:physical('a',*args)
    q=jobs.PartitionJobs(f)
    with as_user(owner):
        sig=f.register_semantic(pid,sem)['semantic_sha256']
        bid=f.create_bundle(pid,DatasetBundleInput(name='Partition source',confirm=True,assets=[AssetBinding(alias='series',asset_id='series',version_id='v1',semantic_sha256=sig)]))['bundle_id']
        req=pv.PartitionedViewInput(specification=spec.model_copy(update={'bundle_id':bid}),partition_rows=100)
        jid=q.submit(pid,req)['job_id']
    with as_user(custodian):
        assert q.list(pid)['items']==[]
        with pytest.raises(KeyError):q.cancel(pid,jid)
    with as_user(viewer):
        with pytest.raises(SecurityError):q.submit(pid,req)
    # Revoke the owner before worker execution; do not inherit the caller's role.
    with security._db() as db:db.execute('UPDATE users SET active=0 WHERE user_id=?',(owner.user_id,))
    assert q.work_once()
    with security._db() as db:db.execute('UPDATE users SET active=1 WHERE user_id=?',(owner.user_id,))
    with as_user(owner):
        d=q.get(pid,jid);assert d['status']=='failed' and 'no longer active' in d['error']
        assert pv.list_assets(f,pid)['total']==0
        q.retry(pid,jid)
    assert q.work_once()
    with as_user(owner):assert q.get(pid,jid)['status']=='succeeded'
