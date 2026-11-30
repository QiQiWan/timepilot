from datetime import datetime,timedelta,timezone
from pathlib import Path
import json
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sklearn.linear_model import Ridge
from sklearn.preprocessing import StandardScaler
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import AssetSemantic,FieldRule,FoundationError,content_sha
from timepilot.data_foundation.sequence_forecast import SequenceRequest,run,MODELS
from timepilot.data_foundation.service import DataFoundationService
from test_data_foundation_v0411 import Project,Sources

START=datetime(2023,1,1,tzinfo=timezone.utc)
def t(i,h=0):return START+timedelta(days=i,hours=h)
def y(i,e):return 30+e*4+.2*i+3*np.sin(i*2*np.pi/7)
def x(i):return 5+np.cos(i*2*np.pi/7)

def setup(tmp_path,*,inference=False,late=False,missing=False,mutate_future=False,wrong_scope=False):
    c=Project(tmp_path);s=Sources(tmp_path);f=DataFoundationService(c,s)
    rows=[]
    for e in range(2):
        for i in range(65 if inference else 80):
            if missing and i==63 and e==0:continue
            rows.append({'entity':f'00{e}','event':t(i).isoformat(),'known':t(i,1).isoformat(),'mature':t(i,24 if late and i==64 else 2).isoformat(),'value':str(y(i,e)+(100000 if mutate_future and i>64 else 0))})
    s.add('actual',rows)
    sem=AssetSemantic(asset_id='actual',version_id='v1',shapes=['panel'],grain='daily actual entity',record_mode='actual',entity_key='entity',entity_namespace='device',primary_key=['entity','event'],event_time='event',known_at='known',label_mature_at='mature',availability='known_time',time_zone='UTC',confirmed=True,review_note='Explicit reviewed observation and maturity',fields=[FieldRule(source_column=k,status='confirmed',physical_type='number' if k=='value' else 'string' if k=='entity' else 'datetime',semantic_type='label' if k=='value' else 'identifier' if k=='entity' else 'time',availability_role='postfact' if k=='value' else 'unspecified') for k in rows[0]])
    sha=f.register_semantic('a',sem)['semantic_sha256']
    ex=[]
    for i in range(82):
        # original plan and later revision; only original is known before the target
        for issue,val in [(t(i-20),x(i)),(t(i,1),999999.)]:
            ex.append({'target':t(i).isoformat(),'issued':issue.isoformat(),'known':issue.isoformat(),'weather':str(val)})
    s.add('plan',ex)
    es=AssetSemantic(asset_id='plan',version_id='v1',shapes=['external'],grain='global issued daily forecast',record_mode='forecast',event_time='target',issued_at='issued',known_at='known',primary_key=['target','issued'],availability='known_time',time_zone='UTC',confirmed=True,review_note='Reviewed global plan vintages',fields=[FieldRule(source_column=k,status='confirmed',physical_type='number' if k=='weather' else 'datetime',semantic_type='measurement' if k=='weather' else 'time',availability_role='future_known' if k=='weather' else 'unspecified') for k in ex[0]])
    esha=f.register_semantic('a',es)['semantic_sha256']
    req=SequenceRequest(semantic_sha256=sha,target='value',entities=['000','001'],history_start_at=t(0).isoformat(),origins=[t(64).isoformat()] if inference else [t(56).isoformat(),t(64).isoformat()],step_seconds=86400,decision_delay_seconds=7200,context_steps=10,horizons=[1,3,7],seasonal_period=7,models=['multioutput_ridge'] if inference else ['last_value','seasonal_naive','damped_holt','multioutput_ridge'],future={'asset_id':'plan','version_id':'v1','semantic_sha256':esha,'columns':['weather'],'scope':'entity' if wrong_scope else 'global'},mode='future_inference' if inference else 'development_backtest',evaluation_as_of=None if inference else t(79).isoformat(),confirm_development_only=not inference)
    return f,req,s


