import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.service import DataFoundationService
from timepilot.data_foundation.standardization_jobs import StandardizationJobs, ConfirmPreview
from timepilot.data_foundation.contracts import FoundationError
from test_data_foundation_v0410 import Project,Sources
from test_standardization_v0420 import fixture,plan


def setup(tmp_path, *, blocked=False):
    contract,rows=fixture()
    if blocked:rows[0]['unit_price']='0.12345'
    catalog=Project(tmp_path);data=Sources(tmp_path);data.add('source',rows)
    svc=DataFoundationService(catalog,data)
    return svc,plan(contract)


def test_job_api_and_restart(tmp_path):
    svc,spec=setup(tmp_path)
    jobs=StandardizationJobs(svc)
    app=FastAPI();app.include_router(create_data_foundation_router(svc,standard_jobs=jobs))
    client=TestClient(app);url='/api/v1/projects/project-a/data-foundation/standardization-jobs'
    res=client.post(url+'/preview',json=spec.model_dump(mode='json'));assert res.status_code==202,res.text
    job=res.json();jid=job['job_id'];assert job['status']=='queued'
    assert jobs.submit_preview('project-a',spec)['job_id']==jid
    assert client.get(url.replace('project-a','project-b')+'/'+jid).status_code==404
    # Simulated process interruption after durable claim: a new queue instance
    # resumes from the signed input, not an untrusted partial output.
    with svc.catalog._db() as db:db.execute("UPDATE df_standardization_jobs SET status='running',attempts=1 WHERE job_id=?",(jid,))
    recovered=StandardizationJobs(svc);assert recovered.work_once()
    result=client.get(url+'/'+jid).json();assert result['status']=='succeeded' and result['attempts']==2
    assert result['result']['status']=='passed' and result['checked_rows']==6
    assert not recovered.work_once()
    assert client.post(url+'/publish',json={'preview_job_id':jid,'confirm':False}).status_code==422
    publish=client.post(url+'/publish',json={'preview_job_id':jid,'confirm':True});assert publish.status_code==202
    assert jobs.cancel('project-a',publish.json()['job_id'])['status']=='cancelled'
    assert len(jobs.list('project-a','source','v1')['items'])==2


def test_blocked_preview_no_publication(tmp_path):
    svc,spec=setup(tmp_path,blocked=True);jobs=StandardizationJobs(svc)
    jid=jobs.submit_preview('project-a',spec)['job_id'];assert jobs.work_once()
    assert jobs.get('project-a',jid)['result']['status']=='blocked'
    with pytest.raises(FoundationError,match='Quality gate blocked'):
        jobs.submit_publish('project-a',ConfirmPreview(preview_job_id=jid,confirm=True,accept_warnings=True))


def test_tamper_retry_and_limit(tmp_path):
    svc,spec=setup(tmp_path);jobs=StandardizationJobs(svc);jid=jobs.submit_preview('project-a',spec)['job_id']
    with svc.catalog._db() as db:db.execute("UPDATE df_standardization_jobs SET request_sha256='bad' WHERE job_id=?",(jid,))
    assert jobs.work_once();assert jobs.get('project-a',jid)['status']=='failed'
    assert jobs.retry('project-a',jid)['status']=='queued';assert jobs.work_once()
    assert jobs.retry('project-a',jid)['status']=='queued';assert jobs.work_once()
    with pytest.raises(FoundationError):jobs.retry('project-a',jid)
    with pytest.raises(FoundationError):jobs.cancel('project-a',jid)


def test_worker_lock_prevents_second_claim(tmp_path):
    from timepilot.project_migrations import catalog_startup_lock
    svc,spec=setup(tmp_path);jobs=StandardizationJobs(svc);jid=jobs.submit_preview('project-a',spec)['job_id']
    with catalog_startup_lock(jobs.lock):
        assert not StandardizationJobs(svc).work_once()
    assert jobs.get('project-a',jid)['status']=='queued'
    assert jobs.work_once()
