"""Actual SciPy inference, independent numeric oracles, signed API and browser."""
from __future__ import annotations
import json
import math
import shutil
from pathlib import Path
import numpy as np
import pytest
from scipy import stats
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.statistical_analysis import METHODS, StatisticalTest, StatisticalRequest, run_test, adjust_family
from timepilot.distribution_profile import profile_values
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import AssetSemantic, FieldRule, content_sha
from timepilot.data_foundation.service import DataFoundationService
from test_data_foundation_v0411 import Project,Sources


def test_request(method,column='x',**kw):
    return StatisticalTest(method=method,column=column,design=METHODS[method]['design'],design_confirmed=True,
        design_note='Independent synthetic samples or genuine paired measurements; fixed hypothesis.',**kw)


# Prevent pytest from treating the reusable request factory as a test.
test_request.__test__=False


def metadata(values,categories=()):
    return {k:{'role':'category' if k in categories else 'measurement','numeric_allowed':k not in categories,'category_allowed':k in categories,
               'technical':False,'reviewed':True,'unit':'1'} for k in values}


def result(method,values,*,categories=(),column='x',**kw):
    r=run_test(test_request(method,column,**kw),values,metadata(values,categories))
    json.dumps(r,allow_nan=False)
    assert r['status']=='computed',r
    return r


