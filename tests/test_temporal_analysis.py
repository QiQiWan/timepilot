"""Independent series oracles, signed clocks, natural months and browser/API."""
from __future__ import annotations
import calendar
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
from zoneinfo import ZoneInfo
import numpy as np
import pytest
from scipy import signal
from statsmodels.tsa.stattools import acf,pacf,adfuller,kpss
from statsmodels.stats.diagnostic import acorr_ljungbox
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.temporal_statistics import METHODS,analyze_series
from timepilot.data_foundation.temporal_analysis import TemporalAnalysisRequest,analyze
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import AssetSemantic,FieldRule,FoundationError,content_sha
from timepilot.data_foundation.service import DataFoundationService
from test_data_foundation_v0411 import Project,Sources


def test_all_series_methods_against_independent_calculation():
    rng=np.random.default_rng(42);x=15+3*np.sin(2*np.pi*np.arange(240)/12)+rng.normal(0,.25,240)
    out={r['method']:r for r in analyze_series(x,list(METHODS),max_lag=12,seasonal_period=12)}
    assert all(r['status']=='computed' for r in out.values()),out
    a=x-x.mean(); manual=[np.dot(a[:len(a)-k],a[k:])/np.dot(a,a) for k in range(13)]
    assert out['acf']['values']==pytest.approx(manual,abs=1e-12)
    assert out['pacf']['values']==pytest.approx(pacf(x,nlags=12,method='ywm'),abs=1e-10)
    q=len(x)*(len(x)+2)*sum(manual[k]**2/(len(x)-k) for k in range(1,13))
    assert out['ljung_box']['statistic']==pytest.approx(q)
    assert out['ljung_box']['p_value']==pytest.approx(acorr_ljungbox(x,lags=[12]).iloc[0]['lb_pvalue'])
    adf=adfuller(x,maxlag=12,regression='c',autolag='AIC');assert out['adf']['statistic']==pytest.approx(adf[0]);assert out['adf']['used_lag']==adf[2]
    k=kpss(x,regression='c',nlags=12);assert out['kpss']['statistic']==pytest.approx(k[0]);assert out['kpss']['p_value']==k[1]
    assert out['periodogram']['peaks'][0]['period_steps']==pytest.approx(12)
    freq,power=signal.periodogram(x,fs=1,detrend='linear',window='boxcar',scaling='spectrum')
    assert out['periodogram']['relative_power']==pytest.approx(power[1:]/sum(power[1:]))
    stl=out['stl'];assert np.array(stl['trend'])+stl['seasonal']+stl['residual']==pytest.approx(x)
    assert np.std(stl['residual'])<np.std(x)*.2
    assert stl['retrospective_only'] and all(out[m]['p_value'] is None for m in ('acf','pacf','periodogram','stl'))
    json.dumps(out,allow_nan=False)


def test_constant_insufficient_lag_and_kpss_bound():
    assert all(r['status']=='not_applicable' and r['p_value'] is None for r in analyze_series([1.]*100,list(METHODS),max_lag=12,seasonal_period=12))
    r=analyze_series(np.arange(16.),['pacf','stl','adf','periodogram'],max_lag=12,seasonal_period=12)
    assert all(x['status']=='not_applicable' for x in r)
    with pytest.raises(ValueError):analyze_series([1.,float('nan')]*10,['acf'])
    x=np.arange(240.)+np.random.default_rng(10).normal(size=240)
    r=analyze_series(x,['kpss'],max_lag=12,alpha=.001)[0];assert r['p_value_bound']=='upper' and r['reject_null'] is None
    r=analyze_series(np.random.default_rng(10).normal(size=240),['kpss'],max_lag=12,alpha=.15)[0];assert r['p_value_bound']=='lower' and r['reject_null'] is None


