"""v0.41.3 real project/CSV-backed PIT, graph, interval, forecast and lineage tests."""
from __future__ import annotations

import csv
import json
from datetime import datetime, timezone, timedelta

import pytest

from test_data_foundation_v0410 import Project, Sources, iso
from timepilot.data_foundation.contracts import (
    AssetSemantic, FieldRule, AssetBinding, DatasetBundleInput, FeatureRule,
    RelationRule, RelationProposalInput, TaskViewInput, FoundationError,
)
from timepilot.data_foundation.service import DataFoundationService


@pytest.fixture
def mesh(tmp_path):
    catalog=Project(tmp_path)
    data=Sources(tmp_path)
    data.add('samples', [
        {'id':f'o{i}','device_id':'d1','decision_at':iso(day),'target_at':iso(future),
         'known_at':iso(day-1),'y':str(i),'label_mature_at':iso(16)}
        for i,(day,future) in enumerate(((3,5),(6,7),(8,10),(12,15)),1)
    ])
    data.add('edges', [
        {'edge_id':'e1','src':'d1','dst':'d2','kind':'flow','known_at':iso(1),
         'valid_from':iso(1),'valid_to':iso(6)},
        {'edge_id':'e2','src':'d1','dst':'d3','kind':'flow','known_at':iso(5),
         'valid_from':iso(5),'valid_to':iso(20)},
        {'edge_id':'e3','src':'d2','dst':'d1','kind':'flow','known_at':iso(4),
         'valid_from':iso(4),'valid_to':iso(20)},
        {'edge_id':'e4','src':'d1','dst':'d3','kind':'flow','known_at':iso(5),
         'valid_from':iso(5),'valid_to':iso(20)},
        {'edge_id':'e5','src':'d1','dst':'d4','kind':'flow','known_at':iso(9),
         'valid_from':iso(7),'valid_to':iso(20)},
        {'edge_id':'e6','src':'d1','dst':'d5','kind':'flow','known_at':iso(1),
         'valid_from':iso(1),'valid_to':iso(2)},
    ])
    data.add('events', [
        {'event_id':'p1','device_id':'d1','event_type':'shutdown','start':iso(2),
         'end':iso(10),'known_at':iso(1)},
        {'event_id':'p2','device_id':'d1','event_type':'shutdown','start':iso(7),
         'end':iso(13),'known_at':iso(9)},
    ])
    data.add('forecasts', [
        {'forecast_id':'f1','device_id':'d1','valid_at':iso(5),'known_at':iso(1),'measure':'10'},
        {'forecast_id':'f2','device_id':'d1','valid_at':iso(5),'known_at':iso(4),'measure':'99'},
        {'forecast_id':'f3','device_id':'d1','valid_at':iso(7),'known_at':iso(5),'measure':'12'},
        {'forecast_id':'f4','device_id':'d1','valid_at':iso(10),'known_at':iso(9),'measure':'99'},
        {'forecast_id':'f5','device_id':'d1','valid_at':iso(15),'known_at':iso(11),'measure':'14'},
    ])
    service=DataFoundationService(catalog,data)
    def bind(name,shape,*,entity='device_id',event=None,validity=None,
             maturity=None,mode='unknown',edge=None):
        path,_,columns,_=data.files[('project-a',name,'v1')]
        semantic=AssetSemantic(asset_id=name,version_id='v1',shapes=[shape],
            grain=f'one reviewed {shape} record',
            fields=[FieldRule(source_column=c['name'],status='confirmed',
                semantic_type=('measurement' if c['name'] in ('y','measure') else 'unknown'),
                physical_type=('float' if c['name'] in ('y','measure') else 'text'))
                for c in columns],
            primary_key=[{'samples':'id','events':'event_id','edges':'edge_id',
                          'forecasts':'forecast_id'}[name]],
            entity_key=entity,entity_namespace='equipment',
            event_time=event,known_at='known_at',
            valid_from=validity[0] if validity else None,
            valid_to=validity[1] if validity else None,
            label_mature_at=maturity,record_mode=mode,
            edge_source=edge[0] if edge else None,
            edge_target=edge[1] if edge else None,
            edge_relation=edge[2] if edge else None,
            time_zone='UTC',availability='known_time',confirmed=True,
            review_note='Manually reviewed data and availability contract')
        reg=service.register_semantic('project-a',semantic)
        return AssetBinding(alias=name,asset_id=name,version_id='v1',
                            semantic_sha256=reg['semantic_sha256'])
    a=bind('samples','label',event='decision_at',maturity='label_mature_at')
    b=bind('edges','edge',entity=None,validity=('valid_from','valid_to'),
           edge=('src','dst','kind'))
    c=bind('events','event',event='start',validity=('start','end'),mode='planned')
    d=bind('forecasts','external',event='valid_at',mode='forecast')
    proposals=service.suggest_relations('project-a',RelationProposalInput(
        assets=[a,b,c,d],anchor_alias='samples'))['candidates']
    relations=[RelationRule.model_validate({key:proposed[key] for key in (
        'name','left_alias','right_alias','left_key','right_key','cardinality','temporal_join')})
        for proposed in proposals]
    bundle=service.create_bundle('project-a',DatasetBundleInput(name='Factory graph + events',
        assets=[a,b,c,d],relations=relations,confirm=True))
    features=[
        FeatureRule(name='out_degree',source_alias='edges',operation='graph_out_degree',
                    relation='rel_edges_out',relation_type_value='flow'),
        FeatureRule(name='in_degree',source_alias='edges',operation='graph_in_degree',
                    relation='rel_edges_in'),
        FeatureRule(name='outages_active',source_alias='events',operation='event_active_count',
                    relation='rel_events',event_type_column='event_type',event_type_value='shutdown'),
        FeatureRule(name='outage_seconds',source_alias='events',operation='event_interval_seconds',
                    relation='rel_events',lookback_seconds=7*86400),
        FeatureRule(name='weather_forecast',source_alias='forecasts',operation='external_value',
                    relation='rel_forecasts',column='measure'),
    ]
    spec=TaskViewInput(bundle_id=bundle['bundle_id'],anchor_alias='samples',anchor_id='id',
                       decision_at='decision_at',target_at='target_at',target_column='y',
                       training_cutoff=iso(20),features=features,confirm=True)
    return service,data,bundle,spec,proposals


