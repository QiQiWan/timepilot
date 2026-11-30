from datetime import timezone,datetime
import pytest
from timepilot.enterprise_contract.catalog import get_template,list_templates
from timepilot.enterprise_contract.visibility import check_field_at_decision
from timepilot.data_foundation.temporal import parse_validity_interval
from timepilot.data_foundation.contracts import AssetSemantic,FieldRule,FoundationError

def test_open_end_master_review():
    c=get_template('material_master'); f=next(x for x in c['fields'] if x['name']=='material_name')
    d='2026-01-05T00:00:00Z';r={'valid_from':'2026-01-01T00:00:00Z','valid_to':'','published_at':'2026-01-01T00:00:00Z','ingested_at':'2026-01-01T00:00:00Z'}
    assert check_field_at_decision(r,c,f,d,valid_at_value=d)=='VISIBLE'
    assert check_field_at_decision({k:v for k,v in r.items() if k!='valid_to'},c,f,d,valid_at_value=d)=='UNKNOWN_BUSINESS_VALIDITY'
    assert check_field_at_decision(dict(r,valid_to=d),c,f,d,valid_at_value=d)=='OUTSIDE_VALIDITY'
    assert check_field_at_decision(dict(r,ingested_at='2026-01-06T00:00:00Z'),c,f,d,valid_at_value=d)=='LATE_PUBLICATION'

def test_reviewed_open_interval_compiler():
    sem=AssetSemantic(asset_id='master',version_id='v1',shapes=['entity'],grain='one version',fields=[FieldRule(source_column='start',status='confirmed',nullable=False),FieldRule(source_column='end',status='confirmed',nullable=True)],valid_from='start',valid_to='end',time_zone='UTC')
    row={'start':'2026-01-01T00:00:00Z','end':''}
    start,end=parse_validity_interval(row,sem)
    assert end==datetime.max.replace(tzinfo=timezone.utc)
    with pytest.raises(FoundationError):parse_validity_interval({'start':row['start']},sem)
    with pytest.raises(FoundationError):parse_validity_interval(row,sem,allow_open=False)
    sem.fields[1].nullable=False
    with pytest.raises(FoundationError):parse_validity_interval(row,sem)

def test_new_catalog_drafts_never_autoapprove():
    assert list_templates()['total']==79
    for n in ['production_plan_line','line_shift_capacity','work_order_status_event','equipment_measurement','external_event_evidence','risk_impact_relation']:
        c=get_template(n)
        assert c['status']=='draft' and c['governance']['approvals']==[]