def build(tmp_path,*,late_middle=False,duplicate=False,missing=False,monthly=False,label=False,zone="UTC"):
    c=Project(tmp_path);sources=Sources(tmp_path);rows=[];rng=np.random.default_rng(13)
    start=datetime(2020,1,1,tzinfo=timezone.utc);length=96 if monthly else 120
    for i in range(length):
        if monthly:
            year,month=2020+i//12,i%12+1;event=datetime(year,month,calendar.monthrange(year,month)[1],tzinfo=ZoneInfo(zone))
        else:event=start+timedelta(days=i)
        for entity in ('0001','0002'):
            publication=event+timedelta(hours=2)
            if entity=='0001' and (i==20 and late_middle):publication=event+timedelta(days=5000)
            if entity=='0001' and i==length-1 and not monthly:publication=event+timedelta(days=5)
            mature=publication+timedelta(hours=1)
            value=(20+5*np.sin(i*2*np.pi/12)+rng.normal(0,.12)) if entity=='0001' else 10000+i
            rows.append({'id':f'{entity}-{i}','device':entity,'event':event.isoformat(),'known':publication.isoformat(),'mature':mature.isoformat(),'value':'' if missing and i==8 and entity=='0001' else str(value)})
    if duplicate:rows.append({**rows[8],'id':'duplicate'})
    sources.add('series',rows)
    sem=AssetSemantic(asset_id='series',version_id='v1',shapes=['panel'],grain='entity per period',record_mode='observed',primary_key=['id'],entity_key='device',entity_namespace='device',event_time='event',known_at='known',label_mature_at='mature' if label else None,time_zone=zone,availability='known_time',confirmed=True,review_note='Reviewed synthetic actual observations and clocks',fields=[FieldRule(source_column=k,semantic_type=('label' if label else 'measurement') if k=='value' else 'time' if k in ('event','known','mature') else 'identifier',physical_type='number' if k=='value' else 'text',status='confirmed',availability_role=('postfact' if label else 'observed') if k=='value' else 'unspecified',unit='1' if k=='value' else None) for k in rows[0]])
    f=DataFoundationService(c,sources);sig=f.register_semantic('a',sem)['semantic_sha256']
    cutoff=(datetime.fromisoformat(rows[-1 if not duplicate else -2]['event'])+timedelta(hours=4)).isoformat()
    req=TemporalAnalysisRequest(semantic_sha256=sig,column='value',entity_value='0001',as_of=cutoff,cadence='month_end' if monthly else 'fixed_seconds',step_seconds=None if monthly else 86400,max_lag=12,seasonal_period=12,methods=list(METHODS))
    return f,req,rows


def test_signed_as_of_entity_and_signature(tmp_path):
    f,req,rows=build(tmp_path,label=True);r=analyze(f,'a','series','v1',req)
    assert r['rows_used']==119 and r['excluded']['other_entity']==120
    assert r['excluded']['immature_label']==1
    assert all(x['source_row']%2==1 for x in r['source_rows'])
    assert all(datetime.fromisoformat(x['available_at'])<=datetime.fromisoformat(req.as_of) for x in r['source_rows'])
    assert r['observed_values']==pytest.approx([float(row['value']) for row in rows[::2][:-1]])
    assert all(item['status']=='computed' for item in r['results'])
    assert r['analysis_sha256']==content_sha({k:v for k,v in r.items() if k!='analysis_sha256'})
    app=FastAPI();app.include_router(create_data_foundation_router(f));client=TestClient(app)
    endpoint='/api/v1/projects/{}/data-foundation/assets/series/versions/v1/temporal-analysis';payload=req.model_dump(mode='json')
    assert client.post(endpoint.format('b'),json=payload).status_code==404
    assert client.post(endpoint.format('a'),json={**payload,'entity_value':None}).status_code==422
    assert client.post(endpoint.format('a'),json={**payload,'column':'id'}).status_code==422
    assert client.post(endpoint.format('a'),json={**payload,'semantic_sha256':'f'*64}).status_code==404
    assert client.get('/api/v1/projects/a/data-foundation/temporal-methods').json()['backend_available']
    # Source mutation fails before analysis.
    path=f._source('a','series','v1')['path'];path.write_text(path.read_text()+'\n')
    assert client.post(endpoint.format('a'),json=payload).status_code==422


@pytest.mark.parametrize('case',['late_middle','duplicate','missing'])
def test_no_silent_gap_compression_or_duplicate_merge(tmp_path,case):
    f,req,_=build(tmp_path,**{case:True})
    with pytest.raises(FoundationError,match='时间轴|无效数值'):analyze(f,'a','series','v1',req)


def test_calendar_months_not_30_days(tmp_path):
    f,req,_=build(tmp_path,monthly=True);r=analyze(f,'a','series','v1',req)
    assert r['rows_used']==96
    assert next(m for m in r['results'] if m['method']=='periodogram')['peaks'][0]['period_steps']==pytest.approx(12)
    fixed=TemporalAnalysisRequest.model_validate({**req.model_dump(),'cadence':'fixed_seconds','step_seconds':30*86400})
    with pytest.raises(FoundationError,match='时间轴'):analyze(f,'a','series','v1',fixed)


