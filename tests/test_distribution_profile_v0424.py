import json
import math
from pathlib import Path
import shutil
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.distribution_profile import profile_values, tukey_reason
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.distributions import DistributionRequest, asset_distribution
from timepilot.data_foundation.service import DataFoundationService
from timepilot.data_foundation.contracts import AssetSemantic,FieldRule,content_sha
from test_data_foundation_v0411 import Project,Sources


def test_binary_screenshot_reconstruction_and_true_counts():
    p=profile_values([0]*65963+[1]*7766,role='label',physical_type='integer',reviewed=True)
    assert p['rows']==73729 and p['binary_counts']=={'0':65963,'1':7766}
    assert p['zero_rate']==pytest.approx(65963/73729)
    assert p['statistics']['mean']==pytest.approx(7766/73729)
    assert p['statistics']['std_population']==pytest.approx(math.sqrt((7766/73729)*(65963/73729)))
    assert p['statistics']['median']==p['statistics']['iqr']==0
    assert p['shape']=='binary_01' and p['tukey']['status']=='not_applicable'
    assert 'candidate_count' not in p['tukey']
    assert not any(x['code'] in ('right_skew','high_excess_kurtosis','tukey_candidates') for x in p['diagnostics'])


@pytest.mark.parametrize('values,kw,shape',[
    (['001','002','001'],{},'identity_or_time'),
    ([5]*80+[10]*20,{'physical_type':'number'},'two_valued'),
    ([0]*100,{'physical_type':'number'},'constant'),
    (['']*10,{'physical_type':'number'},'empty'),
    (['true','false']*20,{'physical_type':'boolean','role':'boolean','reviewed':True},'binary_01'),
    (['NaN','Inf','-Infinity','1e-9999'],{'physical_type':'number'},'invalid_numeric'),
    ([str(i) for i in range(30)],{'role':'identifier','physical_type':'integer','reviewed':True},'identity_or_time'),
])
def test_distribution_policy(values,kw,shape):
    p=profile_values(values,**kw);assert p['shape']==shape
    assert p['tukey']['status']=='not_applicable'
    json.dumps(p,allow_nan=False)


def test_continuous_and_sparse_independent_oracle():
    p=profile_values(list(range(40))+[10000],role='measurement',physical_type='number',reviewed=True)
    assert p['statistics']['q1']==pytest.approx(10) and p['statistics']['q3']==pytest.approx(30)
    assert p['tukey']['candidate_count']==1
    p=profile_values([0]*200+list(range(1,26)),physical_type='number')
    assert p['shape']=='sparse_numeric' and p['tukey']['reason']=='zero_iqr'
    assert p['zero_rate']==pytest.approx(200/225)
    p=profile_values([str(10**18+i) for i in range(4)],physical_type='number')
    assert p['numeric_distinct_count']==4 and p['statistics'] is None
    assert any(x['code']=='float_precision_loss' for x in p['diagnostics'])
    # Existing small but genuinely continuous fixture still supports descriptive fences.
    assert tukey_reason(role='numeric',count=11,distinct=11,invalid=0,iqr=10) is None


def build(tmp_path):
    catalog=Project(tmp_path);sources=Sources(tmp_path)
    sources.add('raw',[{'id':f'{i:05}','flag':str(int(i%10==0)),'temperature':str(i/10),'unconfirmed_code':f'{i:04}'} for i in range(100)])
    service=DataFoundationService(catalog,sources)
    sem=AssetSemantic(asset_id='raw',version_id='v1',shapes=['table'],grain='one row',primary_key=['id'],
      availability='reviewed_static',confirmed=True,review_note='Test fixture reviewed',fields=[
        FieldRule(source_column='id',physical_type='integer',semantic_type='measurement',status='confirmed'),
        FieldRule(source_column='flag',physical_type='integer',semantic_type='boolean',status='confirmed'),
        FieldRule(source_column='temperature',physical_type='number',semantic_type='measurement',status='confirmed',unit='Cel'),
        FieldRule(source_column='unconfirmed_code',physical_type='string',semantic_type='identifier',status='confirmed')])
    sig=service.register_semantic('a',sem)
    return service,sig


