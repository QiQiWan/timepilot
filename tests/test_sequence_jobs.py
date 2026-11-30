from __future__ import annotations
import threading
import time
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.sequence_jobs import SequenceJobs,SequenceJobRequest,SequenceJobSubmission,SequenceFinalConfirmation
from timepilot.data_foundation.sequence_planning import SequencePlanRequest,SequenceComparisonRequest,plan,compare
from timepilot.data_foundation.sequence_forecast import SequenceRequest
from timepilot.data_foundation.contracts import FoundationError
from test_sequence_forecast import setup,t


def submit(j,req):
    p=j.preview('a','actual','v1',req)
    return j.submit('a','actual','v1',SequenceJobSubmission(request=req,expected_preview_sha256=p['preview_sha256'],confirm=True))


def study(f,q):
    q=SequenceRequest.model_validate({**q.model_dump(mode='json'),'origins':[t(42).isoformat(),t(48).isoformat(),t(54).isoformat()],'evaluation_as_of':t(62,3).isoformat(),'models':['last_value','multioutput_ridge']})
    p=SequencePlanRequest(template=q,calibration_as_of=t(40,3).isoformat())
    sha=plan(f,'a','actual','v1',p)['plan_sha256']
    return SequenceJobRequest(kind='study',comparison=SequenceComparisonRequest(plan=p,expected_plan_sha256=sha),final={'origins':[t(64).isoformat(),t(70).isoformat()],'evaluation_as_of':t(79).isoformat(),'confirm_rolling_refit':True},wall_seconds=180)


def test_real_background_study_and_final(tmp_path):
    f,q,_=setup(tmp_path);j=SequenceJobs(f);req=study(f,q);p=j.preview('a','actual','v1',req)
    assert len(p['final_members'])==12 and all('actual' not in r for r in p['final_members'])
    item=submit(j,req);jid=item['job_id'];assert submit(j,req)['job_id']==jid
    with pytest.raises(FoundationError,match='Completed development'):j.confirm_final('a',jid,SequenceFinalConfirmation(expected_development_sha256='a'*64,confirm=True))
    altered=req.model_copy(update={'wall_seconds':179})
    with pytest.raises(FoundationError,match='already reserved'):submit(j,altered)
    assert j.work_once();j=SequenceJobs(f);dev=j.get('a',jid)
    assert dev['status']=='development_ready',dev
    assert dev['cost']['numeric_children']
    d=j.registry.result('a',dev['development_id'])['document'];assert d['complete'] and len(d['runs'])>=3
    assert all(len(v['result']['forecasts'])==18 for v in d['runs'])
    assert dev['selection']['variant']==d['development_ranking'][0]['id']
    assert all(v['target_at']<t(64).isoformat() for r in d['runs'] for v in r['result']['forecasts'])
    folder=tmp_path/'changed';folder.mkdir();other,oq,_=setup(folder,mutate_future=True);other_req=study(other,oq)
    d2=compare(other,'a','actual','v1',other_req.comparison)
    assert [r['id'] for r in d2['development_ranking']]==[r['id'] for r in d['development_ranking']]
    for a,b in zip(d['runs'],d2['runs']):
        assert [r['prediction'] for r in a['result']['forecasts']]==pytest.approx([r['prediction'] for r in b['result']['forecasts']])
    conf=SequenceFinalConfirmation(expected_development_sha256=dev['development_id'],confirm=True)
    j.confirm_final('a',jid,conf)
    with pytest.raises(FoundationError):j.confirm_final('a',jid,conf)
    assert j.work_once();done=j.get('a',jid);assert done['status']=='completed',done
    result=j.registry.result('a',done['final_id'])['document'];assert result['evaluation_scope']=='final_rolling_refit'
    assert len(result['forecasts'])==12 and result['sequence_job_id']==jid
    for m in result['metrics']:
        rows=[r for r in result['forecasts'] if r['horizon']==m['horizon']];error=np.array([r['prediction']-r['actual'] for r in rows])
        assert m['mae']==pytest.approx(np.abs(error).mean());assert m['bias']==pytest.approx(error.mean());assert m['wape']==pytest.approx(np.abs(error).sum()/sum(abs(r['actual']) for r in rows));assert len(m['entities'])==2
    assert all(r['scope']=='final_rolling_refit' for r in j.registry.rows('a','sequence',done['final_id'])['items'])
    with pytest.raises(FoundationError):j.retry('a',jid)
    with pytest.raises(KeyError):j.get('b',jid)


