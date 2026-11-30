"""Test project boundary and fail-closed enterprise contract adapter."""
from __future__ import annotations
import copy
import json
from pathlib import Path
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.enterprise_contract import inspect_enterprise_contract
from timepilot.data_foundation.api import create_data_foundation_router

ROOT=Path(__file__).resolve().parents[1]
CONTRACT=json.loads((ROOT/'src/timepilot/enterprise_contract/schemas/sc_dataset_contract.v1_1.schema.json').read_text())


def sample_contract():
    # The test fixture is copied into TimePilot's own package to avoid runtime
    # dependency on the separate standards repository.
    return json.loads((ROOT/'tests/fixtures/enterprise_material_price_v11.json').read_text())


def test_draft_and_clock_blocked():
    contract=sample_contract()
    response=inspect_enterprise_contract(contract,asset_id='asset',version_id='1',
                  source_columns=[x['name'] for x in contract['fields']],source_sha256='b'*64)
    assert response['status']=='blocked'
    assert response['can_auto_confirm'] is False
    assert response['semantic_proposal']['confirmed'] is False
    # v0.41.14 maps both mandatory consumer clocks; the draft still cannot be approved.
    assert response['semantic_proposal']['availability_clock']=='consumer_visible'
    assert response['semantic_proposal']['consumer_received_at']==contract['temporal']['ingested_at_field']


def test_approved_source_published_preview_still_requires_human():
    contract=sample_contract()
    contract['status']='active'
    contract['fields'][5]['tax_basis']='tax_exclusive'
    for field in contract['fields']:field.pop('code_set',None)
    contract['temporal']['availability_clock']='source_published'
    contract['shapes']=['table','series']
    contract['governance']['approval_status']='approved'
    contract['governance']['approvals']=[{'role':r,'reviewer_id':r,
          'approved_at':'2026-11-24T01:00:00Z','evidence_ref':'synthetic-test'}
          for r in ['business_owner','technical_owner']]
    response=inspect_enterprise_contract(contract,asset_id='asset',version_id='1',
          source_columns=[x['name'] for x in contract['fields']],source_sha256='f'*64)
    assert response['status']=='review_required',response['issues']
    assert response['can_auto_confirm'] is False
    assert response['semantic_proposal']['confirmed'] is False
    assert response['semantic_proposal']['known_at']=='published_at'
    assert len(response['standards_profile_sha256'])==64
    assert response['contract_schema_version']=='scdc-1.1'


def test_source_column_mismatch_blocks():
    c=sample_contract()
    response=inspect_enterprise_contract(c,asset_id='asset',version_id='1',
        source_columns=['quote_id'],source_sha256='f'*64)
    assert response['status']=='blocked'
    assert any('missing contracted' in item for item in response['issues'])


def test_project_scope_api_reads_verified_source_only():
    c=sample_contract()
    class Service:
        def _source(self,pid,aid,version):
            if pid!='allowed-project' or aid!='asset' or version!='v1':
                raise KeyError('asset not linked to project')
            return {'columns':[f['name'] for f in c['fields']],
                    'manifest':{'data_sha256':'b'*64}}
    app=FastAPI();app.include_router(create_data_foundation_router(Service()))
    client=TestClient(app)
    uri='/api/v1/projects/{}/data-foundation/enterprise-contracts/preview'
    payload={'asset_id':'asset','version_id':'v1','contract':c}
    ok=client.post(uri.format('allowed-project'),json=payload)
    assert ok.status_code==200,ok.text
    assert ok.json()['source_sha256']=='b'*64
    blocked=client.post(uri.format('other-project'),json=payload)
    assert blocked.status_code==404
    assert 'semantic_proposal' not in blocked.text


def test_real_project_asset_is_checked_before_enterprise_conversion():
    # Uses the original TimePilot SQLite + signed CSV foundation fixture.
    import tempfile
    from pathlib import Path
    from test_data_foundation_v0410 import Project,Sources
    from timepilot.data_foundation.service import DataFoundationService
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder);project=Project(root);sources=Sources(root)
        sources.add('safe_asset',[{'id':'0001','known_at':'2026-01-01T00:00:00Z',
                                    'ingested_at':'2026-01-01T00:01:00Z','value':'3.5'}],pid='project-a')
        service=DataFoundationService(project,sources)
        contract=sample_contract()
        app=FastAPI();app.include_router(create_data_foundation_router(service))
        client=TestClient(app)
        payload={'asset_id':'safe_asset','version_id':'v1','contract':contract}
        ok=client.post('/api/v1/projects/project-a/data-foundation/enterprise-contracts/preview',json=payload)
        assert ok.status_code==200,ok.text
        assert ok.json()['status']=='blocked' # mismatch / draft; never silently approves
        assert any('missing contracted' in x for x in ok.json()['issues'])
        denied=client.post('/api/v1/projects/project-b/data-foundation/enterprise-contracts/preview',json=payload)
        assert denied.status_code==404,denied.text
