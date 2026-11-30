"""Real signed SQLite/CSV: mapped feature lookup, late mapping, namespace, lineage."""
import json
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import (AssetSemantic,FieldRule,AssetBinding,DatasetBundleInput,RelationRule,TaskViewInput,FeatureRule,FoundationError)
from timepilot.data_foundation.service import DataFoundationService
from timepilot.data_foundation.entity_mappings import EntityMappingInput,register,get
from test_data_foundation_v0410 import Project,Sources,iso
from test_enterprise_crosswalk_v04114 import mapping


def setup(tmp_path):
    data=Sources(tmp_path);pid='project-a'
    orders=[
        {'order':'o1','material':'001','event':iso(2),'known':iso(2),'decision':iso(3)},
        {'order':'o2','material':'001','event':iso(5),'known':iso(5),'decision':iso(5)},
        {'order':'o3','material':'001','event':iso(5),'known':iso(5),'decision':iso(7)},
        {'order':'o4','material':'002','event':iso(6),'known':iso(6),'decision':iso(7)},
        {'order':'o5','material':'001','event':iso(5),'known':iso(8),'decision':iso(7)},
        {'order':'o6','material':'001','event':iso(8),'known':iso(6),'decision':iso(7)},
        {'order':'o7','material':'003','event':iso(5),'known':iso(5),'decision':iso(7)},
        {'order':'o8','material':'001','event':iso(5),'known':iso(5),'decision':iso(7)}]
    for i,row in enumerate(orders):row['source_system']='MES' if i==7 else 'ERP'
    data.add('orders',orders)
    data.add('canonical',[
        {'material':'A','capacity':'10','known':iso(1),'identity_known':iso(1),'valid_from':iso(1),'valid_to':iso(25)},
        {'material':'B','capacity':'20','known':iso(1),'identity_known':iso(1),'valid_from':iso(1),'valid_to':iso(25)},
        {'material':'C','capacity':'30','known':iso(1),'identity_known':iso(8),'valid_from':iso(1),'valid_to':iso(25)},
        {'material':'001','capacity':'999','known':iso(1),'identity_known':iso(1),'valid_from':iso(1),'valid_to':iso(25)}])
    service=DataFoundationService(Project(tmp_path),data)
    def bind(aid,ns,event=None,valid=False):
        source=service._source(pid,aid,'v1');fields=[FieldRule(source_column=n,status='confirmed',
            semantic_type='identifier' if n=='material' else 'measurement' if n=='capacity' else 'time' if n in ('event','known','decision','identity_known','valid_from','valid_to') else 'identifier',
            physical_type='number' if n=='capacity' else 'text',available_at_column='identity_known' if aid=='canonical' and n=='material' else None) for n in source['columns']]
        sem=AssetSemantic(asset_id=aid,version_id='v1',shapes=['table'],grain='one record',fields=fields,primary_key=['material'] if valid else ['order'],entity_key='material',entity_namespace=ns,event_time=event,known_at='known',availability='known_time',time_zone='UTC',confirmed=True,review_note='synthetic review',valid_from='valid_from' if valid else None,valid_to='valid_to' if valid else None)
        result=service.register_semantic(pid,sem)
        return AssetBinding(alias=aid,asset_id=aid,version_id='v1',semantic_sha256=result['semantic_sha256'])
    bindings=[bind('orders','erp.material','event'),bind('canonical','enterprise.material',valid=True)]
    entries=[mapping('ERP','erp.material','001','A',mapping_id='old',valid_to=iso(4)),
             mapping('ERP','erp.material','001','B',known=iso(6),mapping_id='new',valid_from=iso(4)),
             mapping('ERP','erp.material','003','C',mapping_id='third')]
    request=EntityMappingInput(name='Reviewed material IDs',source_system='ERP',source_namespace='erp.material',canonical_namespace='enterprise.material',mappings=entries,approval_ref='SYNTHETIC-001',review_note='Reviewed source system and validity for test',confirm=True)
    return service,bindings,request


def relation(mid=None):
    return RelationRule(name='material_dim',left_alias='orders',right_alias='canonical',left_key='material',right_key='material',cardinality='many_to_one',temporal_join='asof_valid',crosswalk_id=mid)


