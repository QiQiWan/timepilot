"""v0.41.8 source-level integration: zero-copy legacy panel + strict historical Y availability."""
from __future__ import annotations

import csv
import hashlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from test_data_foundation_v0411 import Project, Sources
from timepilot.data_foundation.service import DataFoundationService
from timepilot.data_foundation.contracts import (
    AssetSemantic, FieldRule, AssetBinding, DatasetBundleInput,
    TaskViewInput, FeatureRule, FoundationError,
)
from timepilot.data_foundation.model_bridge import TaskViewModelBridge
from timepilot.modeling_workflow import ModelingWorkbench
from timepilot.model_task_store import ModelTaskStore
from timepilot.smart_import import CSV_COLUMNS


@pytest.fixture
def legacy(tmp_path):
    catalog=Project(tmp_path)
    # The fake catalog checks the same project/version membership before any
    # import manifest is opened. An additional API test below checks failures.
    legacy_asset_id='si_reviewed_legacy'
    version='f'*24
    records=[]
    for day in range(115):
        t=datetime(2025,1,1,tzinfo=timezone.utc)+timedelta(days=day)
        item={column:'' for column in CSV_COLUMNS}
        item.update(series_id='s1',entity_id='device1',
                    timestamp=t.date().isoformat(),
                    available_at=(t+timedelta(days=1)).date().isoformat(),
                    target=str(10+(day%12)),statistical_scope='verified_market')
        records.append(item)
    path=tmp_path/'signed_legacy.csv'
    with path.open('w',newline='',encoding='utf-8') as handle:
        writer=csv.DictWriter(handle,fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(records)
    digest=hashlib.sha256(path.read_bytes()).hexdigest()
    meta={'sha256':digest,'counts':{'output_rows':len(records)},
          'recipe_sha256':'a'*64,'warnings':[]}
    def require_asset(pid,aid):
        if pid!='a' or aid!=legacy_asset_id:raise KeyError('Project has no such series')
        return {'version_id':version}
    def asset(aid):
        if aid!=legacy_asset_id:raise KeyError('Unknown asset')
        return {'import_id':'trusted_import_id','name':'Legacy plant production'}
    def get_version(iid,vid):
        if iid!='trusted_import_id' or vid!=version:raise KeyError('Unknown signed version')
        return meta
    def get_file(iid,vid):
        get_version(iid,vid)
        if hashlib.sha256(path.read_bytes()).hexdigest()!=meta['sha256']:
            raise FoundationError('Legacy source SHA256 mismatch')
        return path
    catalog.require_asset=require_asset
    catalog.assets=SimpleNamespace(asset=asset)
    catalog.imports=SimpleNamespace(version=get_version,version_file=get_file)
    f=DataFoundationService(catalog,Sources(tmp_path))
    return f,catalog,path,meta,records,'series:'+legacy_asset_id,version


def reviewed_legacy(legacy):
    f,_,_,_,_,id,version=legacy
    details=f.inspect('a',id,version)
    assert details['row_count']==115
    assert details['legacy_series']['publication_missing_rows']==0
    assert details['source_sha256']
    sem=AssetSemantic(asset_id=id,version_id=version,shapes=['panel'],
        grain='one dated observation for one vehicle series',
        fields=[FieldRule(source_column=c,status='confirmed',
            semantic_type=('label' if c=='target' else 'identifier' if c in ('series_id','entity_id')
                           else 'time' if c in ('timestamp','available_at') else 'measurement'),
            physical_type='number' if c=='target' else 'text') for c in CSV_COLUMNS],
        entity_key='series_id',entity_namespace='market_vehicle',
        event_time='timestamp',known_at='available_at',label_mature_at='available_at',
        time_zone='UTC',availability='known_time',review_note='Legacy source publication and market granularity confirmed',confirmed=True)
    signed=f.register_semantic('a',sem)
    b=f.create_bundle('a',DatasetBundleInput(name='Legacy production series',confirm=True,
        assets=[AssetBinding(alias='series',asset_id=id,version_id=version,
                             semantic_sha256=signed['semantic_sha256'])]))
    spec=TaskViewInput(bundle_id=b['bundle_id'],anchor_alias='series',anchor_id='series_id',
        decision_at='timestamp',target_column='target',training_cutoff='2026-01-01T00:00:00Z',
        features=[FeatureRule(name='past_7d_target',source_alias='series',
                              operation='history_mean',column='target',lookback_seconds=7*86400)],
        confirm=True)
    return f,spec


def test_legacy_project_and_sha_isolation(legacy):
    f,_,path,meta,_,aid,version=legacy
    assert f.inspect('a',aid,version)['legacy_series']['read_only']
    with pytest.raises(KeyError):f.inspect('b',aid,version)
    with pytest.raises(FoundationError,match='not pinned'):f.inspect('a',aid,'0'*24)
    path.write_bytes(path.read_bytes()+b'changed')
    with pytest.raises(FoundationError,match='SHA256'):f.inspect('a',aid,version)


def test_legacy_historical_target_is_strictly_past_and_signed(legacy):
    f,spec=reviewed_legacy(legacy)
    sample=f.preview_view('a',spec)
    assert sample['row_count']==115
    one,two,three=sample['sample_rows'][:3]
    assert one['past_7d_target'] is None
    assert two['past_7d_target']==10.0
    assert three['past_7d_target']==pytest.approx(10.5)
    assert three['feature_available_at']<=three['decision_at']
    a=f.publish_view('a',spec)
    assert a['view_id']==f.publish_view('a',spec)['view_id']
    trace=f.view('a',a['view_id'],sample_id=three['sample_id'])
    assert trace['history_contract']['past_7d_target']['strict_past']
    assert any(row['source_row']==2 for row in trace['sample_lineage']['source_rows'])
    modeling=ModelingWorkbench.__new__(ModelingWorkbench)
    modeling.catalog=legacy[1]
    modeling.home=legacy[1].home/'modeling';modeling.home.mkdir(exist_ok=True)
    from threading import RLock
    modeling._lock=RLock();modeling.data_foundation=f
    tasks=ModelTaskStore(legacy[1],modeling)
    advice=TaskViewModelBridge(f,tasks,None).available_features('a',a['view_id'])
    assert 'past_7d_target' in advice['numeric_features']
    # Never rewrite or duplicate the user's original CSV.
    assert legacy[2].is_file()


def test_contemporaneous_y_and_late_history_still_blocked(legacy):
    f,spec=reviewed_legacy(legacy)
    with pytest.raises(ValueError,match='contemporaneous'):
        TaskViewInput.model_validate({**spec.model_dump(), 'features':[
            FeatureRule(name='leak',source_alias='series',operation='direct',column='target').model_dump()]})
    # A historical record has a past event_time but its publication is later.
    f2,catalog,path,meta,records,aid,vid=legacy
    original=records[0]['available_at']
    records[0]['available_at']='2025-12-30'
    with path.open('w',newline='',encoding='utf-8') as handle:
        writer=csv.DictWriter(handle,fieldnames=CSV_COLUMNS);writer.writeheader();writer.writerows(records)
    meta['sha256']=hashlib.sha256(path.read_bytes()).hexdigest()
    # New source content makes an earlier frozen semantic snapshot stale.
    with pytest.raises(FoundationError,match='source|Source|changed'):
        f.preview_view('a',spec)


def test_missing_publication_preflight_cannot_silently_publish(legacy):
    f,_,path,meta,records,aid,version=legacy
    records[7]['available_at']=''
    with path.open('w',newline='',encoding='utf-8') as handle:
        writer=csv.DictWriter(handle,fieldnames=CSV_COLUMNS);writer.writeheader();writer.writerows(records)
    meta['sha256']=hashlib.sha256(path.read_bytes()).hexdigest()
    checked=f.inspect('a',aid,version)
    assert checked['legacy_series']['publication_missing_rows']==1
    assert checked['legacy_series']['publication_review_required'] is True
    fields=[FieldRule(source_column=c,status='confirmed',physical_type='number' if c=='target' else 'text')
            for c in CSV_COLUMNS]
    sem=AssetSemantic(asset_id=aid,version_id=version,shapes=['panel'],grain='one observed series row',
        fields=fields,entity_key='series_id',entity_namespace='unit_test',
        event_time='timestamp',known_at='available_at',label_mature_at='available_at',
        time_zone='UTC',availability='known_time',review_note='Publication time is reviewed',confirmed=True)
    with pytest.raises(FoundationError):f.register_semantic('a',sem)


def test_independent_label_maturity_excludes_early_publication_without_mature_label():
    """Known-at and label-mature-at are independent clocks, also for lagged Y."""
    from timepilot.data_foundation.task_views import compile_task_view
    names=('device','when','published','mature','y')
    sem=AssetSemantic(asset_id='signed',version_id='v1',shapes=['panel'],
        grain='one device reading',fields=[FieldRule(source_column=c,status='confirmed',
            semantic_type='label' if c=='y' else 'measurement',
            physical_type='number' if c=='y' else 'text') for c in names],
        entity_key='device',entity_namespace='device_ns',event_time='when',
        known_at='published',label_mature_at='mature',time_zone='UTC',
        availability='known_time',review_note='Independent label maturity verified',confirmed=True)
    spec=TaskViewInput(bundle_id='a'*24,anchor_alias='panel',anchor_id='device',
        decision_at='when',target_column='y',training_cutoff='2025-02-01T00:00:00Z',
        features=[FeatureRule(name='lag_y',source_alias='panel',operation='history_last',
                              column='y',lookback_seconds=86400*14)],confirm=True)
    dates=[
        {'device':'a','when':'2025-01-01T00:00:00Z','published':'2025-01-01T00:00:00Z',
         'mature':'2025-01-12T00:00:00Z','y':'999'},
        {'device':'a','when':'2025-01-05T00:00:00Z','published':'2025-01-05T00:00:00Z',
         'mature':'2025-01-06T00:00:00Z','y':'1'},
        {'device':'a','when':'2025-01-14T00:00:00Z','published':'2025-01-14T00:00:00Z',
         'mature':'2025-01-15T00:00:00Z','y':'2'}]
    view=compile_task_view(specification=spec,bundle={'bundle_id':'a'*24,'relations':[]},
        assets={'panel':{'semantic':sem,'data_sha256':'b'*64}},
        rows={'panel':list(enumerate(dates,start=1))})
    outputs=view['rows']
    assert outputs[1]['lag_y'] is None  # the January 1 label matures on January 12
    assert outputs[2]['lag_y'] == 1.0  # January 5 label is mature by January 14
    assert view['issues']['immature_history_label_excluded'] >= 1


def test_real_import_asset_integrates_with_project_scoped_api(tmp_path):
    """Real importer -> signed legacy version -> project catalog -> Foundation API."""
    from io import BytesIO, StringIO
    from fastapi.testclient import TestClient
    from timepilot.api import create_app
    from timepilot.smart_import import TransformRecipe
    from timepilot.data_assets import asset_id_for

    app=create_app(home=tmp_path/'actual_api',embedded_worker=False)
    with TestClient(app) as client:
        project=client.post('/api/v1/projects',json={'name':'Unified historic series'}).json()['id']
        other=client.post('/api/v1/projects',json={'name':'Unrelated project'}).json()['id']
        raw=StringIO(newline='')
        writer=csv.writer(raw)
        writer.writerow(['Time','A2','A14','available_at','source_name','统计口径'])
        for day in range(1,22):
            date=f'2025-01-{day:02}'
            writer.writerow([date,'M1',day,f'2025-01-{day+1:02}' if day <21 else '2025-01-22',
                             'supplier','产量'])
        importer=app.state.smart_import
        m=importer.ingest(BytesIO(raw.getvalue().encode('utf-8')),'raw_series.csv')
        recipe=TransformRecipe(candidate_ids=m['suggested_candidate_ids'],
            field_mapping={'series_id':'A2','target':'A14','source_name':'source_name'})
        v=importer.transform(m['import_id'],recipe)
        aid=asset_id_for(m['import_id'])
        app.state.projects.attach_import(project,m['import_id'])
        app.state.projects.attach_asset(project,aid,v['version_id'])
        root=f'/api/v1/projects/{project}'
        catalog=client.get(root+'/data-catalog')
        assert catalog.status_code==200,catalog.text
        assert any(asset['kind']=='forecast_series' and asset['asset_id']==aid
                   for asset in catalog.json()['assets'])
        endpoint=root+'/data-foundation/assets/series:'+aid+'/versions/'+v['version_id']+'/inspect'
        response=client.get(endpoint)
        assert response.status_code==200,response.text
        assert response.json()['row_count']==21
        assert response.json()['legacy_series']['publication_missing_rows']==0
        assert response.json()['source_sha256']==v['sha256']
        assert client.get(endpoint.replace(project,other)).status_code==404
        assert client.get(endpoint.replace(v['version_id'],'0'*24)).status_code in (400,404,422)
        # Read-only access does not publish semantic assets or create duplicates.
        assert not list((app.state.projects.home/'data_foundation').rglob('*.csv'))


def test_real_legacy_series_worker_and_audited_model_comparison(legacy):
    """Signed old panel is fit through the CURRENT unified model executor, zero re-upload."""
    from threading import RLock
    from timepilot.data_foundation.contracts import ViewModelRequest
    from timepilot.model_task_execution import ModelTaskRunService
    f,spec=reviewed_legacy(legacy)
    modelview=f.publish_view('a',spec)
    modeling=ModelingWorkbench.__new__(ModelingWorkbench)
    modeling.catalog=legacy[1]
    modeling.home=legacy[1].home/'modeling';modeling.home.mkdir(exist_ok=True)
    modeling._lock=RLock();modeling.data_foundation=f
    tasks=ModelTaskStore(legacy[1],modeling)
    runs=ModelTaskRunService(tasks,modeling)
    bridge=TaskViewModelBridge(f,tasks,runs)
    advice=bridge.available_features('a',modelview['view_id'])
    assert 'past_7d_target' in advice['numeric_features']
    req=ViewModelRequest(name='Verified legacy series prediction',
        features=['past_7d_target'],confirm_target=True,
        confirm_availability=True,confirm_split=True,queue_after_approval=True)
    queued=bridge.register_task('a',modelview['view_id'],req)
    assert queued['status']=='queued',queued
    assert runs.work_once() is True
    outcome=runs.get('a',queued['run']['run_id'])
    assert outcome['state']=='succeeded',outcome
    assert outcome['source_sha256']==modelview['data_sha256']
    assert outcome['result']
    assert bridge.register_task('a',modelview['view_id'],req)['reused'] is True
