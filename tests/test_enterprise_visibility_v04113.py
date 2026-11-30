"""Real signed source, PIT negative cases and project boundary."""
from __future__ import annotations
import tempfile
from pathlib import Path
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.service import DataFoundationService
from timepilot.enterprise_contract.catalog import get_template
from timepilot.enterprise_contract.visibility import audit_signed_visibility
from test_data_foundation_v0410 import Project, Sources


def rows():
    return [
      {'source_system':'SRM','source_record_id':'r1','material_id':'M1','supplier_id':'S1','unit_price':'10',
       'event_at':'2026-11-01T00:00:00Z','published_at':'2026-11-02T00:00:00Z',
       'ingested_at':'2026-11-02T01:00:00Z','decision_at':'2026-11-03T00:00:00Z'},
      {'source_system':'SRM','source_record_id':'r2','material_id':'M1','supplier_id':'S1','unit_price':'11',
       'event_at':'2026-11-01T00:00:00Z','published_at':'2026-11-02T00:00:00Z',
       'ingested_at':'2026-11-05T01:00:00Z','decision_at':'2026-11-03T00:00:00Z'},
      {'source_system':'SRM','source_record_id':'r3','material_id':'M1','supplier_id':'S1','unit_price':'12',
       'event_at':'2026-11-01T00:00:00Z','published_at':'2026-11-02T00:00:00Z',
       'ingested_at':'2026-11-02T01:00:00Z','decision_at':'not-a-clock'}]


def setup():
    temp=tempfile.TemporaryDirectory();root=Path(temp.name)
    projects=Project(root);source=Sources(root)
    source.add('quotes',rows())
    service=DataFoundationService(projects,source)
    app=FastAPI();app.include_router(create_data_foundation_router(service))
    return temp,source,TestClient(app)


def payload():
    return {'asset_id':'quotes','version_id':'v1','template_id':'material_price_observation',
            'decision_time_column':'decision_at','feature_fields':['unit_price','supplier_id'],'max_rows':1000}


def test_signed_pit_audit_summarizes_late_ingestion_and_invalid_timestamp():
    tmp,source,client=setup()
    try:
        response=client.post('/api/v1/projects/project-a/data-foundation/enterprise-contracts/visibility-preview',json=payload())
        assert response.status_code==200,response.text
        body=response.json();assert body['status']=='blocked'
        assert body['checked_rows']==3 and not body['truncated']
        for item in body['features']:
            assert item['visible_rows']==1
            assert item['reasons']['LATE_PUBLICATION']==1
            assert item['reasons']['INVALID_TIMESTAMP']==1
        assert body['can_auto_confirm'] is False
        assert 'unit_price' in [x['field'] for x in body['features']]
        assert not any(k in body for k in ('source_rows_data', 'raw_values', 'sample_values')) # never return raw business rows
    finally:tmp.cleanup()


def test_cross_project_and_tampered_source_fail_closed():
    tmp,source,client=setup()
    try:
        uri='/api/v1/projects/{}/data-foundation/enterprise-contracts/visibility-preview'
        assert client.post(uri.format('project-b'),json=payload()).status_code==404
        path=source.files[('project-a','quotes','v1')][0]
        path.write_text(path.read_text()+'\n',encoding='utf-8')
        assert client.post(uri.format('project-a'),json=payload()).status_code==422
    finally:tmp.cleanup()


def test_bad_clocks_prohibited_fields_and_partial_sample():
    tmp,source,client=setup()
    try:
        body=payload();body['max_rows']=1
        r=client.post('/api/v1/projects/project-a/data-foundation/enterprise-contracts/visibility-preview',json=body)
        assert r.status_code==200,r.text
        result=r.json();assert result['truncated'] is True and result['status']=='blocked'
        contract=get_template('material_price_observation');contract['usage_policy']['prohibited_fields']=['unit_price']
        body=payload();body.pop('template_id');body['contract']=contract
        response=client.post('/api/v1/projects/project-a/data-foundation/enterprise-contracts/visibility-preview',json=body)
        assert response.status_code==200,response.text
        assert response.json()['features'][0]['reasons']=={'PROHIBITED_FEATURE':3}
    finally:tmp.cleanup()