def test_advanced_pit_values_signed_lineage_and_repeatability(mesh):
    service,_,_,spec,proposals=mesh
    assert {p['temporal_join'] for p in proposals} == {
        'graph_snapshot','lookback_event_count','asof_external'}
    assert {p['name'] for p in proposals} == {
        'rel_edges_out','rel_edges_in','rel_events','rel_forecasts'}
    preview=service.preview_view('project-a',spec)
    assert preview['row_count']==4
    a,b,c,d=preview['sample_rows']
    assert [r['out_degree'] for r in (a,b,c,d)]==[1,1,1,2]
    assert [r['in_degree'] for r in (a,b,c,d)]==[0,1,1,1]
    assert [r['outages_active'] for r in (a,b,c,d)]==[1,1,1,1]
    assert [r['weather_forecast'] for r in (a,b,c,d)]==['10','12',None,'14']
    assert a['outage_seconds']==86400.0
    assert b['outage_seconds']==4*86400.0
    assert c['outage_seconds']==6*86400.0
    assert d['outage_seconds']==10*86400.0
    assert preview['issues']['future_external_excluded']>=1
    assert preview['issues']['future_graph_excluded']>=1
    assert preview['issues']['future_event_excluded']>=1
    assert all(r['feature_available_at']<=r['decision_at'] for r in (a,b,c,d))
    issued=service.publish_view('project-a',spec)
    assert service.publish_view('project-a',spec)==issued
    opened=service.view('project-a',issued['view_id'],sample_id=a['sample_id'])
    assert opened['advanced_contract']['weather_forecast']['target_clock']=='target_at'
    assert ('forecasts',1) in {(r['alias'],r['source_row']) for r in opened['sample_lineage']['source_rows']}
    assert ('forecasts',2) not in {(r['alias'],r['source_row']) for r in opened['sample_lineage']['source_rows']}
    assert 'target_at' in opened['columns']
    assert 'weather_forecast' in opened['columns']


def test_external_forecast_rejects_unreviewed_target_clock_and_wrong_direction(mesh):
    f,_,_,spec,_=mesh
    with pytest.raises(FoundationError,match='target_at'):
        f.preview_view('project-a',spec.model_copy(update={'target_at':None}))
    flipped=spec.model_copy(update={'features':[FeatureRule(
        name='wrong_direction',source_alias='edges',operation='graph_out_degree',
        relation='rel_edges_in')]})
    with pytest.raises(FoundationError,match='direction'):
        f.preview_view('project-a',flipped)
    with pytest.raises(FoundationError,match='Forecast|forecast|reviewed|relation'):
        f.preview_view('project-a',spec.model_copy(update={'features':[FeatureRule(
            name='wrong_source',source_alias='events',operation='external_value',
            relation='rel_events',column='event_type')]}))