def test_panel_multioutput_backtest_against_manual(tmp_path):
    f,req,_=setup(tmp_path);r=run(f,'a','actual','v1',req)
    assert len(r['forecasts'])==2*2*4*3 and len(r['metrics'])==4*3
    assert all(m['n']==4 for m in r['metrics'])
    assert r['result_sha256']==content_sha({k:v for k,v in r.items() if k!='result_sha256'})
    for origin in (56,64):
        # Independent reconstruction of the pooled, mature, vintage-correct windows.
        xx=[];yy=[]
        for k in range(9,origin-7+1):
            for e in range(2):
                xx.append([y(i,e) for i in range(k-9,k+1)]+[x(k+h) for h in [1,3,7]])
                yy.append([y(k+h,e) for h in [1,3,7]])
        scaler=StandardScaler().fit(xx);model=Ridge(alpha=1).fit(scaler.transform(xx),yy)
        fit=next(z for z in r['fits'] if z['origin_at']==t(origin).isoformat());assert fit['train_windows']==len(xx)
        assert datetime.fromisoformat(fit['max_label_available_at'])<=t(origin,2)
        for e in range(2):
            pred=model.predict(scaler.transform([[y(i,e) for i in range(origin-9,origin+1)]+[x(origin+h) for h in [1,3,7]]]))[0]
            rows=[a for a in r['forecasts'] if a['origin_at']==t(origin).isoformat() and a['entity']==f'00{e}']
            ridge=[a for a in rows if a['model']=='multioutput_ridge'];assert [a['prediction'] for a in ridge]==pytest.approx(pred)
            assert all(datetime.fromisoformat(v['available_at'])<=t(origin,2) for a in ridge for v in a['future_x']+a['context'])
            assert [a['prediction'] for a in rows if a['model']=='seasonal_naive']==pytest.approx([y(origin-7+h,e) for h in [1,3,7]])
    for m in r['metrics']:
        errors=[a['prediction']-a['actual'] for a in r['forecasts'] if a['model']==m['model'] and a['horizon']==m['horizon']]
        assert m['mae']==pytest.approx(np.abs(errors).mean()) and m['rmse']==pytest.approx(np.sqrt(np.mean(np.square(errors))))


def test_future_inference_without_labels_and_mutation(tmp_path):
    a=tmp_path/'a';a.mkdir();b=tmp_path/'b';b.mkdir()
    f,req,_=setup(a,inference=True);r=run(f,'a','actual','v1',req)
    assert len(r['forecasts'])==6 and not r['metrics'] and all('actual' not in p for p in r['forecasts'])
    f2,req2,_=setup(b,mutate_future=True);req2=req2.model_copy(update={'mode':'future_inference','origins':[t(64).isoformat()],'models':['multioutput_ridge'],'evaluation_as_of':None,'confirm_development_only':False})
    r2=run(f2,'a','actual','v1',req2)
    assert [p['prediction'] for p in r['forecasts']]==pytest.approx([p['prediction'] for p in r2['forecasts']])
    assert r['source_sha256']!=r2['source_sha256']


@pytest.mark.parametrize('case,match',[('late','Incomplete or late'),('missing','Incomplete or late'),('wrong_scope','scope/namespace')])
def test_reject_bad_inputs(tmp_path,case,match):
    f,req,_=setup(tmp_path,inference=True,**{case:True})
    with pytest.raises(FoundationError,match=match):run(f,'a','actual','v1',req)


def test_api_and_validation(tmp_path):
    f,req,_=setup(tmp_path,inference=True);app=FastAPI();app.include_router(create_data_foundation_router(f));client=TestClient(app)
    prefix='/api/v1/projects/a/data-foundation';path=prefix+'/assets/actual/versions/v1/sequence-forecast'
    assert {m['id'] for m in client.get(prefix+'/sequence-models').json()['models']}==set(MODELS)
    response=client.post(path,json=req.model_dump(mode='json'));assert response.status_code==200,response.text
    assert len(response.json()['forecasts'])==6
    bad=req.model_dump(mode='json');bad['models']=['last_value','multioutput_ridge'];assert client.post(path,json=bad).status_code==422
    bad=req.model_dump(mode='json');bad['decision_delay_seconds']=86400;assert client.post(path,json=bad).status_code==422
    assert client.post(path.replace('/a/','/b/'),json=req.model_dump(mode='json')).status_code==404


def test_natural_month_dst_and_exact_targets(tmp_path):
    import calendar
    from zoneinfo import ZoneInfo
    from test_temporal_analysis import build
    f,base,rows=build(tmp_path,monthly=True,zone='America/New_York')
    req=SequenceRequest(semantic_sha256=base.semantic_sha256,target='value',entities=['0001','0002'],history_start_at=rows[0]['event'],origins=[rows[120]['event']],cadence='month_end',decision_delay_seconds=14400,context_steps=12,horizons=[1,3,12],models=['seasonal_naive','multioutput_ridge'],seasonal_period=12,mode='development_backtest',evaluation_as_of=base.as_of,confirm_development_only=True)
    r=run(f,'a','series','v1',req)
    assert len(r['forecasts'])==12
    for p in r['forecasts']:
        dt=datetime.fromisoformat(p['target_at']).astimezone(ZoneInfo('America/New_York'))
        assert dt.day==calendar.monthrange(dt.year,dt.month)[1] and dt.hour==0
        assert p['actual']==pytest.approx(float(rows[(60+p['horizon'])*2+int(p['entity']=='0002')]['value']))
    assert r['fits'][0]['train_windows']==2*(60-12-11+1)