def test_real_mapping_join_and_lineage(tmp_path):
    service,bindings,request=setup(tmp_path);pid='project-a'
    app=FastAPI();app.include_router(create_data_foundation_router(service));client=TestClient(app);url='/api/v1/projects/project-a/data-foundation'
    with pytest.raises(FoundationError,match='Ambiguous cross-system'):
        service.create_bundle(pid,DatasetBundleInput(name='invalid',assets=bindings,relations=[relation()],confirm=True))
    out=client.post(url+'/entity-mappings',json=request.model_dump(mode='json'));assert out.status_code==201,out.text
    doc=out.json();mid=doc['mapping_set_id'];assert doc['entry_count']==3 and not doc['external_approval_verified'] and 'mappings' not in doc
    assert register(service,pid,request)['mapping_set_id']==mid
    assert register(service,pid,request.model_copy(update={'mappings':list(reversed(request.mappings))}))['mapping_set_id']==mid
    assert client.get(url+'/entity-mappings').json()['items'][0]['mapping_set_id']==mid
    assert client.get(url.replace('project-a','project-b')+'/entity-mappings/'+mid).status_code==404
    spec=DatasetBundleInput(name='mapped',assets=bindings,relations=[relation(mid)],confirm=True)
    audit=service.preview_relation_quality(pid,spec)['relations'][0];assert audit['mapped_anchor_rows']==6 and audit['matched_left_rows_by_key']==6
    bundle=service.create_bundle(pid,spec)
    task=TaskViewInput(bundle_id=bundle['bundle_id'],anchor_alias='orders',anchor_id='order',decision_at='decision',features=[FeatureRule(name='capacity',source_alias='canonical',operation='dimension_lookup',column='capacity',relation='material_dim')],confirm=True)
    view=service.publish_view(pid,task);rows=service.view_rows(pid,view['view_id'])['items']
    assert [r['capacity'] for r in rows]==['10','','20','','','','','']
    # Entity IDs are still source IDs; no retrospective identity rewrite.
    assert [r['entity_id'] for r in rows]==['001','001','001','002','001','001','003','001']
    assert rows[2]['feature_available_at']=='2026-01-06T00:00:00+00:00'
    result=service.view(pid,view['view_id'],sample_id=rows[2]['sample_id']);assert result['mapping_sets']=={'material_dim':mid}
    evidence=result['sample_lineage']['mapping_evidence'][0];assert evidence['mapping_id']=='new' and evidence['mapping_set_id']==mid
    assert len(result['sample_lineage']['source_rows'])==2
    late=service.view(pid,view['view_id'],sample_id=rows[1]['sample_id'])['sample_lineage']['mapping_evidence'][0];assert late['status']=='MAPPING_NOT_KNOWN_AT_DECISION'
    assert view['issues']['mapping_source_key_not_visible']==1 and view['issues']['mapping_future_anchor']==1 and view['issues']['mapped_dimension_key_not_visible']==1 and view['issues']['mapping_source_system_mismatch']==1
    # Registered mapping content is immutable and checked even when reading a frozen view.
    with service.catalog._db() as db:db.execute("UPDATE df_entity_mappings SET document='{}' WHERE mapping_set_id=?",(mid,))
    with pytest.raises(FoundationError,match='signature mismatch'):service.view(pid,view['view_id'])


@pytest.mark.parametrize('change',[{'confirm':False},{'source_system':'MES'},{'canonical_namespace':'wrong'},{'approval_ref':'   '}])
def test_mapping_invalid_scope(tmp_path,change):
    service,_,request=setup(tmp_path)
    with pytest.raises((FoundationError,ValueError)):register(service,'project-a',request.model_copy(update=change))


def test_mapping_overlap_and_unapproved(tmp_path):
    service,_,request=setup(tmp_path)
    duplicate=dict(request.mappings[0],mapping_id='overlap',canonical_id='C')
    with pytest.raises(FoundationError,match='Overlapping'):register(service,'project-a',request.model_copy(update={'mappings':request.mappings+[duplicate]}))
    with pytest.raises(FoundationError,match='Only approved'):register(service,'project-a',request.model_copy(update={'mappings':[dict(request.mappings[0],status='proposed')]}))


def test_duckdb_mapping_parity_if_available(tmp_path):
    pytest.importorskip('duckdb');pytest.importorskip('pandas')
    service,bindings,request=setup(tmp_path);pid='project-a';mid=register(service,pid,request)['mapping_set_id']
    b=service.create_bundle(pid,DatasetBundleInput(name='mapped',assets=bindings,relations=[relation(mid)],confirm=True))
    task=TaskViewInput(bundle_id=b['bundle_id'],anchor_alias='orders',anchor_id='order',decision_at='decision',features=[FeatureRule(name='capacity',source_alias='canonical',operation='dimension_lookup',column='capacity',relation='material_dim')],confirm=True)
    a=service.publish_view(pid,task);d=service.publish_view(pid,task.model_copy(update={'compile_backend':'duckdb'}))
    assert a['data_sha256']==d['data_sha256'] and a['lineage_sha256']==d['lineage_sha256']
