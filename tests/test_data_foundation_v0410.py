"""Real SQLite/CSV contract tests for reviewed multi-source task data (no fabricated training)."""
from __future__ import annotations

import csv
import hashlib
import sqlite3
import threading
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from timepilot.data_foundation.contracts import (AssetSemantic, FieldRule, FoundationError,
    AssetBinding, DatasetBundleInput, RelationRule, TaskViewInput, FeatureRule)
from timepilot.data_foundation.service import DataFoundationService
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.temporal import parse_time
from timepilot.data_foundation.inference import propose_shape, preview_csv


class Project:
    def __init__(self,path):
        self.home=path
        self._lock=threading.RLock()
        self.dbfile=path/'catalog.sqlite3'
        with self._db() as db:
            db.execute('CREATE TABLE projects(id TEXT PRIMARY KEY)')
            db.executemany('INSERT INTO projects VALUES (?)',[('project-a',),('project-b',)])
    def _db(self):
        db=sqlite3.connect(self.dbfile,timeout=10)
        db.row_factory=sqlite3.Row
        return db
    def get(self,pid):
        if pid not in ('project-a','project-b'):
            raise KeyError('No project')
        return {'id':pid}
    def writable(self,pid):
        return self.get(pid)


class Sources:
    def __init__(self,root):
        self.root=root
        self.files={}
    def add(self,aid,rows,*,pid='project-a'):
        path=self.root/(aid+'.csv')
        with path.open('w',encoding='utf-8',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=list(rows[0]))
            writer.writeheader();writer.writerows(rows)
        digest=hashlib.sha256(path.read_bytes()).hexdigest()
        fields=[{'name':col} for col in rows[0]]
        self.files[(pid,aid,'v1')]=(path,digest,fields,len(rows))
    def _physical(self,pid,aid,version):
        path,digest,fields,size=self.files[(pid,aid,version)]
        if hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
            raise FoundationError('Changed source bytes')
        return ({}, {'version_id':version,'data_sha256':digest},
                {'data_sha256':digest,'columns':fields,'row_count':size}, path)


def iso(day,hour=0):
    return f'2026-01-{day:02d}T{hour:02d}:00:00Z'