def test_future_vintage_selection_as_of_and_missing(tmp_path):
    f,req,s=setup(tmp_path,inference=True)
    from timepilot.data_foundation.sequence_forecast import FutureBinding
    sem,_,_=f.semantic('a','plan','v1',req.future.semantic_sha256)
    # Latest issued at day 63: published/field-visible on day 65, so not usable
    # at origin 64. A day 62 issued revision is visible and must be selected.
    rows=[]
    for i in range(82):
        rows.append({'target':t(i).isoformat(),'issued':t(i-20).isoformat(),'known':t(i-20).isoformat(),'received':t(i-20).isoformat(),'field_clock':t(i-20).isoformat(),'weather':str(x(i))})
        if i==65:
            rows.append({'target':t(i).isoformat(),'issued':t(62).isoformat(),'known':t(62).isoformat(),'received':t(62,1).isoformat(),'field_clock':t(62,2).isoformat(),'weather':'11'})
            rows.append({'target':t(i).isoformat(),'issued':t(63).isoformat(),'known':t(63).isoformat(),'received':t(63,1).isoformat(),'field_clock':t(65).isoformat(),'weather':'99999'})
    s.add('vintage',rows)
    fields=[FieldRule(source_column=k,status='confirmed',physical_type='number' if k=='weather' else 'datetime',semantic_type='measurement' if k=='weather' else 'time',availability_role='future_known' if k=='weather' else 'unspecified',available_at_column='field_clock' if k=='weather' else None) for k in rows[0]]
    new=sem.model_copy(update={'asset_id':'vintage','fields':fields,'consumer_received_at':'received','availability_clock':'consumer_visible'})
    sig=f.register_semantic('a',new)['semantic_sha256'];q=req.model_copy(update={'future':FutureBinding(asset_id='vintage',version_id='v1',semantic_sha256=sig,columns=['weather'],scope='global')})
    result=run(f,'a','actual','v1',q)
    evidence=result['forecasts'][0]['future_x'][0]
    assert evidence['issued_at']==t(62).isoformat() and evidence['available_at']==t(62,2).isoformat()
    assert rows[evidence['source_row']-1]['weather']=='11'
    # Missing exact future X must block; cannot substitute historical/actual weather.
    rows=[row for row in rows if row['target']!=t(67).isoformat()];s.add('missing',rows)
    sig=f.register_semantic('a',new.model_copy(update={'asset_id':'missing'}))['semantic_sha256']
    q=q.model_copy(update={'future':FutureBinding(asset_id='missing',version_id='v1',semantic_sha256=sig,columns=['weather'],scope='global')})
    with pytest.raises(FoundationError,match='Missing issued future X'):run(f,'a','actual','v1',q)


def test_browser_forecast_real_api(tmp_path):
    import shutil
    playwright=pytest.importorskip('playwright.sync_api');binary=shutil.which('chromium') or shutil.which('chromium-browser')
    if not binary:pytest.skip('System Chromium absent')
    f,req,_=setup(tmp_path,inference=True);app=FastAPI();app.include_router(create_data_foundation_router(f));client=TestClient(app)
    base='/api/v1/projects/a/data-foundation';end=base+'/assets/actual/versions/v1/'
    with playwright.sync_playwright() as p:
        browser=p.chromium.launch(executable_path=binary,headless=True,args=['--no-sandbox','--disable-dev-shm-usage'])
        try:
            page=browser.new_page();page.set_default_timeout(15000);page.set_content('<main id="seq"></main>')
            page.expose_binding('models',lambda _:client.get(base+'/sequence-models').json());page.expose_binding('context',lambda _:client.get(end+'sequence-context').json())
            # Directory selection fixture, real reviewed semantic/API and numerical execution.
            page.expose_binding('assets',lambda _:{'assets':[{'asset_id':'plan','version_id':'v1','name':'Plan'}]})
            page.expose_binding('ext',lambda _,a,v:client.get(base+f'/assets/{a}/versions/{v}/sequence-context').json())
            def execute(_,q):
                response=client.post(end+'sequence-forecast',json=q);assert response.is_success,response.text;return response.json()
            page.expose_binding('execute',execute)
            page.add_script_tag(content=(Path(__file__).resolve().parents[1]/'src/timepilot/static/sequence-forecast-ui.js').read_text())
            page.evaluate("TimePilotSequenceForecast.mount(document.querySelector('#seq'),()=>window.models(),()=>window.context(),q=>window.execute(q),()=>window.assets(),(a,v)=>window.ext(a,v))")
            page.locator('[data-seq-open]').click();page.locator('[data-seq-mode]').select_option('future_inference');page.locator('[data-seq-entities]').fill('000,001');page.locator('[data-seq-start]').fill(req.history_start_at);page.locator('[data-seq-origins]').fill(req.origins[0]);page.locator('[data-seq-delay]').fill('7200');page.locator('[data-seq-window]').fill('10');page.locator('[data-seq-horizons]').fill('1,3,7');page.locator('[data-seq-model][value=last_value]').uncheck();page.locator('[data-seq-model][value=multioutput_ridge]').check();page.get_by_text('未来外生变量（多输出岭回归，可选）',exact=True).click();page.locator('[data-seq-assets]').click();page.locator('[data-seq-external]').select_option('0');page.locator('[data-seq-external-semantic]').select_option(req.future.semantic_sha256);page.locator('[data-seq-external-column][value=weather]').check();page.locator('[data-seq-run]').click();page.wait_for_function("document.querySelectorAll('[data-seq-predictions] tbody tr').length===6")
            assert page.locator('[data-seq-export]').is_enabled();assert not page.locator('[data-seq-metrics]').count();assert '未来预测' in page.locator('[data-seq-result]').inner_text()
        finally:browser.close()


