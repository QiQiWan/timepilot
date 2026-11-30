"""Scale and frozen evaluation regression using synthetic signed source adapters."""
import csv
import io
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
import pytest
from pydantic import ValidationError
from timepilot.data_foundation.contracts import AssetSemantic, FieldRule, AssetBinding, DatasetBundleInput, TaskViewInput, FeatureRule, FoundationError
from timepilot.data_foundation.service import DataFoundationService
from timepilot.data_foundation.feature_studies import FeatureStudies, StudyRequest, StudySubmission, FinalConfirmation
from timepilot.data_foundation.partitioned_views import PartitionedViewInput, create, get, part
from timepilot.data_foundation.auto_study import AutoStudyRequest, preview
from timepilot.data_foundation.audit_index import audit_indices
from timepilot.data_foundation.model_assets import ModelAssets, FreezeRidge, PredictFrozen
from timepilot.data_foundation.external_evaluation import ExternalEvaluation, ExternalPlanInput, ExternalDeposit, ExternalOpen, ExternalApproval
from test_external_frozen_evaluation import attach_enterprise, as_user
from test_sequence_forecast import setup, t, y

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from generate_scale_data import FIELDS, generate, stable_row
from accept_industrial_scale import ScaleSource
from accept_industrial_workflow_v0419 import ScopedCatalog


def build_scale(tmp_path,n):
    oracle=generate(tmp_path,n)
    f=DataFoundationService(ScopedCatalog(tmp_path),ScaleSource(tmp_path/oracle['dataset'],'scale',list(FIELDS),n,oracle['sha256']))
    sem=AssetSemantic(asset_id='scale',version_id='v1',shapes=['panel'],grain='one minute decision row',fields=[FieldRule(source_column=k,status='confirmed',semantic_type='identifier' if k.endswith('_id') else 'time' if k.endswith('_at') else 'label' if k=='produced_units' else 'measurement',physical_type='float' if k in ('temperature_c','load_kw') else 'integer' if k=='produced_units' else 'string',nullable=False) for k in FIELDS],primary_key=['sample_id'],entity_key='device_id',entity_namespace='synthetic_device',event_time='decision_at',known_at='known_at',label_mature_at='label_mature_at',time_zone='UTC',availability='known_time',confirmed=True,review_note='Synthetic scale signed source')
    sig=f.register_semantic('factory',sem)['semantic_sha256']
    bid=f.create_bundle('factory',DatasetBundleInput(name='Scale',confirm=True,assets=[AssetBinding(alias='source',asset_id='scale',version_id='v1',semantic_sha256=sig)]))['bundle_id']
    spec=TaskViewInput(bundle_id=bid,anchor_alias='source',anchor_id='sample_id',decision_at='decision_at',target_column='produced_units',training_cutoff='2026-01-01T00:00:00Z',max_rows=20000,confirm=True,features=[FeatureRule(name='temperature_x',source_alias='source',operation='direct',column='temperature_c'),FeatureRule(name='load_x',source_alias='source',operation='direct',column='load_kw')])
    return f,spec


def test_partitioned_feature_export(tmp_path):
    f,spec=build_scale(tmp_path,15625)
    req=PartitionedViewInput(specification=spec,partition_rows=5000)
    d=create(f,'factory',req);aid=d['partitioned_view_id']
    assert d['rows']==15625 and len(d['partitions'])==4
    seen=set()
    for p in d['partitions']:
        n=p['partition'];rows=list(csv.DictReader(io.StringIO(part(f,'factory',aid,n,'data').decode())));lineage=json.loads(part(f,'factory',aid,n,'lineage'))
        assert len(rows)==len(lineage)==p['row_count']
        for row,link in zip(rows,lineage):
            source=int(row['source_row']);expected=stable_row(source-1)
            assert row['sample_id']==link['sample_id'] and source not in seen
            seen.add(source)
            assert float(row['temperature_x'])==float(expected['temperature_c']) and float(row['load_x'])==float(expected['load_kw']) and float(row['target'])==float(expected['produced_units'])
    assert seen==set(range(1,15626));assert get(f,'factory',aid)==d
    with pytest.raises(KeyError):get(f,'other',aid)
    from timepilot.data_foundation.partitioned_views import _root
    (_root(f,'factory')/aid/'00002.csv').write_text('changed')
    with pytest.raises(FoundationError,match='checksum'):get(f,'factory',aid)


