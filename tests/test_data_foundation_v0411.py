"""v0.41.1 integration: immutable multi-source views -> real ModelTask preflight.

No simulated preflight/approval metrics. The optional training test exercises the
existing worker with the same frozen source (not fabricated model predictions).
"""
from __future__ import annotations

import csv
import hashlib
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import (
    AssetSemantic, FieldRule, AssetBinding, DatasetBundleInput, TaskViewInput,
    FeatureRule, ViewModelRequest, FoundationError, RelationProposalInput)
from timepilot.data_foundation.service import DataFoundationService
from timepilot.data_foundation.model_bridge import TaskViewModelBridge
from timepilot.modeling_workflow import ModelingWorkbench
from timepilot.model_task_store import ModelTaskStore


class Project:
    def __init__(self, home):
        self.home=self.root=home
        self._lock=threading.RLock()
        self.dbfile=home/'catalog.sqlite3'
        self.db_file=self.dbfile
        with self._db() as db:
            db.execute('CREATE TABLE projects(id TEXT PRIMARY KEY)')
            db.executemany('INSERT INTO projects VALUES (?)',[('a',),('b',)])

    def _db(self):
        db=sqlite3.connect(self.dbfile,timeout=10)
        db.row_factory=sqlite3.Row
        return db

    def _id(self,pid):return pid
    def get(self,pid):
        if pid not in ('a','b'):raise KeyError('No project')
        return {'id':pid}
    writable=get


class Sources:
    def __init__(self,home):self.home=home;self.files={}
    def add(self,name,records):
        filename=self.home/(name+'.csv')
        with filename.open('w',newline='',encoding='utf-8') as dest:
            w=csv.DictWriter(dest,fieldnames=list(records[0]));w.writeheader();w.writerows(records)
        self.files[name]=(filename,hashlib.sha256(filename.read_bytes()).hexdigest(),list(records[0]),len(records))
    def _physical(self,pid,aid,version):
        if pid!='a' or version!='v1':raise KeyError('Unknown project/source')
        path,digest,cols,n=self.files[aid]
        if hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
            raise FoundationError('Source was modified')
        return {},{'version_id':'v1','data_sha256':digest},\
            {'data_sha256':digest,'columns':[{'name':x} for x in cols], 'row_count':n},path


def clock(hours):
    return (datetime(2026,1,1,tzinfo=timezone.utc)+timedelta(hours=hours)).isoformat()


@pytest.fixture
def linked(tmp_path):
    catalog=Project(tmp_path)
    source=Sources(tmp_path)
    n=96
    source.add('orders',[{'order_id':f'o{i:04d}','device_id':'d1' if i%2 else 'd2',
        'decision_at':clock(48+i*3),'known_at':clock(48+i*3-2),
        'load':str((i%9)*2.3+2),'outcome':str(round(20+(i%9)*0.75,4)),
        'defect_flag':str(int(i%6==0)),'maybe_numeric':str(i) if i<95 else 'not-a-number',
        'label_ready':clock(48+i*3+1)} for i in range(n)])
    source.add('devices',[{'row_id':f'd{i}', 'device_id':f'd{i}',
        'known_at':clock(0),'valid_from':clock(0),'valid_to':clock(500),
        'rated_capacity':str(130*i)} for i in (1,2)])
    foundation=DataFoundationService(catalog,source)
    def reviewed(name,shape,*,entity='device_id',primary=None,valid=None):
        f=source.files[name][2]
        sem=AssetSemantic(asset_id=name,version_id='v1',shapes=[shape],grain='one row',
            fields=[FieldRule(source_column=c,physical_type='float' if c in
                    ('outcome','load','rated_capacity') else 'text',status='confirmed') for c in f],
            primary_key=primary or [],entity_key=entity,entity_namespace='device',
            event_time='decision_at' if name=='orders' else None,
            known_at='known_at',label_mature_at='label_ready' if name=='orders' else None,
            valid_from=valid[0] if valid else None,valid_to=valid[1] if valid else None,
            time_zone='UTC',availability='known_time',review_note='Reviewed source contract',confirmed=True)
        result=foundation.register_semantic('a',sem)
        return AssetBinding(alias=name,asset_id=name,version_id='v1',semantic_sha256=result['semantic_sha256'])
    orders=reviewed('orders','label',primary=['order_id'])
    devices=reviewed('devices','entity',primary=['row_id'],valid=('valid_from','valid_to'))
    suggested=foundation.suggest_relations('a',RelationProposalInput(
        assets=[orders,devices],anchor_alias='orders'))
    bundle=foundation.create_bundle('a',DatasetBundleInput(name='Shopfloor',assets=[orders,devices],confirm=True,
        relations=[{k:p[k] for k in ('name','left_alias','right_alias','left_key','right_key',
                   'cardinality','temporal_join')} for p in suggested['candidates']]))
    spec=TaskViewInput(bundle_id=bundle['bundle_id'],anchor_alias='orders',anchor_id='order_id',
        decision_at='decision_at',target_column='outcome',training_cutoff=clock(500),confirm=True,
        features=[FeatureRule(name='load_x',source_alias='orders',operation='direct',column='load'),
          FeatureRule(name='rated',source_alias='devices',operation='dimension_lookup',
                      relation='rel_devices',column='rated_capacity')])
    modeling=ModelingWorkbench.__new__(ModelingWorkbench)
    modeling.catalog=catalog
    modeling.home=tmp_path/'modeling';modeling.home.mkdir()
    modeling._lock=threading.RLock()
    modeling.data_foundation=foundation
    tasks=ModelTaskStore(catalog,modeling)
    bridge=TaskViewModelBridge(foundation,tasks,None)
    return foundation,source,modeling,tasks,bridge,spec,suggested