def test_historical_multivariate_field_clock_and_manual_fit(tmp_path):
    f,req,s=setup(tmp_path,inference=True)
    sem,_,_=f.semantic('a','actual','v1',req.semantic_sha256)
    def m(i,e):return (i%5)*.7+e+2
    def make(late=False):
        return [{'entity':f'00{e}','event':t(i).isoformat(),'known':t(i,1).isoformat(),'mature':t(i,2).isoformat(),'value':str(y(i,e)),
                 'measurement':str(m(i,e)),'field_clock':t(i,24 if late and i==64 and e==0 else 1).isoformat()} for e in range(2) for i in range(65)]
    fields=[*sem.fields,FieldRule(source_column='measurement',status='confirmed',semantic_type='measurement',physical_type='number',availability_role='observed',available_at_column='field_clock',unit='A'),FieldRule(source_column='field_clock',status='confirmed',semantic_type='time',physical_type='datetime')]
    s.add('multi',make());sig=f.register_semantic('a',sem.model_copy(update={'asset_id':'multi','fields':fields}))['semantic_sha256']
    req=req.model_copy(update={'semantic_sha256':sig,'historical_columns':['measurement']})
    r=run(f,'a','multi','v1',req)
    assert r['fits'][0]['input_width']==23 and r['historical_units']=={'measurement':'A'}
    xx=[];yy=[]
    for k in range(9,58):
        for e in range(2):
            xx.append([y(i,e) for i in range(k-9,k+1)]+[m(i,e) for i in range(k-9,k+1)]+[x(k+h) for h in [1,3,7]])
            yy.append([y(k+h,e) for h in [1,3,7]])
    sc=StandardScaler().fit(xx);model=Ridge(alpha=1).fit(sc.transform(xx),yy)
    for e in range(2):
        expected=model.predict(sc.transform([[y(i,e) for i in range(55,65)]+[m(i,e) for i in range(55,65)]+[x(64+h) for h in [1,3,7]]]))[0]
        ps=[p for p in r['forecasts'] if p['entity']==f'00{e}'];assert [p['prediction'] for p in ps]==pytest.approx(expected)
        assert len(ps[0]['historical_x'])==10
    s.add('late',make(late=True));sig=f.register_semantic('a',sem.model_copy(update={'asset_id':'late','fields':fields}))['semantic_sha256']
    with pytest.raises(FoundationError,match='Missing or late historical X'):run(f,'a','late','v1',req.model_copy(update={'semantic_sha256':sig}))