@pytest.fixture
def fixture(tmp_path):
    catalog=Project(tmp_path)
    source=Sources(tmp_path)
    source.add('orders', [
        {'order_id':'o1','device_id':'d1','decision_at':iso(3),'known_at':iso(2),
         'temp':'20','defect':'0','label_mature':iso(8)},
        {'order_id':'o2','device_id':'d1','decision_at':iso(6),'known_at':iso(5),
         'temp':'30','defect':'1','label_mature':iso(9)},
        {'order_id':'o3','device_id':'d2','decision_at':iso(6),'known_at':iso(5),
         'temp':'25','defect':'0','label_mature':iso(10)}])
    source.add('devices', [
        {'dimension_id':'v1','device_id':'d1','valid_from':iso(1),'valid_to':iso(5),
         'known_at':iso(1),'capacity':'100'},
        {'dimension_id':'v2','device_id':'d1','valid_from':iso(5),'valid_to':iso(15),
         'known_at':iso(5),'capacity':'200'},
        {'dimension_id':'v3','device_id':'d2','valid_from':iso(1),'valid_to':iso(15),
         'known_at':iso(1),'capacity':'300'}])
    source.add('maintenance', [
        {'event_id':'e1','device_id':'d1','event_time':iso(2),'known_at':iso(2), 'event_type':'repair'},
        {'event_id':'e2','device_id':'d1','event_time':iso(2),'known_at':iso(4), 'event_type':'repair'},
        {'event_id':'e3','device_id':'d1','event_time':iso(5),'known_at':iso(5), 'event_type':'repair'},
        {'event_id':'e4','device_id':'d2','event_time':iso(5),'known_at':iso(5), 'event_type':'inspection'}])
    source.add('topology', [
        {'edge_id':'a','src_id':'d1','dst_id':'d2','relation_type':'upstream','known_at':iso(2)},
        {'edge_id':'b','src_id':'d2','dst_id':'d1','relation_type':'downstream','known_at':iso(3)}])
    source.add('weather', [
        {'forecast_id':'f1','region':'r1','published_at':iso(2),
         'valid_at':iso(5),'temperature':'12'}])
    service=DataFoundationService(catalog,source)
    def semantic(aid, shape, *, entity='device_id', namespace='equipment', availability='known_time',
                 known='known_at', event=None, primary=None, validity=None, maturity=None, **extra):
        fields=list(source.files[('project-a',aid,'v1')][2])
        result=AssetSemantic(asset_id=aid,version_id='v1',shapes=shape,grain='one source row',
            fields=[FieldRule(source_column=f['name'],status='confirmed') for f in fields],
            primary_key=primary or [],entity_key=entity,entity_namespace=namespace,
            event_time=event,known_at=known if availability=='known_time' else None,
            valid_from=validity[0] if validity else None,valid_to=validity[1] if validity else None,
            label_mature_at=maturity,time_zone='UTC',availability=availability,
            confirmed=True,review_note='Reviewed by analyst',**extra)
        reg=service.register_semantic('project-a',result)
        return AssetBinding(alias=aid,asset_id=aid,version_id='v1',semantic_sha256=reg['semantic_sha256'])
    bindings=[
        semantic('orders',['table','label'],event='decision_at',primary=['order_id'],maturity='label_mature'),
        semantic('devices',['entity'],event=None,primary=['dimension_id'],validity=('valid_from','valid_to')),
        semantic('maintenance',['event'],event='event_time',primary=['event_id']),
        semantic('topology',['edge'],entity=None,namespace='equipment',primary=['edge_id'],
                 edge_source='src_id',edge_target='dst_id',edge_relation='relation_type'),
        semantic('weather',['external'],entity=None,namespace=None,known='published_at',
                 event='valid_at',primary=['forecast_id'],record_mode='forecast')]
    spec=DatasetBundleInput(name='Factory line quality',confirm=True,assets=bindings,
        relations=[
          RelationRule(name='device_dim',left_alias='orders',right_alias='devices',
             left_key='device_id',right_key='device_id',cardinality='many_to_one',temporal_join='asof_valid'),
          RelationRule(name='device_repairs',left_alias='orders',right_alias='maintenance',
             left_key='device_id',right_key='device_id',cardinality='one_to_many_event_count',
             temporal_join='lookback_event_count')])
    bundle=service.create_bundle('project-a',spec)
    task=TaskViewInput(bundle_id=bundle['bundle_id'],anchor_alias='orders',anchor_id='order_id',
        decision_at='decision_at',target_column='defect',training_cutoff=iso(15),confirm=True,
        features=[
            FeatureRule(name='temperature',source_alias='orders',operation='direct',column='temp'),
            FeatureRule(name='rated_capacity',source_alias='devices',operation='dimension_lookup',
                        relation='device_dim',column='capacity'),
            FeatureRule(name='repairs_last_week',source_alias='maintenance',operation='event_count',
                        relation='device_repairs',lookback_seconds=7*86400,
                        event_type_column='event_type',event_type_value='repair')])
    return service,source,bundle,task


def test_pit_joins_event_publication_and_sample_row_stability(fixture):
    service,_,bundle,task=fixture
    before=service.preview_view('project-a',task)
    assert before['row_count']==3
    assert before['columns']==['sample_id','source_row','entity_id','decision_at','target','label_mature_at','temperature','rated_capacity','repairs_last_week','feature_available_at']
    a,b,c=before['sample_rows']
    assert (a['rated_capacity'],b['rated_capacity'],c['rated_capacity'])==('100','200','300')
    assert (a['repairs_last_week'],b['repairs_last_week'],c['repairs_last_week'])==(1,3,0)
    # e2 was only published on Jan 4. Jan 3 view must exclude it.
    assert before['issues']=={'future_event_excluded':1,'future_dimension_excluded':1}
    assert service.preview_view('project-a',task)['sample_rows']==before['sample_rows']
    assert service.bundle('project-a',bundle['bundle_id'])['status']=='frozen'