def test_relation_recommendation_is_review_only(linked):
    _,_,_,_,_,_,suggestions=linked
    assert len(suggestions['candidates'])==1
    rule=suggestions['candidates'][0]
    assert rule['temporal_join']=='asof_valid'
    assert rule['requires_confirmation'] is True


def test_new_contract_snapshots_publish_real_clocks_and_are_signed(linked):
    foundation,_,_,_,_,spec,_=linked
    candidate=foundation.preview_view('a',spec)
    assert candidate['row_count']==96
    assert 'label_mature_at' in candidate['columns']
    assert 'feature_available_at' in candidate['columns']
    assert candidate['sample_rows'][0]['feature_available_at']<=candidate['sample_rows'][0]['decision_at']
    item=foundation.publish_view('a',spec)
    assert foundation.view_model_source('a','dfv_'+item['view_id'])['row_count']==96
    assert foundation.publish_view('a',spec)==item
    with pytest.raises(KeyError):foundation.view('b',item['view_id'])
    with pytest.raises(KeyError):foundation.view_model_source('b','dfv_'+item['view_id'])
    bad=spec.model_copy(update={'features':[
        FeatureRule(name='target',source_alias='orders',operation='direct',column='load')]})
    with pytest.raises(FoundationError,match='reserved'):
        foundation.preview_view('a',bad)


def test_real_model_task_from_view_without_reimport(linked):
    foundation,_,modeling,tasks,bridge,spec,_=linked
    record=foundation.publish_view('a',spec)
    advice=bridge.available_features('a',record['view_id'])
    assert advice['numeric_features']==['load_x','rated']
    payload=ViewModelRequest(name='Line loading regression',features=['load_x','rated'])
    response=bridge.register_task('a',record['view_id'],payload)
    assert response['task']['spec']['asset_id']=='dfv_'+record['view_id']
    assert response['task']['source_state']=='current'
    assert response['preflight']['ready'] is True,response['preflight']
    assert bridge.register_task('a',record['view_id'],payload)['reused'] is True
    path=foundation.view_path('a',record['view_id'])/'data.csv'
    path.write_text(path.read_text(encoding='utf-8')+'tamper',encoding='utf-8')
    assert tasks.get('a',response['model_task_id'])['source_state']=='stale_source'
    with pytest.raises(FoundationError,match='signature mismatch'):
        bridge.available_features('a',record['view_id'])


