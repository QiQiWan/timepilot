"""SCDC v1.2 real project-scoped template and source-column review."""
from __future__ import annotations
import copy,json,tempfile
from pathlib import Path
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.enterprise_contract.catalog import get_template,list_templates,recommend_templates
from timepilot.enterprise_contract import inspect_enterprise_contract
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.service import DataFoundationService
from test_data_foundation_v0410 import Project,Sources


def test_local_catalog_has_current_unapproved_templates():
    all_templates=list_templates(limit=100)
    assert all_templates['total']==79
    assert all_templates['approval_state']=='all_templates_unapproved'
    assert len({x['domain'] for x in all_templates['items']})==20
    assert all(x['status']=='draft' for x in all_templates['items'])
    doc=get_template('purchase_order_line')
    assert doc['schema_version']=='scdc-1.2'
    assert doc['governance']['approvals']==[]
    doc['status']='active'
    assert get_template('purchase_order_line')['status']=='draft'


def test_bad_template_id_and_unknown_domain():
    for name in ('../etc/passwd','a/../../../secret','', 'NON_SAFETY'):
        with pytest.raises(KeyError):get_template(name)
    assert list_templates(domain='nonexistent')['total']==0
    with pytest.raises(ValueError):list_templates(limit=10000)


def test_mapping_suggestion_is_not_approval():
    sample=['vendor_id','material_code','price','publish_time','receive_time','row_id','source_system','event_time']
    recommendation=recommend_templates(sample)
    assert recommendation['auto_confirm'] is False
    item=next(x for x in recommendation['items'] if x['template_id']=='material_price_observation')
    assert item['matched_fields']['material_id']=='material_code'
    assert item['matched_fields']['unit_price']=='price'
    assert item['human_review_required'] is True


def test_scdc_v12_preview_column_map_and_clock_block():
    contract=get_template('material_price_observation')
    source=['row_id','source_system','material_code','vendor_id','price','event_time','publish_time','receive_time']
    mapping={'source_record_id':'row_id','material_id':'material_code','supplier_id':'vendor_id',
             'unit_price':'price','event_at':'event_time','published_at':'publish_time','ingested_at':'receive_time'}
    result=inspect_enterprise_contract(contract,asset_id='a1',version_id='v1',source_columns=source,
             source_sha256='a'*64,column_map=mapping)
    assert result['status']=='blocked' # draft + consumer-visible clock
    assert result['can_auto_confirm'] is False
    assert result['semantic_proposal'] is None # new required price columns are absent
    assert result['mapping_coverage']['matched']==8
    assert result['mapping_coverage']['total']==12
    assert set(result['mapping_coverage']['missing'])=={'original_currency','original_price_uom','price_basis','tax_basis'}
    assert result['field_mapping']['published_at']=='publish_time'
    assert any('max(' in x for x in result['next_actions'])
    assert len(result['standards_profile_sha256'])==64


def test_mapping_two_fields_to_one_source_is_blocked():
    c=get_template('inventory_snapshot')
    cols=[x['name'] for x in c['fields']]
    result=inspect_enterprise_contract(c,asset_id='a',version_id='1',source_columns=cols,
          source_sha256='0'*64,column_map={'onhand_qty':'reserved_qty'})
    assert result['status']=='blocked'
    assert any('same source column' in x for x in result['issues'])


def test_unrecognized_mapping_key_is_rejected():
    c=get_template('material_master')
    with pytest.raises(ValueError,match='unknown enterprise fields'):
        inspect_enterprise_contract(c,asset_id='a',version_id='1',source_columns=['source_record_id'],
                                     source_sha256='1'*64,column_map={'unknown':'data'})


def _client(tmp_path):
    projects=Project(tmp_path);sources=Sources(tmp_path)
    sources.add('price_asset',[{'row_id':'r1','source_system':'ERP','material_code':'M1',
        'vendor_id':'S1','price':'12.50','event_time':'2026-10-01T00:00:00Z',
        'publish_time':'2026-10-02T00:00:00Z','receive_time':'2026-10-03T00:00:00Z'}],pid='project-a')
    svc=DataFoundationService(projects,sources)
    app=FastAPI();app.include_router(create_data_foundation_router(svc))
    return TestClient(app),svc