def test_cross_family_study_20k(tmp_path):
    f,spec=build_scale(tmp_path,20000);pid='factory';vid=f.publish_view(pid,spec)['view_id'];q=FeatureStudies(f)
    r=StudyRequest(baseline=['temperature_x'],candidates=['load_x'],preprocessing_candidates=['robust','pca95'],compare_forest=True)
    with pytest.raises(ValidationError):AutoStudyRequest(request=r,tool_sequence=['run_shell','preview_feature_study'])
    with pytest.raises(ValidationError):AutoStudyRequest(request=r,tool_sequence=['preview_feature_study','recommend_preprocessing'])
    p=preview(f,pid,vid,AutoStudyRequest(request=r,max_development_fits=12))
    assert p['plan']['development_fits']<=12 and p['plan']['tool_sequence']==['recommend_preprocessing','preview_feature_study']
    p=q.preview(pid,vid,r)
    assert len(p['plan']['variants'])==6
    q.submit(pid,vid,StudySubmission(request=r,plan_sha256=p['plan_sha256'],confirm=True,confirm_test_not_used=True));assert q.work_once()
    d=q.get(pid,vid);assert d['status']=='development_ready',d.get('error');assert d['done']==12
    q.confirm_final(pid,vid,FinalConfirmation(development_sha256=d['development_sha256'],confirm=True));assert q.work_once()
    d=q.get(pid,vid);assert d['status']=='completed',d.get('error');assert d['done']==1 and d['plan']['membership']['final_test']['rows']==4000
    assert d['final']['model'] in ('linear','forest')


def test_sequence_external_custody(tmp_path):
    f,req,_=setup(tmp_path,inference=True)
    sem,_,_=f.semantic('a','actual','v1',req.semantic_sha256);ext,_,_=f.semantic('a','plan','v1',req.future.semantic_sha256)
    _,pid,owner,custodian,approver,_=attach_enterprise(f,tmp_path)
    physical=f.platform._physical;f.platform._physical=lambda p,*a:physical('a',*a)
    with as_user(owner):
        sig=f.register_semantic(pid,sem)['semantic_sha256'];esig=f.register_semantic(pid,ext)['semantic_sha256']
        req=req.model_copy(update={'semantic_sha256':sig,'future':req.future.model_copy(update={'semantic_sha256':esig}),'horizons':list(range(1,9))})
        a=ModelAssets(f);frozen=a.fit(pid,'actual','v1',FreezeRidge(request=req.model_copy(update={'origins':[t(55).isoformat()]}),confirm=True))
        pred=a.predict(pid,frozen['model_id'],PredictFrozen(asset_id='actual',version_id='v1',request=req))
        ev=ExternalEvaluation(f);case=ev.create(pid,ExternalPlanInput(result_id=pred['result_id'],result_kind='sequence',reference='Independent synthetic labels',evaluation_as_of=t(80).isoformat(),primary_metric='mae',threshold=1000,confirm=True))
        assert len(case['plan']['members'])==16;cid=case['case_id']
        labels=[];errors=[]
        for m,pr in zip(case['plan']['members'],pred['result']['forecasts']):
            target=datetime.fromisoformat(m['target_at']);actual=float(y((target-t(0)).days,int(m['entity'])))
            labels.append(dict(position_sha256=m['position_sha256'],actual=str(actual),available_at=(target+timedelta(hours=2)).isoformat()));errors.append(abs(actual-pr['prediction']))
    with as_user(custodian):
        ev.deposit(pid,cid,ExternalDeposit(plan_sha256=cid,source_reference='Independent oracle',labels=labels,attest_independent_source=True))
        d=ev.open_once(pid,cid,ExternalOpen(plan_sha256=cid,confirm_once=True));assert d['result']['primary_score']==pytest.approx(sum(errors)/16)
        with pytest.raises(FoundationError):ev.open_once(pid,cid,ExternalOpen(plan_sha256=cid,confirm_once=True))
    with as_user(approver):
        d=ev.approve(pid,cid,ExternalApproval(result_sha256=d['result']['result_sha256'],note='Independent review',confirm=True));assert d['production_eligible'] is False
