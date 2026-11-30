"""Partition boundaries, lifecycle, and automatic-study replay acceptance."""
import csv
import io
import json
import hashlib
import random
from pathlib import Path
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.data_foundation import partitioned_views as pv, auto_study as auto
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.contracts import FeatureRule, FoundationError
from timepilot.data_foundation.feature_studies import FeatureStudies, StudyRequest, FinalConfirmation
from test_release_v04220 import build_scale
from test_forecast_calendar_and_feature_reliability import monthly
from test_feature_studies import build as build_study, request as study_request


def read_parts(f,pid,d):
    root=pv._root(f,pid)/d['partitioned_view_id'];rows=[];links=[]
    for p in d['partitions']:
        i=p['partition'];rows.extend(csv.DictReader(io.StringIO((root/f'{i:05}.csv').read_text())))
        links.extend(json.loads((root/f'{i:05}.json').read_text()))
    return rows,links


def csv_rows(rows):
    return [{k:str(v) if v is not None else '' for k,v in row.items()} for row in rows]


def test_cross_partition_pit_unsorted(tmp_path,monkeypatch):
    import test_release_v04220 as old
    generate=old.generate
    def shuffled(path,n):
        d=generate(path,n);file=path/d['dataset']
        with file.open(newline='') as stream:r=csv.DictReader(stream);cols=r.fieldnames;rows=list(r)
        random.Random(17).shuffle(rows)
        with file.open('w',newline='') as stream:w=csv.DictWriter(stream,fieldnames=cols);w.writeheader();w.writerows(rows)
        d['sha256']=hashlib.sha256(file.read_bytes()).hexdigest();return d
    monkeypatch.setattr(old,'generate',shuffled)
    f,spec=build_scale(tmp_path,650)
    spec=spec.model_copy(update={'features':spec.features+[
        FeatureRule(name='past_x',source_alias='source',operation='history_mean',column='temperature_c',lookback_seconds=128*60),
        FeatureRule(name='past_y',source_alias='source',operation='history_last',column='produced_units',lookback_seconds=192*60),
        FeatureRule(name='past_p90',source_alias='source',operation='history_p90',column='temperature_c',lookback_seconds=256*60,min_history_points=2)]})
    _,oracle=f._prepare('factory',spec)
    for size in (100,257):
        d=pv.create(f,'factory',pv.PartitionedViewInput(specification=spec,partition_rows=size))
        rows,links=read_parts(f,'factory',d)
        assert rows==csv_rows(oracle['rows']) and links==oracle['lineage']
        assert d['issues']==oracle['issues'] and d['rows']==650
        assert any(x['source_row']>row['source_row'] for row,link in zip(oracle['rows'],links) for x in link['source_rows'] if x.get('relation')=='past_y')
        # Independent numeric/maturity oracle: last mature observation is 128 minutes prior.
        from generate_scale_data import stable_row, START
        from datetime import datetime
        for row in oracle['rows']:
            idx=int((datetime.fromisoformat(row['decision_at'])-START).total_seconds()/60)
            assert row['past_y']==(float(stable_row(idx-128)['produced_units']) if idx>=128 else None)


def test_fixed_and_calendar_horizon_across_empty_chunks(tmp_path):
    f,_,_,spec=monthly(tmp_path)
    from timepilot.data_foundation.contracts import CalendarHorizon
    for spec in (spec.model_copy(update={'calendar_horizon':CalendarHorizon(months=12,alignment='month_end'),'training_cutoff':'2023-10-31T23:00:00Z'}),spec.model_copy(update={'calendar_horizon':None,'forecast_horizon_seconds':31*86400})):
        _,oracle=f._prepare('a',spec)
        d=pv.create(f,'a',pv.PartitionedViewInput(specification=spec,partition_rows=100))
        rows,links=read_parts(f,'a',d)
        assert rows==csv_rows(oracle['rows']) and links==oracle['lineage'] and d['issues']==oracle['issues']
        assert d['rows']+d['excluded_source_rows']==180 and d['excluded_source_rows']>0
        assert any(x['source_row']>100 for link in links for x in link['source_rows'] if x.get('relation')=='forecast_target')