def test_actual_interval_with_future_final_end_is_blocked(mesh):
    f,data,bundle,spec,_=mesh
    rows=list(csv.DictReader(data.files[('project-a','events','v1')][0].open()))
    source=f._source('project-a','events','v1')
    event_sem,_,_=f.semantic('project-a','events','v1',next(
        b['semantic_sha256'] for b in f.bundle('project-a',spec.bundle_id)['assets'] if b['alias']=='events'))
    actual=event_sem.model_copy(update={'record_mode':'actual'})
    assets={}
    records={}
    for binding in f.bundle('project-a',spec.bundle_id)['assets']:
        s,src,_=f.semantic('project-a',binding['asset_id'],binding['version_id'],binding['semantic_sha256'])
        assets[binding['alias']]={'semantic':actual if binding['alias']=='events' else s,
                                  'data_sha256':src['version']['data_sha256']}
        records[binding['alias']]=[(i+1,row) for i,row in enumerate(csv.DictReader(
            src['path'].open(encoding='utf-8')))]
    from timepilot.data_foundation.task_views import compile_task_view
    with pytest.raises(FoundationError,match='Actual event end'):
        compile_task_view(specification=spec,bundle=f.bundle('project-a',spec.bundle_id),
                          assets=assets,rows=records)


def test_late_external_revision_and_ambiguous_forecast_are_rejected(mesh):
    f,_,_,spec,_=mesh
    bundle=f.bundle('project-a',spec.bundle_id)
    assets={};records={}
    for binding in bundle['assets']:
        s,src,_=f.semantic('project-a',binding['asset_id'],binding['version_id'],binding['semantic_sha256'])
        assets[binding['alias']]={'semantic':s,'data_sha256':src['version']['data_sha256']}
        with src['path'].open(encoding='utf-8') as stream:
            records[binding['alias']]=[(i+1,dict(row)) for i,row in enumerate(csv.DictReader(stream))]
    # Same publication timestamp, same entity+forecast validity, different values.
    new=dict(records['forecasts'][0][1]);new.update({'forecast_id':'dup','measure':'999'})
    records['forecasts'].append((99,new))
    from timepilot.data_foundation.task_views import compile_task_view
    with pytest.raises(FoundationError,match='ambiguous revisions'):
        compile_task_view(specification=spec,bundle=bundle,assets=assets,rows=records)
    # A historical actual weather reading for a future target cannot be accepted.
    records['forecasts'].pop()
    assets['forecasts']['semantic']=assets['forecasts']['semantic'].model_copy(update={'record_mode':'actual'})
    with pytest.raises(FoundationError,match='Post-hoc actual'):
        compile_task_view(specification=spec,bundle=bundle,assets=assets,rows=records)


def test_no_unreviewed_cross_namespace_graph_or_invalid_relation(mesh):
    f,_,_,spec,_=mesh
    bundle=f.bundle('project-a',spec.bundle_id)
    with pytest.raises(ValueError,match='matching reviewed'):
        RelationRule(name='bad',left_alias='samples',right_alias='edges',
            left_key='device_id',right_key='src',cardinality='one_to_many_graph',
            temporal_join='current')
    bad=spec.model_copy(update={'features':[FeatureRule(
        name='wrong',source_alias='edges',operation='dimension_lookup',
        relation='rel_edges_out',column='kind')]})
    with pytest.raises(FoundationError,match='Unaggregated'):
        f.preview_view('project-a',bad)
    # Column names cannot shadow training evidence.
    collision=spec.model_copy(update={'features':[FeatureRule(
        name='target_at',source_alias='edges',operation='graph_out_degree',
        relation='rel_edges_out')]})
    with pytest.raises(FoundationError,match='reserved'):
        f.preview_view('project-a',collision)


def test_prediction_target_clock_cannot_be_disguised_as_direct_x(mesh):
    service,_,_,spec,_=mesh
    disguised=spec.model_copy(update={'features':[FeatureRule(
        name='future_calendar_accidental',source_alias='samples',operation='direct',
        column='target_at')]})
    with pytest.raises(FoundationError,match='prediction clock'):
        service.preview_view('project-a',disguised)