def test_publish_dedup_signed_lineage_and_project_isolation(fixture):
    service,_,_,task=fixture
    one=service.publish_view('project-a',task)
    two=service.publish_view('project-a',task)
    assert one==two
    sample=service.preview_view('project-a',task)['sample_rows'][0]['sample_id']
    lineage=service.view('project-a',one['view_id'],sample_id=sample)['sample_lineage']
    assert {(x['alias'],x['source_row']) for x in lineage['source_rows']}=={
        ('orders',1),('devices',1),('maintenance',1)}
    with pytest.raises(KeyError):service.view('project-b',one['view_id'])
    with pytest.raises(KeyError):service.bundle('project-b',task.bundle_id)
    path=service.root/ hashlib.sha256('project-a'.encode()).hexdigest()[:24]/one['view_id']/'data.csv'
    path.write_text(path.read_text()+'bad',encoding='utf-8')
    with pytest.raises(FoundationError,match='signature mismatch|tampered'):
        service.view('project-a',one['view_id'])


def test_event_lookback_no_future_or_external_data(fixture):
    service,_,_,task=fixture
    assert service.preview_view('project-a',task)['row_count']==3
    # no unapproved graph/external features can silently be consumed
    changed=task.model_copy(update={'features':task.features+[FeatureRule(name='future_wx',source_alias='weather',
                                       operation='dimension_lookup',relation='device_dim',column='temperature')]})
    with pytest.raises(FoundationError):service.preview_view('project-a',changed)


def test_label_maturity_and_x_publication_fail_closed(fixture):
    service,source,_,task=fixture
    premature=task.model_copy(update={'training_cutoff':iso(9)})
    with pytest.raises(FoundationError,match='Label not mature'):
        service.preview_view('project-a',premature)
    source.add('orders',[{'order_id':'o1','device_id':'d1','decision_at':iso(3),
                         'known_at':iso(4),'temp':'20','defect':'0','label_mature':iso(8)}])
    with pytest.raises(FoundationError,match='Source version is stale|Changed source bytes'):
        service.preview_view('project-a',task)


def test_duplicate_dim_requires_valid_time_disjointness(fixture):
    service,_,bundle,task=fixture
    # Failure must happen at compile if overlapping dynamic dimensional rows exist.
    # Build a synthetic direct fixture to reach the exact temporal join invariant.
    from timepilot.data_foundation.task_views import compile_task_view
    anchor=AssetSemantic(asset_id='a',version_id='v1',shapes=['table'],grain='r',
        fields=[FieldRule(source_column=c,status='confirmed') for c in ['k','decision','known']],
        entity_key='k',entity_namespace='ns',known_at='known',availability='known_time',time_zone='UTC',confirmed=True,review_note='reviewed')
    dim=AssetSemantic(asset_id='b',version_id='v1',shapes=['entity'],grain='r',
        fields=[FieldRule(source_column=c,status='confirmed') for c in ['k','value','start','end','known']],
        entity_key='k',entity_namespace='ns',known_at='known',availability='known_time',
        valid_from='start',valid_to='end',time_zone='UTC',confirmed=True,review_note='reviewed')
    rel=RelationRule(name='r',left_alias='a',right_alias='b',left_key='k',right_key='k',
        cardinality='many_to_one',temporal_join='asof_valid')
    s=TaskViewInput(bundle_id='a'*24,anchor_alias='a',anchor_id='k',decision_at='decision',
         features=[FeatureRule(name='f',source_alias='b',operation='dimension_lookup',relation='r',column='value')])
    assets={'a':{'semantic':anchor,'data_sha256':'a'*64},
            'b':{'semantic':dim,'data_sha256':'b'*64}}
    rows={'a':[(1,{'k':'one','decision':iso(4),'known':iso(1)})],
          'b':[(1,{'k':'one','value':'3','start':iso(1),'end':iso(8),'known':iso(1)}),
               (2,{'k':'one','value':'4','start':iso(3),'end':iso(9),'known':iso(3)})]}
    with pytest.raises(FoundationError,match='non-unique'):
        compile_task_view(specification=s,bundle={'bundle_id':'a'*24,'relations':[rel.model_dump()]},assets=assets,rows=rows)


