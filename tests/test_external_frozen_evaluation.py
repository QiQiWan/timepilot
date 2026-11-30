import csv
import hashlib
import json
from contextlib import contextmanager
from datetime import datetime,timedelta,timezone
from uuid import uuid4
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.data_foundation.contracts import AssetBinding,DatasetBundleInput,TaskViewInput,FeatureRule,FoundationError,AssetSemantic,FieldRule
from timepilot.data_foundation.feature_studies import FeatureStudies,StudySubmission,FinalConfirmation,StudyRequest
from timepilot.data_foundation.frozen_study import metadata
from timepilot.data_foundation.raw_frozen import RawPredictions,RawFrozenInput,RawSourceReview
from timepilot.data_foundation.external_evaluation import ExternalEvaluation,ExternalPlanInput,ExternalDeposit,ExternalOpen,ExternalApproval
from timepilot.data_foundation.model_assets import ModelAssets
from timepilot.data_foundation.result_workbench import ResultSelection,directory,options,page,lineage,report,export_csv
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.enterprise_security import EnterpriseSecurity,Principal,CURRENT_PRINCIPAL,SecurityError
from timepilot.data_foundation.service import DataFoundationService
from test_fixed_horizon_v0423 import setup
from test_data_foundation_v0411 import Project,Sources


def day(i):return (datetime(2026,1,1,tzinfo=timezone.utc)+timedelta(days=i)).isoformat()


def attach_enterprise(f,tmp_path):
    security=EnterpriseSecurity(tmp_path);tenant=security.bootstrap_tenant('external-test','Factory','admin','Long-Test-Admin-Password!')
    with security._db() as db:uid=db.execute('SELECT user_id FROM users WHERE tenant_id=?',(tenant,)).fetchone()[0]
    admin=Principal(uid,tenant,'admin','tenant_admin','test','');pid=str(uuid4())
    security.project_db=f.catalog.dbfile
    with f.catalog._db() as db:
        db.execute('ALTER TABLE projects ADD COLUMN tenant_id TEXT');db.execute('INSERT INTO projects(id,tenant_id) VALUES (?,?)',(pid,tenant))
    f.catalog.get=f.catalog.writable=lambda key:{'id':key} if key==pid else (_ for _ in ()).throw(KeyError('project'))
    f.catalog.security=security
    def user(name,role):
        uid=security.create_user(admin,name,'Long-Test-User-Password!')['user_id'];security.grant_member(admin,pid,uid,role)
        return Principal(uid,tenant,name,'member','test','')
    return security,pid,user('owner','editor'),user('custodian','project_admin'),admin,user('outsider','viewer')


@contextmanager
def as_user(actor):
    token=CURRENT_PRINCIPAL.set(actor)
    try:yield
    finally:CURRENT_PRINCIPAL.reset(token)