def test_signed_api_and_technical_fields(tmp_path):
    service,sig=build(tmp_path);app=FastAPI();app.include_router(create_data_foundation_router(service));client=TestClient(app)
    route='/api/v1/projects/{}/data-foundation/assets/raw/versions/v1/distribution-profile'
    req={'columns':['id','flag','temperature','unconfirmed_code'],'semantic_sha256':sig['semantic_sha256']}
    resp=client.post(route.format('a'),json=req);assert resp.status_code==200,resp.text
    result=resp.json();assert result['rows_scanned']==100
    assert result['fields'][0]['shape']=='identity_or_time' and result['fields'][0]['statistics'] is None
    assert result['fields'][1]['binary_counts']=={'0':90,'1':10}
    assert result['fields'][2]['unit']=='Cel'
    assert result['fields'][3]['shape']=='identity_or_time'
    digest=result.pop('profile_sha256');assert digest==content_sha(result)
    assert client.post(route.format('b'),json=req).status_code==404
    assert client.post(route.format('a'),json={'columns':['flag','flag']}).status_code==422
    assert client.post(route.format('a'),json={'columns':['not_there']}).status_code==422
    assert client.post(route.format('a'),json={'columns':['flag'],'semantic_sha256':'f'*64}).status_code in (404,422)
    with service.catalog._db() as db: assert db.execute('SELECT COUNT(*) FROM df_task_views').fetchone()[0]==0


def test_browser_distribution_real_api(tmp_path):
    playwright=pytest.importorskip('playwright.sync_api');binary=shutil.which('chromium') or shutil.which('chromium-browser')
    if not binary:pytest.skip('System Chromium absent')
    service,_=build(tmp_path);app=FastAPI();app.include_router(create_data_foundation_router(service));client=TestClient(app)
    def read(_source,columns):
        r=client.post('/api/v1/projects/a/data-foundation/assets/raw/versions/v1/distribution-profile',json={'columns':columns});assert r.is_success,r.text;return r.json()
    with playwright.sync_playwright() as p:
        browser=p.chromium.launch(executable_path=binary,headless=True,args=['--no-sandbox','--disable-dev-shm-usage'])
        try:
            page=browser.new_page();page.set_default_timeout(8000);page.set_content('<main id="profile"></main>');page.expose_binding('backend',read)
            page.add_script_tag(content=(Path(__file__).resolve().parents[1]/'src/timepilot/static/distribution-profile-ui.js').read_text())
            page.evaluate("TimePilotDistributionProfile.mount(document.querySelector('#profile'),['flag','temperature'],columns=>window.backend(columns))")
            page.get_by_role('button',name='分析字段').click();page.wait_for_function("document.querySelector('[data-profile-result]').textContent.includes('0/1 二值')")
            assert '不应被直接删除' in page.locator('[data-profile-result]').inner_text()
            assert 'Tukey 筛查不适用' in page.locator('[data-profile-result]').inner_text()
            page.locator('[data-profile-column]').select_option('temperature');page.get_by_role('button',name='分析字段').click();page.wait_for_function("document.querySelector('[data-profile-result]').textContent.includes('temperature')")
            assert 'Tukey 统计候选' in page.locator('[data-profile-result]').inner_text()
            assert page.get_by_role('img',name='等宽分箱直方图').is_visible()
            assert '右尾集中度' in page.locator('[data-profile-result]').inner_text()
            page.locator('[data-profile-column]').select_option(['flag','temperature']);page.get_by_role('button',name='分析字段').click()
            page.wait_for_function("document.querySelectorAll('[data-profile-overview] tbody tr').length===2")
            assert page.locator('[data-profile-overview] tbody').inner_text().count('temperature')==1
            assert '0/1 二值' in page.locator('[data-profile-overview] tbody').inner_text()
        finally:browser.close()