def test_invalid_cross_namespace_join_and_unreviewed_approval(fixture):
    service,source,bundle,task=fixture
    bad=AssetSemantic(asset_id='orders',version_id='v1',shapes=['table'],grain='r',
        fields=[FieldRule(source_column=f['name']) for f in source.files[('project-a','orders','v1')][2]])
    with pytest.raises(FoundationError):service.register_semantic('project-a',bad)
    mapping=DatasetBundleInput(name='Bad namespace',confirm=True,assets=bundle_assets(service),
        relations=[RelationRule(name='bad',left_alias='orders',right_alias='weather',
              left_key='device_id',right_key='region',cardinality='many_to_one',temporal_join='current')])
    with pytest.raises(FoundationError,match='namespace'):
        service.create_bundle('project-a',mapping)


def bundle_assets(service):
    with service.catalog._db() as db:
        row=db.execute('SELECT document FROM df_dataset_bundles LIMIT 1').fetchone()
    return [AssetBinding.model_validate(a) for a in __import__('json').loads(row['document'])['spec']['assets']]


def test_dst_ambiguity_and_proposal_not_a_confirmation():
    with pytest.raises(FoundationError,match='DST'):
        parse_time('2026-11-01 01:30:00','America/Los_Angeles',name='event_time')
    with pytest.raises(FoundationError,match='DST'):
        parse_time('2026-03-08 02:30:00','America/Los_Angeles',name='event_time')
    assert parse_time('2026-11-01T01:30:00-07:00',None,name='event_time').isoformat().endswith('+00:00')
    candidates=propose_shape(['src_id','dst_id','event_time'],[{'name':'event_time','suggested_role':'time'}])
    assert 'edge' in {x['shape'] for x in candidates['proposals']}
    assert candidates['review_required']


def test_api_contract_and_read_only_preview(fixture):
    service,_,bundle,task=fixture
    app=FastAPI();app.include_router(create_data_foundation_router(service))
    c=TestClient(app)
    response=c.get('/api/v1/projects/project-a/data-foundation/assets/orders/versions/v1/inspect')
    assert response.status_code==200
    assert response.json()['suggestions']['shapes']['review_required']
    bad=c.post('/api/v1/projects/project-a/data-foundation/task-views/preview',json={
        **task.model_dump(mode='json'),'features':[{'name':'x','source_alias':'orders',
        'operation':'direct','column':'defect'}]})
    assert bad.status_code==422
    preview=c.post('/api/v1/projects/project-a/data-foundation/task-views/preview',json=task.model_dump(mode='json'))
    assert preview.status_code==200 and preview.json()['row_count']==3
    with service.catalog._db() as db:
        assert db.execute('SELECT COUNT(*) FROM df_task_views').fetchone()[0]==0
    foreign=c.get('/api/v1/projects/project-b/data-foundation/bundles/'+bundle['bundle_id'])
    assert foreign.status_code==404


def test_semantic_register_primary_key_violation(tmp_path):
    catalog=Project(tmp_path)
    sources=Sources(tmp_path)
    sources.add('samples',[{'id':'x','amount':'1'},{'id':'x','amount':'2'}])
    service=DataFoundationService(catalog,sources)
    semantic=AssetSemantic(asset_id='samples',version_id='v1',shapes=['table'],grain='one row',
       fields=[FieldRule(source_column=c,status='confirmed') for c in ('id','amount')],
       primary_key=['id'],availability='reviewed_static',review_note='Human confirmed',confirmed=True)
    with pytest.raises(FoundationError,match='Duplicate primary key'):
        service.register_semantic('project-a',semantic)