def test_standardized_telemetry_to_native_sequence(tmp_path):
    import csv,io
    from uuid import uuid5,NAMESPACE_URL
    from timepilot.enterprise_contract.catalog import get_template
    from timepilot.worker_runtime import build_worker_runtime
    from timepilot.projects import ProjectCreate
    from timepilot.generic_assets import PublishGeneral
    from timepilot.data_foundation.standardization import StandardizationPlan
    from timepilot.data_foundation.standardization_jobs import StandardizationJobs,ConfirmPreview
    from test_standardized_model_v0421 import TypedNative
    contract=get_template('equipment_telemetry');contract['status']='active'
    contract['governance'].update(approval_status='approved',change_ticket='SYNTHETIC-ONLY',approvals=[dict(role=r,reviewer_id='test-'+r,approved_at='2026-01-01T00:00:00Z',evidence_ref='synthetic-test') for r in ('business_owner','technical_owner')])
    rows=[]
    for i in range(65):
        for e in range(2):
            rows.append(dict(source_record_id=f'{i:03}-{e}',source_system='MES',equipment_id=f'00{e}',temperature_c=f'{y(i,e):.4f}',vibration_mm_s=f'{x(i)+e:.4f}',event_at=t(i).isoformat(),published_at=t(i,1).isoformat(),ingested_at=t(i,2).isoformat()))
    runtime=build_worker_runtime('publication',home=tmp_path)
    try:
        catalog=runtime.services['projects'];pid=catalog.create(ProjectCreate(name='Synthetic sequence telemetry'))['id']
        pub=runtime.services['publication_jobs'].service;fake=TypedNative(tmp_path);pub.native=fake;pub.platform.native=fake
        buf=io.StringIO(newline='');w=csv.DictWriter(buf,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
        imp=catalog.imports.ingest(io.BytesIO(buf.getvalue().encode()),'telemetry.csv');iid=imp['import_id'];cid=imp['candidates'][0]['candidate_id'];catalog.attach_import(pid,iid)
        raw=pub.publish(pid,iid,cid,PublishGeneral(name='Raw telemetry',confirm=True));aid=str(uuid5(NAMESPACE_URL,'timepilot-asset:'+pid+':'+iid+':'+cid))
        f=DataFoundationService(catalog,pub.platform);jobs=StandardizationJobs(f)
        spec=StandardizationPlan(asset_id=aid,version_id=raw['meta']['version_id'],contract=contract,column_map={q['name']:q['name'] for q in contract['fields']},source_units={'temperature_c':'Cel','vibration_mm_s':'mm/s'},entity_key_hint='equipment_id',review_note='Synthetic approval only')
        p=jobs.submit_preview(pid,spec);assert jobs.work_once();p=jobs.get(pid,p['job_id']);assert p['status']=='succeeded' and p['result']['status']=='passed',p
        q=jobs.submit_publish(pid,ConfirmPreview(preview_job_id=p['job_id'],confirm=True));assert jobs.work_once();q=jobs.get(pid,q['job_id']);assert q['status']=='succeeded',q
        receipt=q['result'];sem,_,_=f.semantic(pid,receipt['asset_id'],receipt['version_id'],receipt['semantic_sha256']);assert sem.record_mode=='observed' and sem.availability_clock=='consumer_visible'
        req=SequenceRequest(semantic_sha256=receipt['semantic_sha256'],target='temperature_c',historical_columns=['vibration_mm_s'],entities=['000','001'],history_start_at=t(0).isoformat(),origins=[t(64).isoformat()],step_seconds=86400,decision_delay_seconds=7200,context_steps=10,horizons=[1,3,7],models=['multioutput_ridge'],mode='future_inference')
        out=run(f,pid,receipt['asset_id'],receipt['version_id'],req)
        assert len(out['forecasts'])==6 and out['unit']=='Cel' and out['historical_units']=={'vibration_mm_s':'mm/s'}
        assert out['source_sha256']==f._source(pid,receipt['asset_id'],receipt['version_id'])['version']['data_sha256']
        assert out['fits'][0]['input_width']==20 and out['fits'][0]['train_windows']==98
        assert {r['entity'] for r in out['forecasts']}=={'000','001'}
    finally:runtime.close()


def test_backtest_rejects_missing_evaluation_targets(tmp_path):
    f,req,_=setup(tmp_path,inference=True)
    req=SequenceRequest.model_validate({**req.model_dump(mode='json'),'mode':'development_backtest','models':['last_value'],'future':None,'confirm_development_only':True,'evaluation_as_of':t(79).isoformat()})
    with pytest.raises(FoundationError,match='Incomplete/missing/late backtest target'):run(f,'a','actual','v1',req)


def test_no_duplicate_timestamp_merge(tmp_path):
    from test_temporal_analysis import build
    f,base,rows=build(tmp_path,duplicate=True)
    req=SequenceRequest(semantic_sha256=base.semantic_sha256,target='value',entities=['0001'],history_start_at=rows[0]['event'],origins=[rows[80]['event']],step_seconds=86400,decision_delay_seconds=14400,context_steps=12,horizons=[1,3],models=['last_value'],mode='future_inference')
    with pytest.raises(FoundationError,match='Duplicate actual entity/time'):run(f,'a','series','v1',req)