def test_explicit_approval_guards_before_submit(linked):
    f,_,_,_,bridge,spec,_=linked
    item=f.publish_view('a',spec)
    with pytest.raises(ValueError,match='three independent'):
        ViewModelRequest(name='Blocked',features=['load_x'],queue_after_approval=True)
    with pytest.raises(FoundationError,match='X'):
        bridge.register_task('a',item['view_id'],ViewModelRequest(
            name='Unverified',features=['source_row']))
    with pytest.raises(ValueError,match='numeric Y'):
        bridge.register_task('a',item['view_id'],ViewModelRequest(
            name='Unverified',features=['load_x'],task_kind='tabular_regression',
            positive_values=['no'],negative_values=['yes']))


def test_model_preview_and_create_api_project_boundary(linked):
    f,_,_,_,bridge,spec,_=linked
    item=f.publish_view('a',spec)
    app=FastAPI()
    app.include_router(create_data_foundation_router(f,bridge))
    with TestClient(app) as client:
        root='/api/v1/projects/a/data-foundation/task-views/'+item['view_id']
        assert client.get(root+'/model-task/preview').status_code==200
        assert client.get(root.replace('/a/','/b/')+'/model-task/preview').status_code==404
        result=client.post(root+'/model-task',json={'name':'An approved draft','features':['load_x']})
        assert result.status_code==201,result.text
        assert result.json()['status'] in ('ready_for_review','review_required')
        assert client.post(root.replace('/a/','/b/')+'/model-task',json={
            'name':'No access','features':['load_x']}).status_code==404


def test_actual_approved_task_executes_models_without_reupload(linked):
    """Real sklearn model worker: frozen multi-table TaskView is the original input."""
    from timepilot.model_task_execution import ModelTaskRunService

    foundation,_,modeling,tasks,_,spec,_=linked
    record=foundation.publish_view('a',spec)
    runs=ModelTaskRunService(tasks,modeling)
    bridge=TaskViewModelBridge(foundation,tasks,runs)
    request=ViewModelRequest(name='Real fitted industrial regression',
        features=['load_x','rated'],confirm_target=True,
        confirm_availability=True,confirm_split=True,queue_after_approval=True)
    task=bridge.register_task('a',record['view_id'],request)
    assert task['status']=='queued',task
    assert task['run']['state']=='queued',task['run']
    assert runs.work_once() is True
    finished=runs.get('a',task['run']['run_id'])
    assert finished['state']=='succeeded',finished
    assert finished['source_sha256'] == record['data_sha256']
    result=finished['result']
    assert result is not None
    assert bridge.register_task('a',record['view_id'],request)['reused'] is True


def test_actual_binary_classifier_uses_frozen_view_and_explicit_label_mapping(linked):
    """Classification is fitted by the original worker on a genuine signed view."""
    from timepilot.model_task_execution import ModelTaskRunService
    foundation,_,modeling,tasks,_,spec,_=linked
    binary=spec.model_copy(update={'target_column':'defect_flag'})
    row=foundation.publish_view('a',binary)
    runs=ModelTaskRunService(tasks,modeling)
    bridge=TaskViewModelBridge(foundation,tasks,runs)
    payload=ViewModelRequest(name='Reviewed defect classification',
        task_kind='tabular_classification',features=['load_x','rated'],
        positive_values=['1'],negative_values=['0'],confirm_target=True,
        confirm_availability=True,confirm_split=True,queue_after_approval=True)
    queued=bridge.register_task('a',row['view_id'],payload)
    assert queued['status']=='queued',queued
    assert runs.work_once() is True
    finished=runs.get('a',queued['run']['run_id'])
    assert finished['state']=='succeeded',finished
    assert finished['source_sha256']==row['data_sha256']


def test_regression_y_audits_all_values_not_only_displayed_label_examples(linked):
    foundation,_,_,_,bridge,spec,_=linked
    non_numeric=spec.model_copy(update={'target_column':'maybe_numeric'})
    item=foundation.publish_view('a',non_numeric)
    profile=bridge.available_features('a',item['view_id'])
    assert profile['numeric_target'] is False
    assert 'not-a-number' not in profile['target_values']  # display only lists 16 values
    with pytest.raises(FoundationError,match='numeric Y'):
        bridge.register_task('a',item['view_id'],ViewModelRequest(
            name='Invalid regression Y',features=['load_x','rated']))