@pytest.fixture(scope='module')
def sample():
    rng=np.random.default_rng(123)
    n=2400;x=rng.normal(2.,1.4,n);y=x*.2+rng.normal(1.,2.,n)
    return {'x':x,'y':y,'g':np.array(['A','B','C']*(n//3)),
            'a':np.array(['left','right']*(n//2)),'b':np.array(['N','N','N','Y','Y','Y']*(n//6)),
            'tail':1+rng.pareto(2.5,n)}


@pytest.mark.parametrize('method,oracle',[
    ('shapiro_wilk',stats.shapiro),('dagostino_k2',stats.normaltest),('jarque_bera',stats.jarque_bera)])
def test_normality_scipy(sample,method,oracle):
    x=sample['x'];r=result(method,{'x':x});expect=oracle(x)
    assert r['p_value']==pytest.approx(expect.pvalue) and r['statistic']==pytest.approx(expect.statistic)


def test_independent_chi_square_and_fisher():
    # Manual Pearson chi-square goodness-of-fit, with explicit fixed null.
    v={'cat':['A']*18+['B']*22+['C']*27+['D']*33}
    r=result('chi_square_gof',v,categories=('cat',),column='cat',expected_probabilities=dict.fromkeys('ABCD',.25))
    manual=sum((o-25)**2/25 for o in (18,22,27,33))
    assert r['statistic']==pytest.approx(manual) and r['p_value']==pytest.approx(stats.chi2.sf(manual,3))
    # A zero observed category is legal when its expected count is sufficient.
    r=result('chi_square_gof',{'cat':['A']*20},categories=('cat',),column='cat',expected_probabilities={'A':.5,'B':.5})
    assert r['observed']==[20,0] and r['statistic']==20
    tab=np.array([[40,10],[15,35]])
    vals={'a':['A']*50+['B']*50,'b':['Y']*40+['N']*10+['Y']*15+['N']*35}
    r=result('chi_square_independence',vals,categories=('a','b'),column='a',other_column='b')
    expected=np.outer(tab.sum(1),tab.sum(0))/tab.sum();stat=((tab-expected)**2/expected).sum()
    assert r['statistic']==pytest.approx(stat);assert r['effect']['value']==pytest.approx(math.sqrt(stat/tab.sum()))
    r=result('fisher_exact',vals,categories=('a','b'),column='a',other_column='b')
    assert r['p_value']==pytest.approx(stats.fisher_exact(tab).pvalue)
    # A sparse, separated table: finite exact p, undefined finite odds ratio.
    vals={'a':['A']*3+['B']*4,'b':['X']*3+['Y']*4}
    r=result('fisher_exact',vals,categories=('a','b'),column='a',other_column='b');assert r['statistic'] is None and r['effect']['value'] is None
    r=run_test(test_request('chi_square_independence','a',other_column='b'),vals,metadata(vals,('a','b')))
    assert r['status']=='not_applicable' and r['p_value'] is None


@pytest.mark.parametrize('method,oracle',[
    ('welch_t',lambda a,b:stats.ttest_ind(a,b,equal_var=False)),('mann_whitney_u',lambda a,b:stats.mannwhitneyu(a,b,method='asymptotic')),
    ('levene',lambda a,b:stats.levene(a,b,center='median')),('ks_two_sample',stats.ks_2samp)])
def test_two_group_methods(sample,method,oracle):
    vals={'x':sample['x'],'g':sample['g']};r=result(method,vals,categories=('g',),other_column='g',group_a='A',group_b='B')
    a=vals['x'][vals['g']=='A'];b=vals['x'][vals['g']=='B'];expect=oracle(a,b)
    assert r['n_used']==1600 and r['excluded_other_groups']==800
    assert r['statistic']==pytest.approx(expect.statistic);assert r['p_value']==pytest.approx(expect.pvalue)
    if method=='welch_t':
        assert r['effect']['value']==pytest.approx(a.mean()-b.mean())
        assert r['effect']['confidence_interval_95']==pytest.approx(list(expect.confidence_interval()))
        assert r['statistic']==pytest.approx((a.mean()-b.mean())/math.sqrt(a.var(ddof=1)/len(a)+b.var(ddof=1)/len(b)))


@pytest.mark.parametrize('method,oracle', [('anova_oneway',stats.f_oneway),('kruskal_wallis',stats.kruskal)])
def test_multiple_groups(sample,method,oracle):
    vals={'x':sample['x'],'g':sample['g']};r=result(method,vals,categories=('g',),other_column='g')
    expect=oracle(*[vals['x'][vals['g']==g] for g in 'ABC'])
    assert r['p_value']==pytest.approx(expect.pvalue) and r['statistic']==pytest.approx(expect.statistic)


@pytest.mark.parametrize('method,oracle', [('paired_t',stats.ttest_rel),('pearson_r',stats.pearsonr),('spearman_rho',stats.spearmanr),('wilcoxon_signed_rank',lambda a,b:stats.wilcoxon(a-b,method='approx'))])
def test_paired_methods(sample,method,oracle):
    vals={'x':sample['x'],'y':sample['y']};r=result(method,vals,other_column='y');expect=oracle(*vals.values())
    assert r['p_value']==pytest.approx(expect.pvalue) and r['statistic']==pytest.approx(expect.statistic)


def test_one_sample_t_manual_missing_and_invalid():
    vals={'x':[1,2,3,'',4,5]};r=result('one_sample_t',vals,reference_mean=2)
    assert r['n_used']==5 and r['excluded_missing']==1 and r['effect']['value']==1
    assert r['statistic']==pytest.approx((3-2)/(math.sqrt(2.5)/math.sqrt(5)))
    vals['x'][3]='not numeric';r=run_test(test_request('one_sample_t',reference_mean=2),vals,metadata(vals))
    assert r['status']=='not_applicable' and r['excluded_missing']==0


def test_tail_fit_reproducible_and_explicit_threshold(sample):
    vals={'tail':sample['tail']};r=result('pareto_tail_fit',vals,column='tail',threshold=1)
    assert r['survival_exponent']==pytest.approx(1/np.log(vals['tail']).mean())
    assert r['tail_count']==2400 and r['bootstrap_replicates']==399
    assert r['p_value']==result('pareto_tail_fit',vals,column='tail',threshold=1)['p_value']
    # Independent fixed-threshold exponential (not Pareto) example: the test has
    # power on this deterministic sample; do not promise rejection for all draws.
    rng=np.random.default_rng(7);vals={'tail':1+rng.exponential(1,2500)}
    bad=result('pareto_tail_fit',vals,column='tail',threshold=1)
    assert bad['p_value']<=.01
    for vals,threshold in [({'tail':[2]*100},1),({'tail':sample['tail']},1e50)]:
        rr=run_test(test_request('pareto_tail_fit','tail',threshold=threshold),vals,metadata(vals));assert rr['status']=='not_applicable'


def test_holm_family_and_contract():
    rows=[{'status':'computed','p_value':.01},{'status':'computed','p_value':.04},{'status':'not_applicable','p_value':None},{'status':'computed','p_value':.02}]
    got=adjust_family(rows,.05);assert [x.get('p_holm') for x in got]==pytest.approx([.04,.08,None,.06])
    assert [x.get('reject_null') for x in got]==[True,False,None,False]
    req=test_request('one_sample_t',reference_mean=0)
    with pytest.raises(ValueError):StatisticalRequest(tests=[req,req])
    with pytest.raises(ValueError):StatisticalTest(**{**req.model_dump(),'design_confirmed':False})
    with pytest.raises(ValueError):StatisticalTest(**{**req.model_dump(),'design':'paired_rows'})
    with pytest.raises(ValueError):test_request('chi_square_gof',expected_probabilities={'A':.1,'B':.2})
    with pytest.raises(ValueError):test_request('pareto_tail_fit',threshold=0)


def test_descriptive_histograms_and_tail():
    p=profile_values(list(range(1,100))+[10000],physical_type='number',role='measurement')
    d=p['distribution_details'];assert sum(d['histogram']['counts'])==100
    assert d['quantiles']['p99']==pytest.approx(np.quantile(list(range(1,100))+[10000],.99))
    assert d['tail']['top_1pct_sum_share']==pytest.approx(10000/(10000+sum(range(1,100))))
    p=profile_values(['rare','rare2']+['common']*48,role='category',physical_type='text',reviewed=True)
    f=p['frequency'];assert f['singleton_categories']==2 and f['rare_observation_share_le_5']==.04
    p=profile_values([0]*65963+[1]*7766,role='label',physical_type='integer',reviewed=True)
    assert p['frequency']['distinct']==2 and p['distribution_details']['tail'] is None and p['tukey']['status']=='not_applicable'
    p=profile_values(['001','002'],role='identifier',physical_type='string',reviewed=True);assert p['frequency'] is None
    p=profile_values([1,2,3],physical_type='number');assert p['statistics']['standard_error_iid']==pytest.approx(1/math.sqrt(3))


def build(tmp_path):
    catalog=Project(tmp_path);sources=Sources(tmp_path)
    sources.add('raw',[{'id':f'v{i:04}','value':str(i*.23+(i%7)*.19),'group':'A' if i%2==0 else 'B','other':str(i*.12+(i%5)*.3),'flag':'yes' if i%3 else 'no'} for i in range(100)])
    service=DataFoundationService(catalog,sources)
    sem=AssetSemantic(asset_id='raw',version_id='v1',shapes=['table'],grain='one independent sample',primary_key=['id'],availability='reviewed_static',confirmed=True,review_note='Independent synthetic sampling fixture',fields=[
        FieldRule(source_column='id',physical_type='string',semantic_type='identifier',status='confirmed'),
        FieldRule(source_column='value',physical_type='number',semantic_type='measurement',unit='1',status='confirmed'),
        FieldRule(source_column='group',physical_type='string',semantic_type='category',status='confirmed'),
        FieldRule(source_column='other',physical_type='number',semantic_type='measurement',unit='1',status='confirmed'),
        FieldRule(source_column='flag',physical_type='string',semantic_type='label',status='confirmed')])
    sig=service.register_semantic('a',sem)
    app=FastAPI();app.include_router(create_data_foundation_router(service));return service,sources,sem,sig,TestClient(app)


BASE='/api/v1/projects/a/data-foundation'
ENDPOINT=BASE+'/assets/raw/versions/v1/statistical-analysis'


def test_signed_api_roles_and_project_isolation(tmp_path):
    service,sources,sem,sig,client=build(tmp_path)
    req=StatisticalRequest(tests=[test_request('welch_t','value',other_column='group',group_a='A',group_b='B'),test_request('chi_square_independence','flag',other_column='group')])
    payload=req.model_dump(mode='json');response=client.post(ENDPOINT,json=payload);assert response.is_success,response.text
    report=response.json();assert report['rows_scanned']==100 and report['semantic_sha256']==sig['semantic_sha256']
    assert all(r['status']=='computed' for r in report['results']);digest=report.pop('analysis_sha256');assert digest==content_sha(report)
    assert len(client.get(BASE+'/statistical-methods').json()['methods'])==len(METHODS)
    ctx=client.get(ENDPOINT.replace('statistical-analysis','statistical-context')).json();assert ctx['revisions'][0]['semantic_sha256']==sig['semantic_sha256']
    assert client.post(ENDPOINT.replace('/projects/a/','/projects/b/'),json=payload).status_code==404
    assert client.post(ENDPOINT,json={'tests':[test_request('chi_square_gof','id',expected_probabilities={'A':.5,'B':.5}).model_dump(mode='json')]}).json()['results'][0]['status']=='not_applicable'
    assert client.post(ENDPOINT,json={'tests':[test_request('one_sample_t','not_real',reference_mean=0).model_dump(mode='json')]}).status_code==422
    assert client.post(ENDPOINT,json={**payload,'semantic_sha256':'f'*64}).status_code in (404,422)
    with service.catalog._db() as db:assert db.execute('select count(*) from df_task_views').fetchone()[0]==0
    # Multiple reviewed revisions cannot be silently chosen.
    sem2=sem.model_copy(update={'review_note':'Second independent review'});service.register_semantic('a',sem2)
    assert client.post(ENDPOINT,json=payload).status_code==422
    assert len(client.get(ENDPOINT.replace('statistical-analysis','statistical-context')).json()['revisions'])==2
    assert client.post(ENDPOINT,json={**payload,'semantic_sha256':sig['semantic_sha256']}).is_success
    sources.files['raw'][0].write_text('tampered',encoding='utf-8')
    assert client.post(ENDPOINT,json={**payload,'semantic_sha256':sig['semantic_sha256']}).status_code==422


def test_reviewed_temporal_inference_blocked(tmp_path):
    service,sources,_,_,client=build(tmp_path)
    rows=[{'device_id':'D','event_at':f'2026-01-{i:02d}T00:00:00Z','value':str(i)} for i in range(1,21)]
    sources.add('series',rows)
    sem=AssetSemantic(asset_id='series',version_id='v1',shapes=['panel'],grain='same device repeated observations',entity_key='device_id',entity_namespace='devices',event_time='event_at',known_at='event_at',time_zone='UTC',availability='known_time',confirmed=True,review_note='Repeated device observations',fields=[FieldRule(source_column=k,physical_type='number' if k=='value' else 'text',semantic_type='measurement' if k=='value' else 'identifier',status='confirmed') for k in rows[0]])
    service.register_semantic('a',sem)
    endpoint=ENDPOINT.replace('/raw/','/series/')
    response=client.post(endpoint,json={'tests':[test_request('one_sample_t','value',reference_mean=0).model_dump(mode='json')]})
    assert response.status_code==422 and 'time-dependent' in response.text


def test_composite_entity_key_does_not_prove_independence(tmp_path):
    service,sources,_,_,client=build(tmp_path)
    rows=[{'device':'D'+str(i%3),'observation':str(i),'value':str(i*.31)} for i in range(30)]
    sources.add('repeated',rows)
    sem=AssetSemantic(asset_id='repeated',version_id='v1',shapes=['table'],grain='repeated device observations without timestamps',entity_key='device',entity_namespace='devices',primary_key=['device','observation'],availability='reviewed_static',confirmed=True,review_note='Repeated device records',fields=[FieldRule(source_column=k,physical_type='number' if k=='value' else 'string',semantic_type='measurement' if k=='value' else 'identifier',status='confirmed') for k in rows[0]])
    service.register_semantic('a',sem)
    response=client.post(ENDPOINT.replace('/raw/','/repeated/'),json={'tests':[test_request('one_sample_t','value',reference_mean=0).model_dump(mode='json')]})
    assert response.status_code==422 and 'repeated observations' in response.text


def test_browser_statistical_analysis_real_backend(tmp_path):
    playwright=pytest.importorskip('playwright.sync_api');binary=shutil.which('chromium') or shutil.which('chromium-browser')
    if not binary:pytest.skip('System Chromium unavailable')
    *_,client=build(tmp_path)
    with playwright.sync_playwright() as p:
        browser=p.chromium.launch(executable_path=binary,headless=True,args=['--no-sandbox','--disable-dev-shm-usage'])
        try:
            page=browser.new_page();page.set_default_timeout(8000);page.set_content('<main id="stats"></main>')
            page.expose_binding('methods',lambda _:client.get(BASE+'/statistical-methods').json())
            page.expose_binding('context',lambda _:client.get(ENDPOINT.replace('statistical-analysis','statistical-context')).json())
            def execute(_,request):
                resp=client.post(ENDPOINT,json=request);assert resp.is_success,resp.text;return resp.json()
            page.expose_binding('execute',execute)
            path=Path(__file__).resolve().parents[1]/'src/timepilot/static/statistical-analysis-ui.js';page.add_script_tag(content=path.read_text())
            page.evaluate("TimePilotStatisticalAnalysis.mount(document.querySelector('#stats'),['id','value','group','other','flag'],()=>window.methods(),x=>window.execute(x),()=>window.context())")
            page.locator('[data-stat-open]').click();page.locator('[data-stat-method]').select_option('welch_t');assert len(page.locator('[data-stat-semantic]').input_value())==64;page.locator('[data-stat-column]').select_option('value');page.locator('[data-stat-other]').select_option('group')
            page.locator('[data-stat-group-a]').fill('A');page.locator('[data-stat-group-b]').fill('B');page.locator('[data-stat-confirm]').check();page.locator('[data-stat-note]').fill('Synthetic independent groups with a fixed comparison.')
            page.locator('[data-stat-add]').click();page.locator('[data-stat-method]').select_option('chi_square_independence');page.locator('[data-stat-column]').select_option('flag');page.locator('[data-stat-other]').select_option('group');page.locator('[data-stat-confirm]').check();page.locator('[data-stat-note]').fill('Independent synthetic rows with reviewed categorical values.')
            page.locator('[data-stat-add]').click();page.locator('[data-stat-run]').click();page.wait_for_function("document.querySelectorAll('[data-stat-result] details').length===2")
            assert 'Holm 校正' in page.locator('[data-stat-result]').inner_text();assert page.locator('[data-stat-export]').is_enabled()
        finally:browser.close()
