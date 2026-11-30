"""Structure-only relation inspection must not mutate project assets or claim PIT safety."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_data_foundation_v0410 import fixture
from test_data_foundation_v0413 import mesh
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import DatasetBundleInput, RelationRule, FoundationError


def quality_spec(service,pid,bid):
    current=service.bundle(pid,bid)
    return DatasetBundleInput(name=current['name'],assets=current['assets'],
        relations=current['relations'],confirm=False)


def test_relation_quality_read_only_with_actual_key_coverage(fixture):
    service,_,bundle,_=fixture
    spec=quality_spec(service,'project-a',bundle['bundle_id'])
    receipt=service.preview_relation_quality('project-a',spec)
    assert receipt['status']=='review_required'
    assert receipt['writes_performed']==0
    rows={r['relation']:r for r in receipt['relations']}
    assert rows['device_dim']['matched_left_rows_by_key']==3
    assert rows['device_dim']['max_right_rows_per_key']==2  # two nonoverlapping SCD versions
    assert rows['device_dim']['status']=='review_required'
    assert rows['device_repairs']['potential_raw_pairs']==7  # 2 d1 anchors x 3 repairs + 1 d2 x 1 repair
    assert receipt==service.preview_relation_quality('project-a',spec)
    assert service.bundle('project-a',bundle['bundle_id'])['status']=='frozen'


def test_preview_blocks_overlapping_dimensions_before_materializing(fixture):
    service,source,bundle,_=fixture
    # Build read-only preview using a second static relation from existing data;
    # multiple device versions in a current join would duplicate samples.
    spec=quality_spec(service,'project-a',bundle['bundle_id'])
    dynamic=spec.relations[0]
    duplicate_static=RelationRule(name='bad_current',left_alias=dynamic.left_alias,
        right_alias=dynamic.right_alias,left_key=dynamic.left_key,right_key=dynamic.right_key,
        cardinality='many_to_one',temporal_join='current')
    # The static source fails the semantic join policy at publish, but the preview
    # catches multiplicity without changing data or the frozen source bundle.
    request=spec.model_copy(update={'relations':[duplicate_static]})
    result=service.preview_relation_quality('project-a',request)
    assert result['status']=='blocked'
    assert 'multiple rows' in result['relations'][0]['blockers'][0]


def test_graph_relation_is_expected_many_to_many_aggregate(mesh):
    service,_,bundle,_,_=mesh
    result=service.preview_relation_quality('project-a',quality_spec(service,'project-a',bundle['bundle_id']))
    assert result['status']=='review_required'
    out=next(r for r in result['relations'] if r['relation']=='rel_edges_out')
    assert out['max_right_rows_per_key']>=3
    assert out['potential_raw_pairs']>out['left_rows']
    assert not out['blockers']  # aggregation preserves one result per anchor


def test_relation_preview_is_scoped_and_exposed_as_review_only(mesh):
    service,_,bundle,_,_=mesh
    spec=quality_spec(service,'project-a',bundle['bundle_id'])
    app=FastAPI();app.include_router(create_data_foundation_router(service))
    with TestClient(app) as client:
        root='/api/v1/projects/project-a/data-foundation/relations/preview'
        response=client.post(root,json=spec.model_dump(mode='json'))
        assert response.status_code==200
        assert response.json()['requires_confirmation'] is True
        assert response.json()['writes_performed']==0
        denied=client.post(root.replace('project-a','project-b'),
                           json=spec.model_dump(mode='json'))
        assert denied.status_code==404


def test_server_bundle_freeze_cannot_bypass_quality_blockers(fixture,monkeypatch):
    service,_,bundle,_=fixture
    spec=quality_spec(service,'project-a',bundle['bundle_id']).model_copy(update={'confirm':True})
    # In a direct API call, authoritative preview still precedes any write.
    monkeypatch.setattr(service,'preview_relation_quality',lambda *_:{
        'status':'blocked', 'relations':[{'relation':'device_dim',
        'blockers':['Dimension has overlapping/invalid effective intervals']}]})
    with pytest.raises(FoundationError,match='relation quality blocked'):
        service.create_bundle('project-a',spec)


def test_real_scd_overlap_denied_during_direct_bundle_freeze(fixture):
    from test_data_foundation_v0410 import iso
    from timepilot.data_foundation.contracts import AssetSemantic, FieldRule, AssetBinding
    service,source,bundle,_=fixture
    source.add('overlap_dimension', [
        {'row_id':'d1_old','device_id':'d1','valid_from':iso(1),
         'valid_to':iso(10),'known_at':iso(1),'capacity':'100'},
        {'row_id':'d1_new','device_id':'d1','valid_from':iso(5),
         'valid_to':iso(15),'known_at':iso(5),'capacity':'200'},
    ])
    names=[f['name'] for f in source.files[('project-a','overlap_dimension','v1')][2]]
    semantic=AssetSemantic(asset_id='overlap_dimension',version_id='v1',
        shapes=['entity'],grain='reviewed effective dimension record',
        fields=[FieldRule(source_column=name,status='confirmed') for name in names],
        primary_key=['row_id'],entity_key='device_id',entity_namespace='equipment',
        valid_from='valid_from',valid_to='valid_to',known_at='known_at',
        time_zone='UTC',availability='known_time',confirmed=True,
        review_note='Reviewed time zone, dimension key and publication clock')
    reviewed=service.register_semantic('project-a',semantic)
    binding=AssetBinding(alias='overlap_dimension',asset_id='overlap_dimension',
        version_id='v1',semantic_sha256=reviewed['semantic_sha256'])
    existing=service.bundle('project-a',bundle['bundle_id'])
    spec=DatasetBundleInput(name='No bypass for overlapping dimensions',
        assets=[next(x for x in existing['assets'] if x['alias']=='orders'),binding],
        relations=[RelationRule(name='bad_scd',left_alias='orders',
            right_alias='overlap_dimension',left_key='device_id',right_key='device_id',
            cardinality='many_to_one',temporal_join='asof_valid')],confirm=True)
    preview=service.preview_relation_quality('project-a',spec)
    assert preview['status']=='blocked'
    assert 'overlapping' in preview['relations'][0]['blockers'][0]
    with service.catalog._db() as db:
        original=db.execute('SELECT COUNT(*) FROM df_dataset_bundles').fetchone()[0]
    with pytest.raises(FoundationError,match='relation quality blocked'):
        service.create_bundle('project-a',spec)
    with service.catalog._db() as db:
        assert db.execute('SELECT COUNT(*) FROM df_dataset_bundles').fetchone()[0]==original