def test_lifecycle_http_integrity_and_old_manifest(tmp_path):
    f,spec=build_scale(tmp_path,310);app=FastAPI();app.include_router(create_data_foundation_router(f));c=TestClient(app)
    url='/api/v1/projects/factory/data-foundation/partitioned-task-views';payload=pv.PartitionedViewInput(specification=spec,partition_rows=100).model_dump(mode='json')
    resp=c.post(url,json=payload);assert resp.status_code==201,resp.text;d=resp.json();aid=d['partitioned_view_id'];u=url+'/'+aid
    assert c.get(url).json()['items'][0]['verification']=='manifest_only'
    assert c.get(url.replace('/factory/','/other/')).json()['total']==0
    assert c.get(u.replace('/factory/','/other/')).status_code==404
    p=u+'/lifecycle';assert c.post(p,json={'action':'archive','expected_revision':0}).status_code==422
    assert c.post(p,json={'action':'archive','expected_revision':0,'confirm':True}).json()['status']=='archived'
    assert c.get(url+'?status=active').json()['total']==0
    assert c.post(url,json=payload).status_code==422
    assert c.post(p,json={'action':'restore','expected_revision':0,'confirm':True}).status_code==422
    assert c.post(p,json={'action':'restore','expected_revision':1,'confirm':True}).json()['revision']==2
    assert c.post(url,json=payload).json()==d
    assert 'attachment' in c.get(u+'/parts/1/data').headers['content-disposition']
    root=pv._root(f,'factory')/aid
    # Old v1 manifests (no source/exclusion counters) remain readable.
    from timepilot.data_foundation.contracts import content_sha
    legacy={k:v for k,v in d.items() if k not in ('manifest_sha256','source_rows','excluded_source_rows','issues')};legacy['manifest_sha256']=content_sha(legacy);(root/'manifest.json').write_text(json.dumps(legacy))
    assert c.get(u).status_code==200
    (root/'00002.csv').write_text('tampered')
    assert c.get(u+'/parts/1/data').status_code==200 and c.get(u+'/parts/2/data').status_code==422
    assert c.get(u).status_code==422
    assert c.get(url).json()['items'][0]['verification']=='manifest_only'
    (root/'manifest.json').write_text('invalid')
    assert c.get(url).json()['error_count']==1


def test_automatic_study_receipt_retry_and_final(tmp_path,monkeypatch):
    f,_,vid,q=build_study(tmp_path);r=auto.AutoStudyRequest(request=study_request(),max_development_fits=10)
    p=auto.preview(f,'a',vid,r);sub=auto.AutoStudySubmission(request=r,auto_plan_sha256=p['auto_plan_sha256'],confirm=True,confirm_test_not_used=True)
    d=auto.submit(f,'a',vid,sub);assert d['automatic_plan']['auto_plan_sha256']==p['auto_plan_sha256'];assert d['status']=='queued'
    def forbidden(*a,**k):raise AssertionError('must not regenerate advice on replay')
    monkeypatch.setattr(FeatureStudies,'recommend',forbidden)
    assert auto.submit(f,'a',vid,sub)['study_id']==d['study_id']
    with pytest.raises(FoundationError,match='different automatic plan'):auto.submit(f,'a',vid,sub.model_copy(update={'auto_plan_sha256':'0'*64}))
    with pytest.raises(FoundationError,match='different automatic plan'):auto.submit(f,'a',vid,sub.model_copy(update={'request':r.model_copy(update={'max_development_fits':12})}))
    assert q.work_once();d=q.get('a',vid);assert d['status']=='development_ready' and d['done']==p['plan']['development_fits']
    assert 'final' not in d
    q.confirm_final('a',vid,FinalConfirmation(development_sha256=d['development_sha256'],confirm=True));assert q.work_once()
    d=auto.submit(f,'a',vid,sub);assert d['status']=='completed' and d['done']==1 and d['automatic_plan']['max_development_fits']==10
    assert not q.work_once()


def test_partition_budget_and_atomic_failure(tmp_path,monkeypatch):
    from timepilot.data_foundation import task_views
    f,spec=build_scale(tmp_path,310)
    spec=spec.model_copy(update={'features':spec.features+[FeatureRule(name='hist',source_alias='source',operation='history_mean',column='temperature_c',lookback_seconds=10000)]})
    q=pv.PartitionedViewInput(specification=spec,partition_rows=100)
    monkeypatch.setattr(task_views,'MAX_INDEXED_HISTORY_LINKS',10)
    with pytest.raises(FoundationError,match='lineage budget'):pv.create(f,'factory',q)
    assert pv.list_assets(f,'factory')['total']==0
    assert not list(pv._root(f,'factory').glob('.staging-*'))
    monkeypatch.setattr(task_views,'MAX_INDEXED_HISTORY_LINKS',250000)
    d=pv.create(f,'factory',q);assert d['rows']==310