def test_job_api_and_cancel_queued_retry(tmp_path):
    f,q,_=setup(tmp_path,inference=True);j=SequenceJobs(f);app=FastAPI();app.include_router(create_data_foundation_router(f,sequence_jobs=j));c=TestClient(app)
    base='/api/v1/projects/a/data-foundation';path=base+'/assets/actual/versions/v1/sequence-jobs';req=SequenceJobRequest(kind='forecast',forecast=q)
    p=c.post(path+'/preview',json=req.model_dump(mode='json'));assert p.status_code==200,p.text
    sub={'request':req.model_dump(mode='json'),'expected_preview_sha256':p.json()['preview_sha256'],'confirm':True}
    a=c.post(path,json=sub);assert a.status_code==200,a.text;jid=a.json()['job_id']
    assert c.post(base+'/sequence-jobs/'+jid+'/cancel').json()['status']=='cancelled'
    assert not j.work_once();assert c.post(base+'/sequence-jobs/'+jid+'/retry').json()['status']=='queued';assert j.work_once()
    v=c.get(base+'/sequence-jobs/'+jid).json();assert v['status']=='completed',v
    assert c.get(path).json()['items'][0]['development_id']==v['development_id']
    item=c.get(base+'/task-index').json()['items'][0]
    assert item['kind']=='sequence' and item['task_id']==jid and item['normalized_state']=='succeeded' and item['development_ref']==v['development_id']
    assert c.get(base.replace('/a/','/b/')+'/sequence-jobs/'+jid).status_code==404
    d=j.registry.result('a',v['development_id'])['document'];assert len(d['forecasts'])==6 and not d['metrics']
    assert v['cost']['numeric_children']


def test_cancel_running_actual_numeric_child(tmp_path,monkeypatch):
    import psutil
    from timepilot.data_foundation import sequence_execution as mod
    f,q,_=setup(tmp_path,inference=True);j=SequenceJobs(f);item=submit(j,SequenceJobRequest(kind='forecast',forecast=q));jid=item['job_id']
    started=threading.Event();original=mod.supervise;children=[]
    def wrapped(cmd,**kw):
        orig=kw['stop_check'];parent=psutil.Process()
        def observe():
            seen=[p for p in parent.children() if p.is_running()]
            if seen:
                children.extend(seen);started.set()
                deadline=time.monotonic()+5
                while j.get('a',jid)['status']=='running' and time.monotonic()<deadline:time.sleep(.02)
            orig()
        kw['stop_check']=observe;return original(cmd,**kw)
    monkeypatch.setattr(mod,'supervise',wrapped)
    thread=threading.Thread(target=j.work_once);thread.start();assert started.wait(15)
    assert j.cancel('a',jid)['status']=='cancel_requested';thread.join(15);assert not thread.is_alive()
    end=j.get('a',jid);assert end['status']=='cancelled' and end['development_id'] is None
    assert children and all(not p.is_running() for p in children)


def test_crashed_final_sealed_and_dev_recoverable(tmp_path):
    f,q,_=setup(tmp_path);j=SequenceJobs(f);req=study(f,q);bad=req.model_copy(update={'final':req.final.model_copy(update={'origins':[t(60).isoformat()]})})
    with pytest.raises(FoundationError,match='strictly after'):j.preview('a','actual','v1',bad)
    item=submit(j,req);jid=item['job_id']
    with j.catalog._db() as db:db.execute("UPDATE df_sequence_jobs SET status='running',attempts=1 WHERE job_id=?",(jid,))
    assert not j.work_once();assert j.get('a',jid)['status']=='failed';assert j.retry('a',jid)['status']=='queued'
    with j.catalog._db() as db:db.execute("UPDATE df_sequence_jobs SET status='final_running',phase='final' WHERE job_id=?",(jid,))
    assert not j.work_once();assert j.get('a',jid)['status']=='failed'
    with pytest.raises(FoundationError,match='sealed'):j.retry('a',jid)


