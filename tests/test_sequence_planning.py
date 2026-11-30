"""Independent oracles, fixed calibration, common scoring rows and real UI/API."""
from __future__ import annotations
import json
from pathlib import Path
import shutil
import numpy as np
import pytest
from scipy import signal
from sklearn.linear_model import Ridge
from sklearn.preprocessing import StandardScaler
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.temporal_statistics import analyze_series
from timepilot.spectral_features import causal_spectral_features,welch_spectrum
from timepilot.data_foundation.sequence_forecast import SequenceRequest,run
from timepilot.data_foundation.sequence_planning import SequencePlanRequest,SequenceComparisonRequest,plan,compare
from timepilot.data_foundation.contracts import content_sha,FoundationError
from timepilot.data_foundation.api import create_data_foundation_router
from test_sequence_forecast import setup,t,x,y


def spectral_oracle(a):
    a=np.asarray(a,dtype=float)
    n=min(32,len(a));f,p=signal.welch(a,fs=1,window='hann',nperseg=n,noverlap=n//2,detrend='linear',scaling='density')
    f,p=f[1:],p[1:];mass=p/p.sum();pos=mass[mass>0]
    return [-np.sum(pos*np.log(pos))/np.log(len(mass)),mass[f<=.125].sum()]


def test_welch_and_robust_independent_values():
    a=20+np.sin(np.arange(96)*2*np.pi/12)+.1*np.cos(np.arange(96)*2*np.pi/4);a[45]+=20
    r={z['method']:z for z in analyze_series(a,['welch','robust_mad','cusum','block_bootstrap_mean'],block_length=6)}
    assert all(z['status']=='computed' for z in r.values()),r
    assert causal_spectral_features(a)==pytest.approx(spectral_oracle(a),rel=1e-12)
    f,p=signal.welch(a,fs=1,window='hann',nperseg=32,noverlap=16,detrend='linear',scaling='density')
    assert r['welch']['relative_power']==pytest.approx(p[1:]/p[1:].sum())
    med=np.median(a);mad=np.median(np.abs(a-med));ids=np.flatnonzero(np.abs(.6744897501960817*(a-med)/mad)>3.5)
    assert r['robust_mad']['candidate_indices']==ids.tolist() and 45 in ids
    n=len(a);rng=np.random.default_rng(42710);means=[]
    for _ in range(399):
        starts=rng.integers(0,n,size=(n+5)//6);inds=((starts[:,None]+np.arange(6))%n).ravel()[:n];means.append(np.mean(a[inds]))
    assert r['block_bootstrap_mean']['confidence_interval']==pytest.approx(np.quantile(means,[.025,.975]))
    assert r['block_bootstrap_mean']['p_value'] is None
    b=np.r_[np.tile([0.,1.],24),np.tile([9.,10.],24)]
    c=analyze_series(b,['cusum'])[0];assert c['split_after_count']==48 and c['before_mean']==pytest.approx(.5) and c['after_mean']==pytest.approx(9.5)
    json.dumps(r,allow_nan=False)


def test_degenerate_and_bootstrap_limits():
    with pytest.raises(ValueError,match='energy'):welch_spectrum(np.arange(32.))
    a=np.r_[np.zeros(30),[1,2,3,4,5,6]]
    r={z['method']:z for z in analyze_series(a,['robust_mad','block_bootstrap_mean'],block_length=12)}
    assert r['robust_mad']['status']=='not_applicable' and r['block_bootstrap_mean']['status']=='not_applicable'
    with pytest.raises(ValueError):causal_spectral_features([1]*15)


def test_plan_and_actual_common_evaluation(tmp_path):
    f,q,_=setup(tmp_path);req=SequencePlanRequest(template=q,calibration_as_of=t(54,3).isoformat())
    p=plan(f,'a','actual','v1',req)
    assert p['plan_sha256']==content_sha(p['plan_identity'])
    assert p['receipt_sha256']==content_sha({k:v for k,v in p.items() if k!='receipt_sha256'})
    assert 7 in p['shared_seasonal_candidates'],p['diagnostics']
    assert all(d['rows_used']==55 and d['max_available_at']<=t(54,3).isoformat() for d in p['diagnostics'])
    assert {'baseline','ridge_base','seasonal','ridge_window','ridge_spectral'}=={c['id'] for c in p['candidates']}
    c=compare(f,'a','actual','v1',SequenceComparisonRequest(plan=req,expected_plan_sha256=p['plan_sha256']))
    assert c['complete'],[(z['id'],z.get('reason')) for z in c['runs']]
    assert c['spectral_training_membership_equal'] is True
    scores=[z['mean_horizon_mae'] for z in c['development_ranking']];assert len(scores)==5 and scores==sorted(scores)
    assert scores[0]==pytest.approx(min(np.mean([m['mae'] for m in z['result']['metrics']]) for z in c['runs']))
    assert c['comparison_sha256']==content_sha({k:v for k,v in c.items() if k!='comparison_sha256'})
    for z in c['runs']:
        assert len(z['result']['forecasts'])==12
        assert all(m['n']==4 for m in z['result']['metrics'])
    augmented=next(z['result'] for z in c['runs'] if z['id']=='ridge_spectral');L=augmented['request']['context_steps']
    assert all(fit['input_width']==L+3+2 for fit in augmented['fits'])
    for origin in (56,64):
        def vector(k,e):
            a=[y(i,e) for i in range(k-L+1,k+1)];return a+[x(k+h) for h in [1,3,7]]+spectral_oracle(a)
        X=[vector(k,e) for k in range(L-1,origin-7+1) for e in range(2)]
        Y=[[y(k+h,e) for h in [1,3,7]] for k in range(L-1,origin-7+1) for e in range(2)]
        s=StandardScaler().fit(X);m=Ridge(alpha=1).fit(s.transform(X),Y)
        for e in range(2):
            rows=[r for r in augmented['forecasts'] if r['origin_at']==t(origin).isoformat() and r['entity']==f'00{e}']
            assert [r['prediction'] for r in rows]==pytest.approx(m.predict(s.transform([vector(origin,e)]))[0])
            assert list(rows[0]['spectral_features'].values())==pytest.approx(spectral_oracle([y(i,e) for i in range(origin-L+1,origin+1)]))
    with pytest.raises(FoundationError,match='Plan changed'):compare(f,'a','actual','v1',SequenceComparisonRequest(plan=req,expected_plan_sha256='0'*64))


def test_future_changes_cannot_change_calibration(tmp_path):
    a=tmp_path/'a';a.mkdir();b=tmp_path/'b';b.mkdir()
    f,q,_=setup(a);g,q2,_=setup(b,mutate_future=True)
    p=plan(f,'a','actual','v1',SequencePlanRequest(template=q,calibration_as_of=t(54,3).isoformat()))
    p2=plan(g,'a','actual','v1',SequencePlanRequest(template=q2,calibration_as_of=t(54,3).isoformat()))
    assert p['shared_lag_candidates']==p2['shared_lag_candidates'] and p['shared_seasonal_candidates']==p2['shared_seasonal_candidates']
    assert [d['series_sha256'] for d in p['diagnostics']]==[d['series_sha256'] for d in p2['diagnostics']]
    assert p['diagnostics'][0]['source_sha256']!=p2['diagnostics'][0]['source_sha256']
    with pytest.raises(FoundationError,match='strictly precede'):plan(f,'a','actual','v1',SequencePlanRequest(template=q,calibration_as_of=t(56).isoformat()))


def test_spectral_inference_no_future_y_and_request_validation(tmp_path):
    a=tmp_path/'a';a.mkdir();b=tmp_path/'b';b.mkdir()
    f,q,_=setup(a,inference=True);g,q2,_=setup(b,mutate_future=True)
    q=SequenceRequest.model_validate({**q.model_dump(),'context_steps':16,'spectral_features':True})
    q2=SequenceRequest.model_validate({**q2.model_dump(),'mode':'future_inference','models':['multioutput_ridge'],'origins':[t(64).isoformat()],'evaluation_as_of':None,'context_steps':16,'spectral_features':True})
    r=run(f,'a','actual','v1',q);r2=run(g,'a','actual','v1',q2)
    assert [z['prediction'] for z in r['forecasts']]==pytest.approx([z['prediction'] for z in r2['forecasts']])
    assert all('actual' not in z for z in r['forecasts'])
    with pytest.raises(ValueError):SequenceRequest.model_validate({**q.model_dump(),'context_steps':15})


def test_api_and_browser_real_plan_compare(tmp_path):
    playwright=pytest.importorskip('playwright.sync_api');binary=shutil.which('chromium') or shutil.which('chromium-browser')
    if not binary:pytest.skip('System Chromium absent')
    f,q,_=setup(tmp_path);app=FastAPI();app.include_router(create_data_foundation_router(f));client=TestClient(app)
    base='/api/v1/projects/a/data-foundation';end=base+'/assets/actual/versions/v1/'
    def call(path,payload):
        r=client.post(end+path,json=payload);assert r.is_success,r.text;return r.json()
    with playwright.sync_playwright() as p:
        browser=p.chromium.launch(executable_path=binary,headless=True,args=['--no-sandbox','--disable-dev-shm-usage'])
        try:
            page=browser.new_page();page.set_default_timeout(15000);page.set_content('<main id="seq"></main>')
            page.expose_binding('models',lambda _:client.get(base+'/sequence-models').json());page.expose_binding('context',lambda _:client.get(end+'sequence-context').json())
            page.expose_binding('plan',lambda _,payload:call('sequence-plan',payload));page.expose_binding('compare',lambda _,payload:call('sequence-comparison',payload))
            page.add_script_tag(content=(Path(__file__).resolve().parents[1]/'src/timepilot/static/sequence-forecast-ui.js').read_text())
            page.evaluate("TimePilotSequenceForecast.mount(document.querySelector('#seq'),()=>window.models(),()=>window.context(),()=>{},()=>{},()=>{},q=>window.plan(q),q=>window.compare(q))")
            page.locator('[data-seq-open]').click();page.locator('[data-seq-entities]').fill('000,001');page.locator('[data-seq-start]').fill(q.history_start_at);page.locator('[data-seq-origins]').fill(','.join(q.origins));page.locator('[data-seq-delay]').fill('7200');page.locator('[data-seq-window]').fill('10');page.locator('[data-seq-horizons]').fill('1,3,7');page.locator('[data-seq-eval]').fill(q.evaluation_as_of);page.locator('[data-seq-confirm]').check();page.get_by_text('统计诊断与自动候选比较',exact=True).click();page.locator('[data-seq-calibration]').fill(t(54,3).isoformat());page.locator('[data-seq-plan]').click();page.wait_for_function("!document.querySelector('[data-seq-compare]').disabled");page.locator('[data-seq-compare]').click();page.wait_for_function("document.querySelectorAll('[data-seq-comparison] tbody tr').length===15");assert '训练窗口签名一致' in page.locator('[data-seq-plan-result]').inner_text()
        finally:browser.close()


def test_plan_confirmation_ignores_report_roundoff_not_candidate_changes(tmp_path,monkeypatch):
    import timepilot.data_foundation.sequence_planning as planning
    f,q,_=setup(tmp_path);req=SequencePlanRequest(template=q,calibration_as_of=t(54,3).isoformat())
    a=plan(f,'a','actual','v1',req);original=planning.analyze
    def noisy(*args,**kwargs):
        r=original(*args,**kwargs)
        for method in r['results']:
            if method['method']=='periodogram':
                for peak in method.get('peaks',[]):peak['relative_power']+=1e-15
        r['analysis_sha256']=content_sha({k:v for k,v in r.items() if k!='analysis_sha256'})
        return r
    monkeypatch.setattr(planning,'analyze',noisy)
    b=plan(f,'a','actual','v1',req)
    assert a['plan_sha256']==b['plan_sha256']
    assert a['receipt_sha256']!=b['receipt_sha256']
    assert a['plan_identity']['external_identity']['source_sha256']==a['external_identity']['source_sha256']
    def changed(*args,**kwargs):
        r=original(*args,**kwargs)
        for method in r['results']:
            if method['method']=='periodogram':method['peaks']=[]
        return r
    monkeypatch.setattr(planning,'analyze',changed)
    assert plan(f,'a','actual','v1',req)['plan_sha256']!=a['plan_sha256']
    with pytest.raises(FoundationError,match='Plan changed'):
        compare(f,'a','actual','v1',SequenceComparisonRequest(plan=req,expected_plan_sha256=a['plan_sha256']))