def test_real_project_import_asset_semantics_and_bundle_api(tmp_path):
    """Real create_app + original CSV importer + project-bound GenericAssetStore."""
    from timepilot.api import create_app
    from timepilot.generic_assets import GenericAssetStore, PublishGeneral
    from timepilot.data_platform import DataPlatform
    app=create_app(home=tmp_path/'real_app',embedded_worker=False)
    with TestClient(app) as c:
        pid=c.post('/api/v1/projects',json={'name':'Foundation真实集成'}).json()['id']
        other=c.post('/api/v1/projects',json={'name':'其它项目'}).json()['id']
        source='sample_id,decision_at,known_at,load,target,label_mature\n'+(
            's1,2026-01-03T00:00:00Z,2026-01-02T00:00:00Z,4,0,2026-01-06T00:00:00Z\n'
            's2,2026-01-04T00:00:00Z,2026-01-03T00:00:00Z,7,1,2026-01-07T00:00:00Z\n')
        res=c.post(f'/api/v1/projects/{pid}/imports',files=[('files',('train.csv',source.encode()))])
        assert res.status_code==201,res.text
        iid=res.json()['import_id']
        region=app.state.smart_import.manifest(iid)['candidates'][0]['candidate_id']
        generic=GenericAssetStore(app.state.smart_import)
        meta=generic.publish(iid,region,PublishGeneral(name='Train rows',confirm=True))
        app.state.projects.attach_generic(pid,iid,region,meta['version_id'],'native-test-id')
        platform=DataPlatform(app.state.projects,None,generic)
        record=platform.register(pid,{'native_asset_id':'native-test-id','import_id':iid,
            'candidate_id':region,'version_id':meta['version_id']},meta)
        aid=record['asset_id']
        endpoint=f'/api/v1/projects/{pid}/data-foundation'
        suggestion=c.get(f'{endpoint}/assets/{aid}/versions/{meta["version_id"]}/inspect')
        assert suggestion.status_code==200,suggestion.text
        assert suggestion.json()['suggestions']['shapes']['review_required']
        assert c.get(f'/api/v1/projects/{other}/data-foundation/assets/{aid}/versions/{meta["version_id"]}/inspect').status_code==404
        fields=[{'source_column':f['name'],'status':'confirmed',
                 'physical_type':f['physical_type']} for f in meta['columns']]
        sem={'asset_id':aid,'version_id':meta['version_id'],'grain':'source sample',
             'shapes':['table','label'],'fields':fields,'primary_key':['sample_id'],
             'event_time':'decision_at','known_at':'known_at','label_mature_at':'label_mature',
             'time_zone':'UTC','availability':'known_time','confirmed':True,'review_note':'reviewed by analyst'}
        approval=c.post(f'{endpoint}/semantics',json=sem)
        assert approval.status_code==201,approval.text
        binding={'alias':'samples','asset_id':aid,'version_id':meta['version_id'],
                 'semantic_sha256':approval.json()['semantic_sha256']}
        bundle=c.post(f'{endpoint}/bundles',json={'name':'Sample view','confirm':True,'assets':[binding]})
        assert bundle.status_code==201,bundle.text
        spec={'bundle_id':bundle.json()['bundle_id'],'anchor_alias':'samples',
              'anchor_id':'sample_id','decision_at':'decision_at','target_column':'target',
              'training_cutoff':'2026-01-10T00:00:00Z','confirm':True,
              'features':[{'name':'load_x','source_alias':'samples','operation':'direct','column':'load'}]}
        preview=c.post(f'{endpoint}/task-views/preview',json=spec)
        assert preview.status_code==200,preview.text
        assert preview.json()['row_count']==2 and preview.json()['sample_rows'][0]['load_x']=='4'
        published=c.post(f'{endpoint}/task-views/materialize',json=spec)
        assert published.status_code==201,published.text
        assert published.json()['state']=='materialized'
        fetched=c.get(f'{endpoint}/task-views/{published.json()["view_id"]}')
        assert fetched.status_code==200 and fetched.json()['row_count']==2
        assert c.get(f'/api/v1/projects/{other}/data-foundation/task-views/{published.json()["view_id"]}').status_code==404


def test_hard_validation_of_known_time_graph_and_external_contracts():
    fields=[FieldRule(source_column=c,status='confirmed') for c in
            ('src_id','dst_id','rel','edge_id','known_at')]
    with pytest.raises(ValueError,match='Graph edges need'):
        AssetSemantic(asset_id='graph',version_id='v1',grain='edge',shapes=['edge'],fields=fields,
                      primary_key=['edge_id'],known_at='known_at',availability='known_time',
                      time_zone='UTC',entity_namespace='network',review_note='reviewed',confirmed=True)
    graph=AssetSemantic(asset_id='graph',version_id='v1',grain='edge',shapes=['edge'],fields=fields,
                      primary_key=['edge_id'],known_at='known_at',availability='known_time',
                      time_zone='UTC',entity_namespace='network',edge_source='src_id',
                      edge_target='dst_id',edge_relation='rel',review_note='reviewed',confirmed=True)
    assert graph.edge_source=='src_id'
    with pytest.raises(ValueError,match='External source requires'):
        AssetSemantic(asset_id='external',version_id='v1',grain='weather',shapes=['external'],
                      fields=[FieldRule(source_column=c,status='confirmed')
                              for c in ('event_time','known_at')],
                      event_time='event_time',known_at='known_at',availability='known_time',
                      time_zone='UTC',review_note='reviewed',confirmed=True)
    with pytest.raises(ValueError,match='explicit UTC offset'):
        TaskViewInput(bundle_id='a'*24,anchor_alias='main',anchor_id='id',decision_at='time',
                      training_cutoff='2026-01-10',features=[FeatureRule(name='x',source_alias='main',
                                                                       operation='direct',column='v')])


