"""Contract suggestions are read-only; the real compiler enforces temporal and key evidence."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.data_foundation.contracts import (AssetSemantic, FieldRule, AssetBinding,
    DatasetBundleInput, RelationRule, FeatureRule, TaskViewInput, FoundationError)
from timepilot.data_foundation.feature_proposals import FeatureProposalInput, proposals
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.service import DataFoundationService
from test_data_foundation_v0410 import Project, Sources, iso


def fixture(tmp_path):
    p=Project(tmp_path);s=Sources(tmp_path)
    rows=[]
    for i in range(1,7):
        rows.append(dict(id=str(i),device='d1',event=iso(i),pub=iso(i),receipt=iso(i),
                         maturity=iso(i+1),amount=str(i*10),field_clock=iso(i),
                         y=str(i%2),post='999',code=str(i)))
    s.add('panel',rows)
    s.add('dim',[dict(device='d1',capacity='40')])
    service=DataFoundationService(p,s)
    def field(col,**kwargs):return FieldRule(source_column=col,status='confirmed',**kwargs)
    sem=AssetSemantic(asset_id='panel',version_id='v1',shapes=['panel'],grain='one device per day',
        fields=[field(k,physical_type='number',semantic_type='measurement',availability_role='observed',available_at_column='field_clock') if k=='amount' else
                field(k,physical_type='number',semantic_type='label',availability_role='postfact') if k=='y' else
                field(k,physical_type='number',semantic_type='measurement',availability_role='postfact') if k=='post' else
                field(k,physical_type='number',semantic_type='measurement') for k in rows[0]],
        primary_key=['id','code'],entity_key='device',entity_namespace='dev',event_time='event',known_at='pub',consumer_received_at='receipt',availability_clock='consumer_visible',label_mature_at='maturity',time_zone='UTC',availability='known_time',confirmed=True,review_note='Synthetic approved semantics')
    # Numeric-looking clocks intentionally use unknown physical types for source validation;
    # bad semantic classification is intentional to test compiler technical-field exclusion.
    for f in sem.fields:
        if f.source_column not in ('id','code','amount','y','post'):
            f.physical_type='unknown'
    sig=service.register_semantic('project-a',sem)
    dim=AssetSemantic(asset_id='dim',version_id='v1',shapes=['entity'],grain='device',fields=[field('device',physical_type='string',semantic_type='identifier'),field('capacity',physical_type='number',semantic_type='measurement')],primary_key=['device'],entity_key='device',entity_namespace='dev',availability='reviewed_static',confirmed=True,review_note='Synthetic fixed dimension')
    sd=service.register_semantic('project-a',dim)
    b=service.create_bundle('project-a',DatasetBundleInput(name='PIT proposal',confirm=True,assets=[AssetBinding(alias='panel',asset_id='panel',version_id='v1',semantic_sha256=sig['semantic_sha256']),AssetBinding(alias='dim',asset_id='dim',version_id='v1',semantic_sha256=sd['semantic_sha256'])],relations=[RelationRule(name='capacity',left_alias='panel',right_alias='dim',left_key='device',right_key='device',cardinality='many_to_one',temporal_join='current')]))
    req=FeatureProposalInput(bundle_id=b['bundle_id'],anchor_alias='panel',anchor_id='id',decision_at='event',target_column='y',lookback_seconds=86400*10)
    return service,req


def test_proposals_stable_read_only_and_compilable(tmp_path):
    service,req=fixture(tmp_path)
    app=FastAPI();app.include_router(create_data_foundation_router(service));client=TestClient(app)
    path='/api/v1/projects/{}/data-foundation/feature-candidates'
    out=client.post(path.format('project-a'),json=req.model_dump(mode='json'))
    assert out.status_code==200,out.text
    doc=out.json();assert doc==proposals(service,'project-a',req)
    assert doc['scope']=='schema_only_not_predictive_value' and doc['requires_full_preview']
    assert client.post(path.format('project-b'),json=req.model_dump(mode='json')).status_code==404
    rules=[FeatureRule.model_validate(r['rule']) for r in doc['candidates']]
    assert len({r.name for r in rules})==len(rules)
    assert {r.column for r in rules}=={'amount','capacity','y'}
    assert not any(r.column=='y' and r.operation=='direct' for r in rules)
    assert any(r.column=='capacity' and r.operation=='dimension_lookup' for r in rules)
    assert any(r.column=='y' and r.operation=='history_last' for r in rules)
    with service.catalog._db() as db: assert db.execute('select count(*) from df_task_views').fetchone()[0]==0
    spec=TaskViewInput(bundle_id=req.bundle_id,anchor_alias='panel',anchor_id='id',decision_at='event',target_column='y',training_cutoff=iso(15),features=rules,confirm=True)
    preview=service.preview_view('project-a',spec)
    last=next(r.name for r in rules if r.column=='y' and r.operation=='history_last')
    assert preview['sample_rows'][0][last] is None
    # At Jan 2 the Jan 1 label is mature; at Jan 3 the latest is Jan 2.
    assert preview['sample_rows'][1][last]==1 and preview['sample_rows'][2][last]==0
    view=service.publish_view('project-a',spec)
    assert view['row_count']==6
    assert service.view('project-a',view['view_id'])['history_contract'][last]['strict_past']


@pytest.mark.parametrize('column',['code','receipt','field_clock','post'])
def test_direct_requests_cannot_bypass_technical_or_postfact_guard(tmp_path,column):
    service,req=fixture(tmp_path)
    spec=TaskViewInput(bundle_id=req.bundle_id,anchor_alias='panel',anchor_id='id',decision_at='event',target_column='y',training_cutoff=iso(15),features=[FeatureRule(name='bad',source_alias='panel',operation='direct',column=column)],confirm=True)
    with pytest.raises(FoundationError,match='identity|PIT'):service.publish_view('project-a',spec)


def test_proposal_target_must_not_be_identity(tmp_path):
    service,req=fixture(tmp_path)
    with pytest.raises(FoundationError,match='identity or clock'):
        proposals(service,'project-a',req.model_copy(update={'target_column':'code'}))
