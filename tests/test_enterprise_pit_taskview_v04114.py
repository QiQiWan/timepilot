"""End-to-end field-specific SCDC PIT gates at immutable TaskView compilation."""
from __future__ import annotations
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import (
    AssetSemantic,FieldRule,AssetBinding,DatasetBundleInput,TaskViewInput,FeatureRule,FoundationError)
from timepilot.data_foundation.service import DataFoundationService
from timepilot.enterprise_contract.adapter import inspect_enterprise_contract
from timepilot.enterprise_contract.catalog import get_template
from test_data_foundation_v0410 import Project,Sources,iso


def build(tmp_path,*,enterprise_sha=None,**clock_changes):
    catalog=Project(tmp_path);data=Sources(tmp_path)
    sample=[{'id':'a','device_id':'D1','decision_at':iso(6),'target_at':iso(10),
       'published':iso(2),'received':iso(3),'revision':iso(3),
       'field_available':iso(4),'event_at':iso(4),'issue_at':iso(3),
       'value':'12','y':'20','label_mature':iso(12)},
      {'id':'b','device_id':'D2','decision_at':iso(8),'target_at':iso(11),
       'published':iso(2),'received':iso(3),'revision':iso(4),
       'field_available':iso(5),'event_at':iso(5),'issue_at':iso(5),
       'value':'14','y':'25','label_mature':iso(13)}]
    for (r,changes) in clock_changes.items():
        for k,v in changes.items():sample[int(r)][k]=v
    data.add('observations',sample)
    columns=[c['name'] for c in data.files[('project-a','observations','v1')][2]]
    rules=[FieldRule(source_column=n,status='confirmed',
         semantic_type='measurement' if n=='value' else 'label' if n=='y' else 'unknown',
         availability_role='observed' if n=='value' else 'unspecified',
         available_at_column='field_available' if n=='value' else None)
         for n in columns]
    sem=AssetSemantic(asset_id='observations',version_id='v1',shapes=['table'],
        grain='one observation at a decision',fields=rules,primary_key=['id'],
        entity_key='device_id',entity_namespace='equipment',event_time='event_at',
        known_at='published',consumer_received_at='received',revision_known_at='revision',
        issued_at='issue_at',availability_clock='consumer_visible',
        enterprise_contract_sha256=enterprise_sha,
        label_mature_at='label_mature',time_zone='UTC',availability='known_time',
        confirmed=True,review_note='Manually reviewed source and field availability')
    service=DataFoundationService(catalog,data)
    signed=service.register_semantic('project-a',sem)
    bundle=service.create_bundle('project-a',DatasetBundleInput(name='SCDC field PIT test',confirm=True,
        assets=[AssetBinding(alias='observations',asset_id='observations',version_id='v1',
                            semantic_sha256=signed['semantic_sha256'])]))
    spec=TaskViewInput(bundle_id=bundle['bundle_id'],anchor_alias='observations',anchor_id='id',
       decision_at='decision_at',target_at='target_at',target_column='y',training_cutoff=iso(20),
       features=[FeatureRule(name='safe_value',source_alias='observations',operation='direct',column='value')],confirm=True)
    return service,spec


def test_compile_per_field_evidence_published_and_frozen(tmp_path):
    service,spec=build(tmp_path)
    result=service.preview_view('project-a',spec)
    assert result['row_count']==2
    assert result['field_visibility_contract']['safe_value']['availability_role']=='observed'
    published=service.publish_view('project-a',spec)
    sample=result['sample_rows'][0]
    opened=service.view('project-a',published['view_id'],sample_id=sample['sample_id'])
    items=opened['sample_lineage']['feature_evidence']
    assert len(items)==1 and items[0]['feature']=='safe_value'
    assert items[0]['effective_known_at']==iso(4).replace('Z','+00:00')
    assert opened['field_visibility_contract']==result['field_visibility_contract']
    assert opened['source_snapshot_sha256'] if 'source_snapshot_sha256' in opened else published['source_snapshot_sha256']
    assert service.publish_view('project-a',spec)==published