def test_numeric_deadline_and_source_lock(tmp_path):
    from timepilot.data_foundation.sequence_execution import SequenceExecution,SequenceStopped
    from timepilot.project_migrations import catalog_startup_lock
    import psutil
    before={p.pid for p in psutil.Process().children()}
    ex=SequenceExecution(lambda:None,seconds=.15)
    with pytest.raises(SequenceStopped):ex.ridge([[float(i)] for i in range(30)],[[float(i)] for i in range(30)])
    assert not ({p.pid for p in psutil.Process().children() if p.is_running()}-before)
    f,q,s=setup(tmp_path,inference=True);j=SequenceJobs(f);item=submit(j,SequenceJobRequest(kind='forecast',forecast=q));jid=item['job_id']
    with catalog_startup_lock(j.lock):assert not SequenceJobs(f).work_once()
    s.files['actual'][0].write_text('tamper')
    assert j.work_once();v=j.get('a',jid);assert v['status']=='failed' and not v['development_id']


def test_browser_queue_and_reload(tmp_path):
    import shutil
    from pathlib import Path
    playwright=pytest.importorskip('playwright.sync_api');binary=shutil.which('chromium') or shutil.which('chromium-browser')
    if not binary:pytest.skip('System Chromium absent')
    f,q,_=setup(tmp_path,inference=True);j=SequenceJobs(f);app=FastAPI();app.include_router(create_data_foundation_router(f,sequence_jobs=j));client=TestClient(app)
    base='/api/v1/projects/a/data-foundation';end=base+'/assets/actual/versions/v1/'
    def response(r):
        assert r.is_success,r.text
        return r.json()
    with playwright.sync_playwright() as p:
        b=p.chromium.launch(executable_path=binary,headless=True,args=['--no-sandbox','--disable-dev-shm-usage'])
        try:
            page=b.new_page();page.set_default_timeout(15000);page.set_content('<main id="seq"></main>')
            page.expose_binding('models',lambda _:response(client.get(base+'/sequence-models')))
            page.expose_binding('context',lambda _:response(client.get(end+'sequence-context')))
            page.expose_binding('jobPreview',lambda _,a:response(client.post(end+'sequence-jobs/preview',json=a)))
            page.expose_binding('jobSubmit',lambda _,a:response(client.post(end+'sequence-jobs',json=a)))
            page.expose_binding('jobList',lambda _:response(client.get(end+'sequence-jobs')))
            page.expose_binding('jobAction',lambda _,i,k,a:response(client.post(base+'/sequence-jobs/'+i+'/'+k,json=a)))
            page.expose_binding('jobResult',lambda _,i:response(client.get(base+'/model-results/'+i)))
            page.add_script_tag(content=(Path(__file__).resolve().parents[1]/'src/timepilot/static/sequence-forecast-ui.js').read_text())
            mount="TimePilotSequenceForecast.mount(document.querySelector('#seq'),()=>models(),()=>context(),()=>{},()=>{},()=>{},null,null,{jobs:{preview:a=>jobPreview(a),submit:a=>jobSubmit(a),list:()=>jobList(),action:(i,k,a)=>jobAction(i,k,a),result:i=>jobResult(i)}})"
            page.evaluate(mount);page.locator('[data-seq-open]').click();page.locator('[data-seq-mode]').select_option('future_inference');page.locator('[data-seq-entities]').fill('000,001');page.locator('[data-seq-start]').fill(q.history_start_at);page.locator('[data-seq-origins]').fill(q.origins[0]);page.locator('[data-seq-delay]').fill('7200');page.locator('[data-seq-window]').fill('10');page.locator('[data-seq-horizons]').fill('1,3,7');page.locator('[data-seq-model][value=last_value]').uncheck();page.locator('[data-seq-model][value=multioutput_ridge]').check()
            page.locator('[data-seq-job-preview]').click();page.wait_for_function("!document.querySelector('[data-seq-job-submit]').disabled");page.locator('[data-seq-job-submit]').click();page.wait_for_function("document.querySelector('[data-seq-job-list]').value.length===32")
            jid=page.locator('[data-seq-job-list]').input_value();assert j.get('a',jid)['status']=='queued'
            # Remount after a closed panel; worker does not need the page.
            page.evaluate("document.querySelector('#seq').innerHTML=''");assert j.work_once()
            page.evaluate(mount);page.locator('[data-seq-open]').click();page.wait_for_function("document.querySelector('[data-seq-job-list]').value.length===32")
            page.locator('[data-seq-job-result]').click();page.wait_for_function("document.querySelectorAll('[data-seq-job-output] [data-seq-predictions] tbody tr').length===6")
            assert '已完成' in page.locator('[data-seq-job-status]').inner_text()
        finally:b.close()