def test_real_unknown_or_late_available_x_fails_closed():
    from timepilot.data_foundation.task_views import compile_task_view
    sem=AssetSemantic(asset_id='a',version_id='v1',grain='batch',shapes=['table'],
                      fields=[FieldRule(source_column=c,status='confirmed') for c in ('id','decision','value','known')],
                      known_at='known',availability='known_time',time_zone='UTC',
                      review_note='reviewed',confirmed=True)
    spec=TaskViewInput(bundle_id='a'*24,anchor_alias='main',anchor_id='id',decision_at='decision',
                       features=[FeatureRule(name='feature',source_alias='main',operation='direct',column='value')])
    asset={'main':{'semantic':sem,'data_sha256':'a'*64}}
    data={'main':[(1,{'id':'one','decision':iso(3),'known':iso(5),'value':'99'})]}
    with pytest.raises(FoundationError,match='publication is later'):
        compile_task_view(specification=spec,bundle={'bundle_id':'a'*24,'relations':[]},assets=asset,rows=data)
    uncertain=sem.model_copy(update={'known_at':None,'availability':'unknown'})
    with pytest.raises(FoundationError,match='unreviewed'):
        compile_task_view(specification=spec,bundle={'bundle_id':'a'*24,'relations':[]},
                          assets={'main':{'semantic':uncertain,'data_sha256':'a'*64}},rows=data)


def test_field_physical_type_is_verified_on_complete_source_rows(tmp_path):
    catalog=Project(tmp_path)
    files=Sources(tmp_path)
    files.add('broken',[{'id':'a','weight':'12.0'},{'id':'b','weight':'not-a-number'}])
    service=DataFoundationService(catalog,files)
    sem=AssetSemantic(asset_id='broken',version_id='v1',grain='one row',shapes=['table'],
                      fields=[FieldRule(source_column='id',status='confirmed'),
                              FieldRule(source_column='weight',physical_type='number',status='confirmed')],
                      availability='reviewed_static',review_note='reviewed',confirmed=True)
    with pytest.raises(FoundationError,match='Non-numeric'):
        service.register_semantic('project-a',sem)


def test_synthetic_fixture_repeated_generation_and_kinds(tmp_path):
    import sys
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
    from generate_data_foundation_cases_v0410 import build
    a=build(tmp_path/'a');b=build(tmp_path/'b')
    assert a==b
    assert len(a['assets'])==11
    assert a['assets']['orders']['rows']==120
    assert a['assets']['negative_late_event']['expected']['exclude_before']
    for name,item in a['assets'].items():
        assert hashlib.sha256((tmp_path/'a'/(name+'.csv')).read_bytes()).hexdigest()==item['sha256']


def test_view_export_and_rows_are_integrity_checked(fixture):
    service,_,_,task=fixture
    receipt=service.publish_view('project-a',task)
    vid=receipt['view_id']
    app=FastAPI();app.include_router(create_data_foundation_router(service))
    client=TestClient(app)
    uri=f'/api/v1/projects/project-a/data-foundation/task-views/{vid}'
    result=client.get(uri+'/rows?limit=1&offset=1')
    assert result.status_code==200
    assert result.json()['items'][0]['temperature']=='30'
    assert client.get(uri+'/rows?limit=1000').status_code==422
    download=client.get(uri+'/download')
    assert download.status_code==200
    assert hashlib.sha256(download.content).hexdigest()==receipt['data_sha256']
    assert client.get(uri.replace('project-a','project-b')+'/download').status_code==404