@pytest.mark.parametrize('changed,reason',[
    ({'received':iso(7)},'Anchor X publication'),
    ({'revision':iso(7)},'Anchor X publication'),
    ({'field_available':iso(7)},'field-level PIT'),
    ({'event_at':iso(7)},'future event'),
    ({'field_available':''},'missing timestamp'),
])
def test_direct_feature_blocks_late_clock_or_observation(tmp_path,changed,reason):
    with pytest.raises(FoundationError,match=reason):
        service,spec=build(tmp_path,**{'0':changed})
        service.publish_view('project-a',spec)


def test_future_known_issuance_and_postfact_are_blocked(tmp_path):
    service,spec=build(tmp_path)
    row=service.bundle('project-a',spec.bundle_id)['assets'][0]
    semantic,source,_=service.semantic('project-a',row['asset_id'],row['version_id'],row['semantic_sha256'])
    from timepilot.data_foundation.temporal import feature_clock,parse_time
    changed=semantic.model_copy(deep=True)
    field=next(x for x in changed.fields if x.source_column=='value')
    field.availability_role='future_known'
    record=dict(next(__import__('csv').DictReader(source['path'].open())))
    record['issue_at']=iso(7)
    result=feature_clock(record,semantic=changed,column='value',decision=parse_time(iso(6),'UTC',name='decision'),row_id='one')
    assert result[0] is False and result[1]=='LATE_FIELD_PUBLICATION'
    field.availability_role='postfact'
    assert feature_clock(record,semantic=changed,column='value',decision=parse_time(iso(6),'UTC',name='decision'),row_id='one')[0] is False


def test_enterprise_adapter_keeps_consumer_visible_clocks_and_no_approval():
    c=get_template('material_price_observation');cols=[f['name'] for f in c['fields']]
    out=inspect_enterprise_contract(c,asset_id='a',version_id='v1',source_columns=cols,source_sha256='a'*64)
    sem=out['semantic_proposal']
    assert sem['availability_clock']=='consumer_visible'
    assert sem['known_at']=='published_at' and sem['consumer_received_at']=='ingested_at'
    assert sem['enterprise_contract_sha256']==out['enterprise_contract_sha256']
    assert sem['confirmed'] is False and out['can_auto_confirm'] is False
    field=next(x for x in sem['fields'] if x['source_column']=='unit_price')
    assert field['enterprise_field_id']=='unit_price'


def test_contract_change_project_scope_and_dependency(tmp_path):
    import copy
    service,spec=build(tmp_path)
    created=service.publish_view('project-a',spec)
    before=get_template('material_price_observation')
    after=copy.deepcopy(before);after['contract_version']='3.0.0'
    after['grain']='an alternative approved transaction grain'
    app=FastAPI();app.include_router(create_data_foundation_router(service));client=TestClient(app)
    body={'asset_id':'observations','version_id':'v1','before_contract':before,'after_contract':after}
    path='/api/v1/projects/{}/data-foundation/enterprise-contracts/change-impact'
    result=client.post(path.format('project-a'),json=body)
    assert result.status_code==200,result.text
    output=result.json()
    assert output['status']=='BLOCKED' and output['global_semantic_change']
    assert output['affected_views']==[]
    assert output['unverified_candidates'][0]['view_id']==created['view_id']
    assert output['unverified_candidates'][0]['contract_binding']=='UNVERIFIED_CANDIDATE'
    assert output['writes_performed']==0 and output['requires_human_approval']
    assert client.post(path.format('project-b'),json=body).status_code==404


def test_unverified_contract_hash_cannot_create_confirmed_semantics(tmp_path):
    from timepilot.data_foundation.contracts import content_sha
    old=get_template('material_price_observation')
    with pytest.raises(FoundationError,match='arbitrary contract hashes'):
        build(tmp_path,enterprise_sha=content_sha(old))