def test_revoked_owner_with_real_enterprise_security(tmp_path):
    from uuid import uuid4
    from timepilot.enterprise_security import EnterpriseSecurity,Principal,CURRENT_PRINCIPAL,SecurityError
    f,q,_=setup(tmp_path,inference=True);q=q.model_copy(update={'future':None});sem,_,_=f.semantic('a','actual','v1',q.semantic_sha256)
    security=EnterpriseSecurity(tmp_path);tenant=security.bootstrap_tenant('factory-test','Factory','admin','Long-Test-Admin-Password!')
    with security._db() as db:uid=db.execute('SELECT user_id FROM users WHERE tenant_id=?',(tenant,)).fetchone()[0]
    admin=Principal(uid,tenant,'admin','tenant_admin','test','');editor=security.create_user(admin,'editor','Long-Test-Editor-Password!')['user_id']
    actor=Principal(editor,tenant,'editor','member','test','');pid=str(uuid4())
    security.project_db=f.catalog.dbfile
    with f.catalog._db() as db:
        db.execute('ALTER TABLE projects ADD COLUMN tenant_id TEXT');db.execute('INSERT INTO projects(id,tenant_id) VALUES (?,?)',(pid,tenant))
    f.catalog.get=f.catalog.writable=lambda key:{'id':key} if key==pid else (_ for _ in ()).throw(KeyError('project'))
    physical=f.platform._physical;f.platform._physical=lambda project,*args:physical('a',*args)
    f.catalog.security=security;security.grant_member(admin,pid,editor,'editor')
    token=CURRENT_PRINCIPAL.set(actor)
    try:
        sha=f.register_semantic(pid,sem)['semantic_sha256'];q=q.model_copy(update={'semantic_sha256':sha});j=SequenceJobs(f);req=SequenceJobRequest(kind='forecast',forecast=q)
        p=j.preview(pid,'actual','v1',req);item=j.submit(pid,'actual','v1',SequenceJobSubmission(request=req,expected_preview_sha256=p['preview_sha256'],confirm=True));jid=item['job_id']
    finally:CURRENT_PRINCIPAL.reset(token)
    security.grant_member(admin,pid,editor,'viewer');assert j.work_once()
    token=CURRENT_PRINCIPAL.set(actor)
    try:
        v=j.get(pid,jid);assert v['status']=='failed' and not v['development_id'] and 'SecurityError' in v['error']
        with pytest.raises(SecurityError):j.retry(pid,jid)
    finally:CURRENT_PRINCIPAL.reset(token)
    token=CURRENT_PRINCIPAL.set(admin)
    try:
        with pytest.raises(KeyError):j.get(pid,jid)
    finally:CURRENT_PRINCIPAL.reset(token)


def test_schema_and_zero_denominator(tmp_path):
    import json
    from pathlib import Path
    from timepilot.data_foundation.sequence_forecast import run
    root=Path(__file__).resolve().parents[1]
    for name,cls in [('sequence_job_request',SequenceJobRequest),('sequence_job_submission',SequenceJobSubmission),('sequence_final_confirmation',SequenceFinalConfirmation)]:
        assert json.loads((root/'contracts/data_foundation'/f'{name}.schema.json').read_text())==cls.model_json_schema()
    f,q,s=setup(tmp_path);sem,_,_=f.semantic('a','actual','v1',q.semantic_sha256)
    rows=[dict(entity=f'00{e}',event=t(i).isoformat(),known=t(i,1).isoformat(),mature=t(i,2).isoformat(),value='0') for e in range(2) for i in range(80)]
    s.add('zero',rows);sig=f.register_semantic('a',sem.model_copy(update={'asset_id':'zero'}))['semantic_sha256']
    req=SequenceRequest.model_validate({**q.model_dump(mode='json'),'semantic_sha256':sig,'models':['last_value'],'future':None})
    result=run(f,'a','zero','v1',req)
    assert all(m['wape'] is None and m['wape_reason']=='zero_actual_denominator' and m['mae']==0 and all(x['wape'] is None for x in m['entities']) for m in result['metrics'])