def test_project_scoped_catalog_and_real_signed_asset(tmp_path):
    client,svc=_client(tmp_path)
    base='/api/v1/projects/project-a/data-foundation/enterprise-contracts'
    assert client.get(base+'/templates').json()['total']==79
    assert client.get(base+'/templates/material_price_observation').status_code==200
    forbidden='/api/v1/projects/other-project/data-foundation/enterprise-contracts'
    assert client.get(forbidden+'/templates').status_code==404
    assert client.post(forbidden+'/recommend',json={'asset_id':'price_asset','version_id':'v1'}).status_code==404
    response=client.post(base+'/recommend',json={'asset_id':'price_asset','version_id':'v1'})
    assert response.status_code==200,response.text
    matches=response.json();assert 'row_id' in matches['available_source_columns']
    assert any(x['template_id']=='material_price_observation' for x in matches['items'])
    preview=client.post(base+'/preview',json={'asset_id':'price_asset','version_id':'v1',
                'template_id':'material_price_observation',
                'column_map':{'source_record_id':'row_id','material_id':'material_code','supplier_id':'vendor_id',
                 'unit_price':'price','event_at':'event_time','published_at':'publish_time','ingested_at':'receive_time'}})
    assert preview.status_code==200,preview.text
    assert preview.json()['mapping_coverage']['matched']==8
    assert preview.json()['status']=='blocked'
    denied=client.post(forbidden+'/preview',json={'asset_id':'price_asset','version_id':'v1',
                           'template_id':'material_price_observation'})
    assert denied.status_code==404
    with pytest.raises(Exception):svc._source('project-b','price_asset','v1')


def test_invalid_dual_input_and_no_input_rejected(tmp_path):
    client,_=_client(tmp_path)
    path='/api/v1/projects/project-a/data-foundation/enterprise-contracts/preview'
    both={'asset_id':'price_asset','version_id':'v1','template_id':'material_master',
          'contract':get_template('material_master')}
    assert client.post(path,json=both).status_code==422
    assert client.post(path,json={'asset_id':'price_asset','version_id':'v1'}).status_code==422
    assert client.get('/api/v1/projects/project-a/data-foundation/enterprise-contracts/templates/../secret').status_code in (404,422)


def test_physical_data_profile_from_project_signed_asset(tmp_path):
    client,svc=_client(tmp_path)
    route='/api/v1/projects/project-a/data-foundation/enterprise-contracts/data-profile'
    mapping={'source_record_id':'row_id','material_id':'material_code',
             'supplier_id':'vendor_id','unit_price':'price','event_at':'event_time',
             'published_at':'publish_time','ingested_at':'receive_time'}
    body={'asset_id':'price_asset','version_id':'v1',
          'template_id':'material_price_observation','column_map':mapping}
    good=client.post(route,json=body)
    assert good.status_code==200,good.text
    receipt=good.json()
    assert receipt['source_rows']==1
    assert receipt['sample_rows']==1
    assert receipt['complete_scan'] is True
    assert receipt['status']=='blocked'  # unsigned business approval and consumer clock
    assert receipt['fields']['unit_price']['sample_type_errors']==0
    assert receipt['can_auto_confirm'] is False
    assert 'warning' in receipt
    deny=client.post(route.replace('project-a','project-b'),json=body)
    assert deny.status_code==404
    invalid=client.post(route,json={**body,'max_rows':5001})
    assert invalid.status_code==422
    changed=svc.platform.files[('project-a','price_asset','v1')][0]
    changed.write_text(changed.read_text(encoding='utf8')+'\n',encoding='utf8')
    assert client.post(route,json=body).status_code==422


def test_sample_profile_duplicate_primary_bad_numeric_and_cap(tmp_path):
    from timepilot.enterprise_contract.profile import profile_signed_csv
    from hashlib import sha256
    import csv
    doc=get_template('material_price_observation')
    rows=[]
    for i in range(4):
        rows.append({'source_record_id': 'x'+str(i//2), 'source_system':'ERP',
          'material_id':'M1','supplier_id':'S1','unit_price':'INVALID' if i==1 else '12.0',
          'event_at':'2026-11-01T00:00:00Z','published_at':'2026-11-01T00:00:00Z',
          'ingested_at':'2026-11-02T00:00:00Z'})
    p=tmp_path/'rows.csv'
    with p.open('w',encoding='utf8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    manifest={'columns':[{'name':x} for x in rows[0]],'row_count':4,
              'data_sha256':sha256(p.read_bytes()).hexdigest()}
    res=profile_signed_csv(path=p,manifest=manifest,contract=doc,
                           asset_id='a',version_id='v',max_rows=2)
    assert res['sample_rows']==2 and res['complete_scan'] is False
    assert res['sample_duplicate_primary_keys']==1
    assert res['fields']['unit_price']['sample_type_errors']==1
    assert any('sample' in x.lower() for x in res['issues'])
    assert res['can_auto_confirm'] is False
    with pytest.raises(ValueError,match='row count'):
        profile_signed_csv(path=p,manifest={**manifest,'row_count':5},contract=doc,
                           asset_id='a',version_id='v',max_rows=5)
