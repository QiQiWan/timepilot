"""Completed preview records, full-scan comparison and immutable review receipt."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.service import DataFoundationService
from timepilot.data_foundation.standardization_jobs import StandardizationJobs,ConfirmPreview
from timepilot.data_foundation.quality_review import QualityReviewInput,compare,get
from timepilot.data_foundation.contracts import FoundationError
from test_data_foundation_v0410 import Project,Sources
from test_standardization_v0420 import fixture,plan


def setup(tmp_path):
    contract,good=fixture();bad=[dict(row) for row in good];bad[0]['unit_price']='12.50001';data=Sources(tmp_path)
    data.add('bad',bad);data.add('fixed',good);data.add('subset',good[1:]);data.add('still_bad',bad[:1]+good[2:]);data.add('replacement',[dict(good[0],source_record_id='replaced')]+good[1:])
    service=DataFoundationService(Project(tmp_path),data);q=StandardizationJobs(service);pid='project-a'
    jobs={}
    for name in ('bad','fixed','subset','still_bad','replacement'):
        jobs[name]=q.submit_preview(pid,plan(contract,name))['job_id'];assert q.work_once()
    return service,q,jobs


def request(jobs,after='fixed',**kw):
    return QualityReviewInput(**dict(before_job_id=jobs['bad'],after_job_id=jobs[after],owner='Business data owner',remediation_note='Reviewed corrected price precision and data scope',confirm=True,**kw))


def test_quality_review_api_and_signed_history(tmp_path):
    service,q,jobs=setup(tmp_path);pid='project-a';app=FastAPI();app.include_router(create_data_foundation_router(service));client=TestClient(app);url='/api/v1/projects/project-a/data-foundation/quality-reviews'
    r=client.post(url,json=request(jobs).model_dump(mode='json'));assert r.status_code==201,r.text
    doc=r.json();rid=doc['review_id'];assert doc['status']=='recheck_passed' and not doc['scope_changed']
    assert doc['rule_comparison']==[{'rule':'field:unit_price','before_affected_rows':1,'after_affected_rows':0,'severity':'block'}]
    assert not doc['original_record_repair_verified'] and not doc['publication_authorized']
    assert compare(service,pid,request(jobs))['review_id']==rid
    assert client.get(url).json()['items'][0]['review_id']==rid
    assert client.get(url.replace('project-a','project-b')+'/'+rid).status_code==404
    assert compare(service,pid,request(jobs,'subset'))['status']=='recheck_passed_scope_changed'
    swapped=compare(service,pid,request(jobs,'replacement'))
    assert swapped['status']=='recheck_passed_scope_changed' and swapped['before']['row_count']==swapped['after']['row_count']
    assert swapped['identity_comparison']['removed_keys']==swapped['identity_comparison']['added_keys']==1
    assert compare(service,pid,request(jobs,'still_bad'))['status']=='findings_remaining'
    with pytest.raises(FoundationError,match='Quality gate blocked'):q.submit_publish(pid,ConfirmPreview(preview_job_id=jobs['bad'],confirm=True))
    with service.catalog._db() as db:db.execute("UPDATE df_quality_reviews SET document='{}' WHERE review_id=?",(rid,))
    with pytest.raises(FoundationError,match='signature mismatch'):get(service,pid,rid)


def test_quality_comparison_requires_valid_evidence(tmp_path):
    service,q,jobs=setup(tmp_path);pid='project-a'
    with pytest.raises(FoundationError,match='different'):compare(service,pid,request(jobs,'bad'))
    with pytest.raises(FoundationError,match='explicit review'):compare(service,pid,request(jobs).model_copy(update={'confirm':False}))
    with service.catalog._db() as db:db.execute("UPDATE df_standardization_jobs SET result_sha256='tampered' WHERE job_id=?",(jobs['fixed'],))
    with pytest.raises(FoundationError,match='signature mismatch'):compare(service,pid,request(jobs))