def add_version(f,pid,sem,rows,tmp_path,*,name='next',review_view_id=None):
    path=tmp_path/(name+'.csv')
    with path.open('w',newline='',encoding='utf-8') as file:
        w=csv.DictWriter(file,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    digest=hashlib.sha256(path.read_bytes()).hexdigest();base=f.platform._physical
    def physical(project,aid,version):
        if aid==sem.asset_id and version==sem.version_id:
            if hashlib.sha256(path.read_bytes()).hexdigest()!=digest:raise FoundationError('Source was modified')
            return {},{'version_id':version,'data_sha256':digest},{'data_sha256':digest,'columns':[{'name':x} for x in rows[0]],'row_count':len(rows)},path
        return base('a',aid,version)
    f.platform._physical=physical
    sig=(RawPredictions(f).review_source(pid,review_view_id,RawSourceReview(asset_id=sem.asset_id,version_id=sem.version_id,review_note='Verified matching source schema and pre-outcome measurements',confirm=True)) if review_view_id else f.register_semantic(pid,sem))['semantic_sha256']
    return AssetBinding(alias='series',asset_id=sem.asset_id,version_id=sem.version_id,semantic_sha256=sig),path


def complete(f,pid,spec,r):
    vid=f.publish_view(pid,spec)['view_id'];q=FeatureStudies(f)
    from timepilot.data_foundation.auto_study import AutoStudyRequest,AutoStudySubmission,preview,submit
    auto=AutoStudyRequest(request=r,max_development_fits=6)
    p=preview(f,pid,vid,auto);assert p['plan']['development_fits']==6 and not p['recommendation']['uses_y']
    with pytest.raises(FoundationError,match='changed'):submit(f,pid,vid,AutoStudySubmission(request=auto,auto_plan_sha256='0'*64,confirm=True,confirm_test_not_used=True))
    submit(f,pid,vid,AutoStudySubmission(request=auto,auto_plan_sha256=p['auto_plan_sha256'],confirm=True,confirm_test_not_used=True))
    assert q.work_once();d=q.get(pid,vid);assert d['status']=='development_ready',d
    q.confirm_final(pid,vid,FinalConfirmation(development_sha256=d['development_sha256'],confirm=True))
    assert q.work_once();d=q.get(pid,vid);assert d['status']=='completed',d
    return vid,metadata(f,pid,vid)


def test_temporal_source_prediction_and_independent_custody(tmp_path,monkeypatch):
    f,_,original,_,spec=setup(tmp_path,explicit=True)
    old=f.bundle('a',spec.bundle_id)['assets'][0];sem,_,_=f.semantic('a','series','v1',old['semantic_sha256'])
    security,pid,owner,custodian,approver,outsider=attach_enterprise(f,tmp_path)
    physical=f.platform._physical;f.platform._physical=lambda p,*args:physical('a',*args)
    with as_user(owner):
        oldsig=f.register_semantic(pid,sem)['semantic_sha256'];b=f.create_bundle(pid,DatasetBundleInput(name='Training source',confirm=True,assets=[AssetBinding(alias='series',asset_id='series',version_id='v1',semantic_sha256=oldsig)]))
        spec=spec.model_copy(update={'bundle_id':b['bundle_id'],'features':[FeatureRule(name='x_now',source_alias='series',operation='direct',column='x'),FeatureRule(name='lag_y',source_alias='series',operation='history_last',column='value',lookback_seconds=7*86400)]})
        vid,meta=complete(f,pid,spec,StudyRequest(baseline=['x_now'],candidates=['lag_y']))
        # New rows have no Y at all. Old observed Y is available for strict past only.
        new=[*original]
        for j in range(65,73):
            for i in range(2):new.append({'id':f'{i}-{j}','device':f'd{i}','event':day(j),'known':day(j),'mature':'','value':'','x':str(10+j%5+i)})
        newbinding,path=add_version(f,pid,sem.model_copy(update={'asset_id':'series_import2','version_id':'v2'}),new,tmp_path,review_view_id=vid)
        newbundle=f.create_bundle(pid,DatasetBundleInput(name='New no-label version',confirm=True,assets=[newbinding]))
        with pytest.raises(FoundationError,match='Inference-only'):f.preview_view(pid,spec.model_copy(update={'bundle_id':newbundle['bundle_id']}))
        q=RawFrozenInput(bundle_id=newbundle['bundle_id'],expected_state_sha256=meta['state_sha256'],source_rows=list(range(131,147)),as_of=day(72),replacement_reviews={'series':'Verified new asset is same equipment and target domain'},confirm=True)
        with pytest.raises(FoundationError,match='review'):RawPredictions(f).create(pid,vid,q.model_copy(update={'replacement_reviews':{}}))
        # No estimator fitting is allowed for this entire prediction/evaluation path.
        from sklearn.linear_model import Ridge
        monkeypatch.setattr(Ridge,'fit',lambda *a,**k:pytest.fail('Raw frozen inference fitted'))
        from timepilot.data_foundation.frozen_study import infer,FrozenStudyInput
        prediction=RawPredictions(f).create(pid,vid,q);rid=prediction['result_sha256'];assert len(prediction['items'])==16
        assert all(x.get('actual') is None and x['target_at']>x['decision_at'] for x in prediction['items'])
        for x in prediction['items']:
            assert x['target_at']==(datetime.fromisoformat(x['decision_at'])+timedelta(days=2)).isoformat()
            assert all(l.get('relation')!='forecast_target' for l in x['lineage']['source_rows'])
            if 'lag_y' in x['features']:
                n=[r for r in original if r['device']==x['entity'] and r['event']<x['decision_at'] and datetime.fromisoformat(r['event'])>=datetime.fromisoformat(x['decision_at'])-timedelta(days=7)]
                assert x['features']['lag_y']==(float(n[-1]['value']) if n else None)
        preview=infer(f,pid,vid,FrozenStudyInput(expected_state_sha256=meta['state_sha256'],features=meta['features'],rows=[[x['features'][n] for n in meta['features']] for x in prediction['items']],confirm_precomputed_features=True))
        assert preview['predictions']==pytest.approx([x['prediction'] for x in prediction['items']],abs=1e-9)
        assert RawPredictions(f).get(pid,rid)==prediction
        sel=ResultSelection(kind='tabular_frozen',reference=rid);reg=ModelAssets(f);out=page(reg,pid,sel)
        assert len(out['items'])==16 and all(x['actual'] is None for x in out['items']);assert all(x['metrics'] is None for x in out['groups'])
        assert any(x['reference']==rid for x in directory(reg,pid)['items']);assert options(reg,pid,'tabular_frozen',rid)['choices'][0]['evidence_sha256']==rid
        assert lineage(reg,pid,sel,out['items'][0]['prediction_id'])['lineage']['prediction']['sample_id']==out['items'][0]['sample_id']
        with pytest.raises(FoundationError,match='overlaps'):RawPredictions(f).create(pid,vid,q.model_copy(update={'source_rows':[1]}))
        with pytest.raises(FoundationError,match='as_of'):RawPredictions(f).create(pid,vid,q.model_copy(update={'as_of':day(65)}))
        external=ExternalEvaluation(f);plan_req=ExternalPlanInput(result_id=rid,reference='Independent quality-team batch',evaluation_as_of=day(80),primary_metric='mae',threshold=100,confirm=True)
        case=external.create(pid,plan_req);cid=case['case_id'];assert case['state']=='reserved'
        with pytest.raises(FoundationError,match='already exists'):external.create(pid,plan_req)
        labels=[{'position_sha256':x['position_sha256'],'actual':str(20+i%7),'available_at':day(79)} for i,x in enumerate(prediction['items'])]
        expected_mae=np.mean([abs(x['prediction']-(20+i%7)) for i,x in enumerate(prediction['items'])])
        deposit=ExternalDeposit(plan_sha256=cid,source_reference='Independent test file reference',labels=labels,attest_independent_source=True)
        with pytest.raises(SecurityError):external.deposit(pid,cid,deposit)
    with as_user(outsider):
        with pytest.raises(SecurityError):external.get(pid,cid)
        with pytest.raises(KeyError):RawPredictions(f).get(pid,rid)
    with as_user(custodian):
        with pytest.raises(FoundationError,match='availability'):external.deposit(pid,cid,deposit.model_copy(update={'labels':[v.model_copy(update={'available_at':day(81)}) for v in deposit.labels]}))
        sealed=external.deposit(pid,cid,deposit);assert sealed['state']=='sealed' and 'secret_labels' not in sealed
        with pytest.raises(FoundationError,match='no longer'):external.deposit(pid,cid,deposit)
    with as_user(owner):
        sealed=external.get(pid,cid);assert sealed['state']=='sealed' and 'secret_labels' not in sealed
        assert 'labels' not in sealed['deposit'] and sealed['result'] is None
        with f.catalog._db() as db:assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='external_cases'").fetchone()
        with pytest.raises(SecurityError):external.open_once(pid,cid,ExternalOpen(plan_sha256=cid,confirm_once=True))
    with as_user(custodian):
        result=ExternalEvaluation(f).open_once(pid,cid,ExternalOpen(plan_sha256=cid,confirm_once=True))
        assert result['state']=='completed' and result['result']['metrics']['mae']==pytest.approx(expected_mae) and result['result']['passed']
        with pytest.raises(FoundationError,match='already consumed'):external.open_once(pid,cid,ExternalOpen(plan_sha256=cid,confirm_once=True))
        approve=ExternalApproval(result_sha256=result['result']['result_sha256'],note='Independent evidence review',confirm=True)
        with pytest.raises(SecurityError,match='third'):external.approve(pid,cid,approve)
    with as_user(approver):
        reviewed=external.approve(pid,cid,approve);assert reviewed['state']=='reviewed' and not reviewed['production_eligible']
        assert reviewed['approval']['approver_id']==approver.user_id
    with as_user(owner):
        assert ExternalEvaluation(f).get(pid,cid)==reviewed
        # Actual API routing and browser component read the private case's public
        # evidence only. No labels are returned or copied into normal assets.
        app=FastAPI();app.include_router(create_data_foundation_router(f));client=TestClient(app)
        base=f'/api/v1/projects/{pid}/data-foundation'
        response=client.get(base+'/external-evaluations/'+cid);assert response.status_code==200,response.text
        assert response.json()==reviewed and 'secret_labels' not in response.json()
        listing=client.get(base+'/external-evaluations').json()['items'];assert listing[0]['case_id']==cid and 'plan' not in listing[0]
        assert client.get(base+'/frozen-source-results/'+rid).json()==prediction
        import shutil
        binary=shutil.which('chromium') or shutil.which('chromium-browser')
        if binary:
            from playwright.sync_api import sync_playwright
            from pathlib import Path
            def request(_,path,body=None):
                with as_user(owner):
                    response=client.get(base+path) if body is None else client.post(base+path,json=body)
                assert response.is_success,response.text
                return response.json()
            with sync_playwright() as p:
                browser=p.chromium.launch(executable_path=binary,headless=True,args=['--no-sandbox','--disable-dev-shm-usage'])
                try:
                    tab=browser.new_page();tab.set_content('<main id="rw"></main>');tab.expose_binding('request',request)
                    tab.add_script_tag(content=(Path(__file__).resolve().parents[1]/'src/timepilot/static/result-workbench-ui.js').read_text())
                    tab.evaluate("TimePilotResultWorkbench.mount(document.querySelector('#rw'),(path,body)=>request(path,body),()=>{})")
                    tab.get_by_text('外部独立评价（企业身份模式）',exact=True).click()
                    tab.locator('[data-rw=external-list]').click();tab.wait_for_function("document.querySelector('[data-rw-external-output]').textContent.includes('reviewed')")
                    tab.locator('[data-rw-external-case]').fill(cid);tab.locator('[data-rw=external-get]').click();tab.wait_for_function("document.querySelector('[data-rw-external-output]').textContent.includes('approval_sha256')")
                    assert 'secret_labels' not in tab.locator('[data-rw-external-output]').text_content()
                finally:browser.close()
        assert RawPredictions(f).get(pid,rid)==prediction
        path.write_text('corrupt')
        with pytest.raises(FoundationError):RawPredictions(f).get(pid,rid)


def test_local_external_disabled(tmp_path):
    f,*_=setup(tmp_path)
    with pytest.raises(FoundationError,match='enterprise'):ExternalEvaluation(f)


@pytest.mark.parametrize('mode',['ok','tamper','revoked'])
def test_static_classification_and_failed_sealed_evaluation(tmp_path,monkeypatch,mode):
    # Actual forest fit on a reviewed independent table, then no-label v2.
    catalog=Project(tmp_path);src=Sources(tmp_path)
    rows=[{'id':f'R{i:04}','x':str(i%19),'z':str(i%7),'flag':str(int(i%19>=9))} for i in range(180)]
    src.add('series',rows);f=DataFoundationService(catalog,src)
    sem=AssetSemantic(asset_id='series',version_id='v1',shapes=['table'],grain='one independent reviewed sample',fields=[FieldRule(source_column=k,status='confirmed',semantic_type='identifier' if k=='id' else 'label' if k=='flag' else 'measurement',physical_type='text' if k in ('id','flag') else 'number') for k in rows[0]],primary_key=['id'],availability='reviewed_static',confirmed=True,review_note='Verified pre-outcome independent measurements')
    security,pid,owner,custodian,approver,outsider=attach_enterprise(f,tmp_path);physical=src._physical;src._physical=lambda p,*args:physical('a',*args)
    with as_user(owner):
        sig=f.register_semantic(pid,sem)['semantic_sha256'];b=f.create_bundle(pid,DatasetBundleInput(name='Independent table',confirm=True,assets=[AssetBinding(alias='series',asset_id='series',version_id='v1',semantic_sha256=sig)]))
        spec=TaskViewInput(bundle_id=b['bundle_id'],anchor_alias='series',anchor_kind='row_independent',anchor_id='id',target_column='flag',availability_review='X measurements were recorded before outcomes',features=[FeatureRule(name='raw_x',source_alias='series',column='x',operation='direct'),FeatureRule(name='raw_z',source_alias='series',column='z',operation='direct')],confirm=True)
        vid,meta=complete(f,pid,spec,StudyRequest(baseline=['raw_x'],candidates=['raw_z'],model='forest',task_kind='tabular_classification',positive_label='1',negative_label='0'))
        from sklearn.ensemble import RandomForestClassifier
        monkeypatch.setattr(RandomForestClassifier,'fit',lambda *a,**k:pytest.fail('Frozen classification refit'))
        new=[{'id':f'N{i:04}','x':str(i%19),'z':str(i%7),'flag':''} for i in range(20)]
        bind,_=add_version(f,pid,sem.model_copy(update={'version_id':'v2'}),new,tmp_path)
        b2=f.create_bundle(pid,DatasetBundleInput(name='No labels',confirm=True,assets=[bind]));q=RawFrozenInput(bundle_id=b2['bundle_id'],expected_state_sha256=meta['state_sha256'],source_rows=list(range(1,21)),confirm=True)
        d=RawPredictions(f).create(pid,vid,q);assert d['scope']=='reviewed_static_frozen_inference';assert all(0<=x['prediction']<=1 and x['decision_at'] is None for x in d['items'])
        # Test same contract with changed unit, target, or duplicate keys.
        changed=sem.model_copy(update={'version_id':'v3','fields':[x.model_copy(update={'unit':'kg'}) if x.source_column=='x' else x for x in sem.fields]})
        bind,_=add_version(f,pid,changed,new,tmp_path,name='unit');b3=f.create_bundle(pid,DatasetBundleInput(name='Unit changed',confirm=True,assets=[bind]))
        with pytest.raises(FoundationError,match='semantic or unit'):RawPredictions(f).create(pid,vid,q.model_copy(update={'bundle_id':b3['bundle_id']}))
        bind,_=add_version(f,pid,sem.model_copy(update={'version_id':'v4'}),[{**r,'flag':'1'} for r in new],tmp_path,name='labeled');b4=f.create_bundle(pid,DatasetBundleInput(name='Already labeled',confirm=True,assets=[bind]))
        with pytest.raises(FoundationError,match='observed target'):RawPredictions(f).create(pid,vid,q.model_copy(update={'bundle_id':b4['bundle_id']}))
        case=ExternalEvaluation(f).create(pid,ExternalPlanInput(result_id=d['result_sha256'],reference='Sealed classification batch',primary_metric='average_precision',threshold=.5,confirm=True));cid=case['case_id']
        labels=[{'position_sha256':x['position_sha256'],'actual':str(int(i%19>=9))} for i,x in enumerate(d['items'])]
        dep=ExternalDeposit(plan_sha256=cid,source_reference='Independent lab file',labels=labels,attest_independent_source=True)
    with as_user(custodian):
        e=ExternalEvaluation(f);e.deposit(pid,cid,dep)
        if mode=='ok':
            from sklearn.metrics import average_precision_score
            result=e.open_once(pid,cid,ExternalOpen(plan_sha256=cid,confirm_once=True));assert result['state']=='completed'
            assert result['result']['primary_score']==pytest.approx(average_precision_score([int(i%19>=9) for i in range(20)],[x['prediction'] for x in d['items']]))
            return
        if mode=='revoked':
            with as_user(approver):security.grant_member(approver,pid,owner.user_id,'viewer')
            with pytest.raises(FoundationError,match='opportunity consumed'):e.open_once(pid,cid,ExternalOpen(plan_sha256=cid,confirm_once=True))
            assert e.get(pid,cid)['state']=='failed' and e.get(pid,cid)['result'] is None
            return
        # Corrupt a private label and prove neither values nor metrics escape.
        with e._db() as db:
            raw=json.loads(db.execute('SELECT secret_labels FROM external_cases WHERE case_id=?',(cid,)).fetchone()[0]);raw['labels'][0]['actual']='PRIVATE_CORRUPTION'
            db.execute('UPDATE external_cases SET secret_labels=? WHERE case_id=?',(json.dumps(raw),cid))
        with pytest.raises(FoundationError,match='opportunity consumed') as err:e.open_once(pid,cid,ExternalOpen(plan_sha256=cid,confirm_once=True))
        assert 'PRIVATE_CORRUPTION' not in str(err.value);assert e.get(pid,cid)['state']=='failed' and e.get(pid,cid)['result'] is None
        with pytest.raises(FoundationError,match='already consumed'):e.open_once(pid,cid,ExternalOpen(plan_sha256=cid,confirm_once=True))
    with as_user(approver):
        with pytest.raises(FoundationError,match='Passing'):ExternalEvaluation(f).approve(pid,cid,ExternalApproval(result_sha256='0'*64,note='No approval',confirm=True))


def test_new_request_schemas():
    from pathlib import Path
    from timepilot.data_foundation.auto_study import AutoStudyRequest,AutoStudySubmission
    root=Path(__file__).resolve().parents[1]/'contracts/data_foundation'
    for n,c in [('raw_source_review',RawSourceReview),('raw_frozen_input',RawFrozenInput),('external_plan_input',ExternalPlanInput),('external_deposit',ExternalDeposit),('external_open',ExternalOpen),('external_approval',ExternalApproval),('auto_study_request',AutoStudyRequest),('auto_study_submission',AutoStudySubmission)]:
        assert json.loads((root/(n+'.schema.json')).read_text())==c.model_json_schema()