def test_browser_temporal_real_api(tmp_path):
    playwright=pytest.importorskip('playwright.sync_api');binary=shutil.which('chromium') or shutil.which('chromium-browser')
    if not binary:pytest.skip('System Chromium absent')
    f,req,_=build(tmp_path,monthly=True);app=FastAPI();app.include_router(create_data_foundation_router(f));client=TestClient(app)
    base='/api/v1/projects/a/data-foundation';end=base+'/assets/series/versions/v1/'
    with playwright.sync_playwright() as p:
        browser=p.chromium.launch(executable_path=binary,headless=True,args=['--no-sandbox','--disable-dev-shm-usage'])
        try:
            page=browser.new_page();page.set_default_timeout(12000);page.set_content('<main id="stats"></main>')
            page.expose_binding('methods',lambda _:client.get(base+'/temporal-methods').json())
            page.expose_binding('context',lambda _:client.get(end+'statistical-context').json())
            def execute(_,request):
                r=client.post(end+'temporal-analysis',json=request);assert r.is_success,r.text;return r.json()
            page.expose_binding('execute',execute)
            page.add_script_tag(content=(Path(__file__).resolve().parents[1]/'src/timepilot/static/temporal-analysis-ui.js').read_text())
            page.evaluate("TimePilotTemporalAnalysis.mount(document.querySelector('#stats'),['id','value'],()=>window.methods(),x=>window.execute(x),()=>window.context())")
            page.locator('[data-temporal-open]').click();page.locator('[data-temporal-column]').select_option('value');page.locator('[data-temporal-entity]').fill('0001');page.locator('[data-temporal-cutoff]').fill(req.as_of);page.locator('[data-temporal-cadence]').select_option('month_end');page.locator('[data-temporal-method][value=stl]').check();page.locator('[data-temporal-period]').fill('12');page.locator('[data-temporal-run]').click();page.wait_for_function("document.querySelectorAll('[data-temporal-method-result]').length===4")
            assert page.locator('[data-temporal-export]').is_enabled();assert '96 / 192' in page.locator('[data-temporal-result]').inner_text()
            page.locator('[data-temporal-method-result]').last.locator('summary').click();assert page.get_by_role('img',name='季节项').is_visible()
        finally:browser.close()


def test_profile_reuses_reviewed_semantic_and_temporal_hints(tmp_path):
    from timepilot.data_foundation.distributions import asset_distribution,DistributionRequest
    f,req,_=build(tmp_path)
    doc=asset_distribution(f,'a','series','v1',DistributionRequest(columns=['value','device']))
    assert doc['semantic_sha256']==req.semantic_sha256 and doc['inference_scope']=='reviewed_dependent'
    assert doc['fields'][0]['statistics']['standard_error_iid'] is None
    assert [x['method'] for x in doc['fields'][0]['analysis_hints']]==['temporal_analysis']
    assert not doc['fields'][1]['analysis_hints']
    sem=f.semantic('a','series','v1',req.semantic_sha256)[0]
    f.register_semantic('a',sem.model_copy(update={'review_note':'Second reviewed version; do not silently choose'}))
    doc=asset_distribution(f,'a','series','v1',DistributionRequest(columns=['value']))
    assert doc['inference_scope']=='ambiguous_semantics' and not doc['fields'][0]['analysis_hints']


def test_calendar_local_timezone_leap_year_and_dst(tmp_path):
    f,req,_=build(tmp_path,monthly=True,zone='America/New_York');r=analyze(f,'a','series','v1',req)
    assert r['rows_used']==96 and r['time_zone']=='America/New_York'
    times=[datetime.fromisoformat(t).astimezone(ZoneInfo('America/New_York')) for t in r['time_axis']]
    assert all(t.hour==0 and t.day==calendar.monthrange(t.year,t.month)[1] for t in times)
    assert any(t.month==2 and t.day==29 for t in times)
    assert len({t.utcoffset() for t in times})==2


def test_single_series_consumer_revision_and_field_clocks(tmp_path):
    c=Project(tmp_path);sources=Sources(tmp_path);start=datetime(2026,1,1,tzinfo=timezone.utc);rows=[]
    for i in range(65):
        t=start+timedelta(days=i);latest=t+timedelta(hours=4 if i<64 else 48)
        rows.append({'event':t.isoformat(),'known':(t+timedelta(hours=1)).isoformat(),'received':(t+timedelta(hours=2)).isoformat(),'revision':(t+timedelta(hours=3)).isoformat(),'field_clock':latest.isoformat(),'x':str(i%7+i/30)})
    sources.add('single',rows)
    sem=AssetSemantic(asset_id='single',version_id='v1',shapes=['series'],grain='daily observed',record_mode='observed',primary_key=['event'],event_time='event',known_at='known',consumer_received_at='received',revision_known_at='revision',availability_clock='consumer_visible',availability='known_time',time_zone='UTC',confirmed=True,review_note='Reviewed source, consumer and revision evidence',fields=[FieldRule(source_column=k,status='confirmed',semantic_type='measurement' if k=='x' else 'time',physical_type='number' if k=='x' else 'datetime',available_at_column='field_clock' if k=='x' else None) for k in rows[0]])
    f=DataFoundationService(c,sources);sig=f.register_semantic('a',sem)['semantic_sha256']
    req=TemporalAnalysisRequest(semantic_sha256=sig,column='x',start_at=(start+timedelta(days=10)).isoformat(),as_of=(start+timedelta(days=64,hours=5)).isoformat(),step_seconds=86400,methods=['acf'],max_lag=7)
    r=analyze(f,'a','single','v1',req)
    assert r['rows_used']==54 and r['excluded']=={'other_entity':0,'outside_interval':10,'not_yet_visible':1,'immature_label':0}
    assert r['source_rows'][0]['source_row']==11
    assert r['source_rows'][-1]['available_at']==rows[63]['field_clock']