def test_required_feature_validation():
    tmp,source,client=setup()
    try:
        body=payload();body['feature_fields']=['not_a_field']
        assert client.post('/api/v1/projects/project-a/data-foundation/enterprise-contracts/visibility-preview',json=body).status_code==422
        body=payload();body['decision_time_column']='nope'
        assert client.post('/api/v1/projects/project-a/data-foundation/enterprise-contracts/visibility-preview',json=body).status_code==422
    finally:tmp.cleanup()


def test_business_validity_clock_required_when_contract_has_valid_interval():
    contract=get_template('material_price_observation')
    contract['temporal']['valid_from_field']='event_at'
    contract['temporal']['valid_to_field']='ingested_at'  # synthetic validity window
    payload_row={f['name']:'2026-11-01T00:00:00Z' if f['type']=='timestamp' else 'M1' for f in contract['fields']}
    from timepilot.enterprise_contract.visibility import check_field_at_decision
    reason=check_field_at_decision(payload_row,contract,contract['fields'][4],'2026-11-03T00:00:00Z')
    assert reason=='UNKNOWN_BUSINESS_VALIDITY'


def test_invalid_contract_rejected_without_semantic_candidate_bypass():
    tmp,source,client=setup()
    try:
        contract=get_template('material_price_observation')
        contract['keys']['primary_key']=['ghost_field']
        body=payload();body.pop('template_id');body['contract']=contract
        r=client.post('/api/v1/projects/project-a/data-foundation/enterprise-contracts/visibility-preview',json=body)
        assert r.status_code==422
    finally:tmp.cleanup()


def test_postfact_label_and_future_issued_clock_are_not_allowed():
    from timepilot.enterprise_contract.visibility import check_field_at_decision
    c=get_template('material_price_observation')
    field=next(f for f in c['fields'] if f['name']=='unit_price')
    row={'published_at':'2026-11-01T00:00:00Z','ingested_at':'2026-11-01T01:00:00Z',
         'event_at':'2026-10-31T00:00:00Z','issued_at':'2026-11-04T00:00:00Z'}
    def verify(revise):
        import copy
        cf=copy.deepcopy(field);c2=copy.deepcopy(c);revise(cf,c2)
        return check_field_at_decision(row,c2,cf,'2026-11-03T00:00:00Z')
    assert verify(lambda f,c: f.update(is_label=True))=='LABEL_CANNOT_BE_X'
    assert verify(lambda f,c: f.update(availability_role='postfact'))=='POSTFACT_VARIABLE'
    assert verify(lambda f,c: (f.update(availability_role='future_known'),c['temporal'].update(issued_at_field='issued_at')))=='LATE_PUBLICATION'


def test_observed_field_cannot_use_future_business_time():
    from timepilot.enterprise_contract.visibility import check_field_at_decision
    c=get_template('material_price_observation')
    f=next(x for x in c['fields'] if x['name']=='unit_price').copy();f['availability_role']='observed'
    row={'published_at':'2026-11-01T00:00:00Z','ingested_at':'2026-11-01T00:00:00Z',
         'event_at':'2026-11-05T00:00:00Z'}
    assert check_field_at_decision(row,c,f,'2026-11-03T00:00:00Z')=='FUTURE_OBSERVATION'


def test_observed_without_business_clock_fails_closed():
    from timepilot.enterprise_contract.visibility import check_field_at_decision
    c=get_template('material_price_observation');c['temporal'].pop('event_time_field',None)
    f=next(x for x in c['fields'] if x['name']=='unit_price').copy();f['availability_role']='observed'
    row={'published_at':'2026-11-01T00:00:00Z','ingested_at':'2026-11-01T00:00:00Z'}
    assert check_field_at_decision(row,c,f,'2026-11-03T00:00:00Z')=='UNKNOWN_EVENT_TIME'
