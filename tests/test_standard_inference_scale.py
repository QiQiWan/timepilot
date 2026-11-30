"""Real SCDC conversion, publication receipts and frozen inference.

Native publication uses TypedNative explicitly; no physical BI claim.
"""
import csv
import io
import hashlib
from datetime import datetime,timedelta,timezone
from uuid import uuid5,NAMESPACE_URL
import pytest
from timepilot.enterprise_contract.catalog import get_template
from timepilot.data_foundation.standardization import StandardizationPlan,StandardizationPublish,preview,publish
from timepilot.data_foundation.service import DataFoundationService
from timepilot.data_foundation.contracts import AssetBinding,DatasetBundleInput,TaskViewInput,FeatureRule,FoundationError
from timepilot.data_foundation.feature_studies import StudyRequest
from timepilot.data_foundation.raw_frozen import RawPredictions,RawSourceReview,RawFrozenInput
from timepilot.data_foundation.frozen_study import infer,FrozenStudyInput
from timepilot.worker_runtime import build_worker_runtime
from timepilot.generic_assets import PublishGeneral
from timepilot.projects import ProjectCreate
from test_standardized_model_v0421 import TypedNative
from test_external_frozen_evaluation import complete
from scripts.accept_industrial_scale import scale_fixture,semantic_stage,taskview_stage,scdc_stage,prediction_stage,physical_stage


def fixture_contract():
    c=get_template('failure_label');c['status']='active';c['name']='Synthetic equipment failure classification'
    c['governance'].update(approval_status='approved',change_ticket='SYNTHETIC-ONLY',approvals=[dict(role=r,reviewer_id='test-'+r,approved_at='2026-01-01T00:00:00Z',evidence_ref='synthetic-test') for r in ('business_owner','technical_owner')])
    c['fields'].append(next(f for f in get_template('equipment_telemetry')['fields'] if f['name']=='temperature_c'))
    return c


def records(a,b,*,missing=False):
    start=datetime(2026,1,1,tzinfo=timezone.utc)
    for i in range(a,b):
        event=start+timedelta(hours=3*i);published=event+timedelta(minutes=10);received=event+timedelta(minutes=20)
        yield dict(source_record_id=f'{i:05}',source_system='MES',equipment_id=f'E{i%3}',event_at=event.isoformat(),quality_label='' if missing else str(int(i%7>=4)),label_mature_at='' if missing else (event+timedelta(hours=2)).isoformat(),published_at=published.isoformat(),ingested_at=received.isoformat(),temperature_c=f'{20+i%7:.4f}')


def test_standard_inference_publication_and_real_frozen_model(tmp_path,monkeypatch):
    contract=fixture_contract();runtime=build_worker_runtime('publication',home=tmp_path)
    try:
        catalog=runtime.services['projects'];pid=catalog.create(ProjectCreate(name='Synthetic standardized inference'))['id']
        pub=runtime.services['publication_jobs'].service;fake=TypedNative(tmp_path);pub.native=fake;pub.platform.native=fake
        f=DataFoundationService(catalog,pub.platform)
        def raw_plan(rows,target=None):
            stream=io.StringIO(newline='');writer=csv.DictWriter(stream,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
            imp=catalog.imports.ingest(io.BytesIO(stream.getvalue().encode()),'equipment.csv');iid=imp['import_id'];cid=imp['candidates'][0]['candidate_id'];catalog.attach_import(pid,iid)
            raw=pub.publish(pid,iid,cid,PublishGeneral(name='Raw equipment',confirm=True));aid=str(uuid5(NAMESPACE_URL,'timepilot-asset:'+pid+':'+iid+':'+cid))
            return StandardizationPlan(asset_id=aid,version_id=raw['meta']['version_id'],contract=contract,column_map={x['name']:x['name'] for x in contract['fields']},source_units={'temperature_c':'Cel'},entity_key_hint='equipment_id',review_note='Synthetic reviewed data; test only',inference_target=target)
        def standard(plan):
            pre=preview(f,pid,plan);assert pre['status']=='passed',pre
            return publish(f,pid,StandardizationPublish(plan=plan,preview_sha256=pre['preview_sha256'],confirm=True))
        old=list(records(0,144));train=standard(raw_plan(old));assert train['scope']=='standard'
        b=f.create_bundle(pid,DatasetBundleInput(name='Training',confirm=True,assets=[AssetBinding(alias='equipment',asset_id=train['asset_id'],version_id=train['version_id'],semantic_sha256=train['semantic_sha256'])]))
        spec=TaskViewInput(bundle_id=b['bundle_id'],anchor_alias='equipment',anchor_id='source_record_id',decision_at='ingested_at',target_column='quality_label',training_cutoff='2026-02-01T00:00:00Z',confirm=True,features=[FeatureRule(name='temperature',source_alias='equipment',operation='direct',column='temperature_c'),FeatureRule(name='mean_temperature',source_alias='equipment',operation='history_mean',column='temperature_c',lookback_seconds=3*86400)])
        vid,meta=complete(f,pid,spec,StudyRequest(baseline=['temperature'],candidates=['mean_temperature'],model='forest',task_kind='tabular_classification',positive_label='1',negative_label='0'))
        future=list(records(144,160,missing=True));q=raw_plan(old+future,'quality_label')
        ordinary=preview(f,pid,q.model_copy(update={'inference_target':None}));assert ordinary['status']=='blocked'
        p=preview(f,pid,q);assert p['status']=='passed',p
        assert p['no_label_rows']==16 and p['optional_outcome_clocks']==['label_mature_at']
        # Do not waive contractual quality clauses or invent a shared timestamp.
        c=q.contract.copy();c['quality_rules']=[*c['quality_rules'],dict(rule_id='explicit_label_required',type='not_null',fields=['quality_label'],severity='block')]
        assert preview(f,pid,q.model_copy(update={'contract':c}))['status']=='blocked'
        r=standard(q);assert r['scope']=='inference_only' and r['contract_sha256']==train['contract_sha256']
        sem,_,audit=f.semantic(pid,r['asset_id'],r['version_id'],r['semantic_sha256']);assert audit['audit']['inference_target']=='quality_label'
        with pytest.raises(FoundationError,match='Inference-only target differs'):
            f.register_semantic(pid,sem,standardization_run_id=r['run_id'])
        review=RawPredictions(f).review_source(pid,vid,RawSourceReview(asset_id=r['asset_id'],version_id=r['version_id'],review_note='Synthetic compatible reviewed standard inference asset',confirm=True))
        assert review['standardization_run_id']==r['run_id']
        with pytest.raises(FoundationError,match='Inference-only'):
            f.preview_view(pid,spec.model_copy(update={'bundle_id':review['bundle_id']}))
        from sklearn.ensemble import RandomForestClassifier
        monkeypatch.setattr(RandomForestClassifier,'fit',lambda *a,**k:pytest.fail('frozen inference fitted'))
        res=RawPredictions(f).create(pid,vid,RawFrozenInput(bundle_id=review['bundle_id'],expected_state_sha256=meta['state_sha256'],source_rows=list(range(145,161)),as_of='2026-02-01T00:00:00Z',replacement_reviews=review['replacement_reviews'],confirm=True))
        assert len(res['items'])==16 and all(x.get('actual') is None for x in res['items'])
        recomputed=infer(f,pid,vid,FrozenStudyInput(expected_state_sha256=meta['state_sha256'],features=meta['features'],rows=[[x['features'][n] for n in meta['features']] for x in res['items']],confirm_precomputed_features=True))
        assert recomputed['predictions']==pytest.approx([x['prediction'] for x in res['items']],abs=1e-9)
        from timepilot.data_foundation.model_assets import ModelAssets
        from timepilot.data_foundation.result_workbench import page,ResultSelection,lineage
        sel=ResultSelection(kind='tabular_frozen',reference=res['result_sha256']);p=page(ModelAssets(f),pid,sel);assert len(p['items'])==16
        assert lineage(ModelAssets(f),pid,sel,p['items'][0]['prediction_id'])['lineage']['prediction']['sample_id']==p['items'][0]['sample_id']
    finally:runtime.close()


def test_scale_smoke_and_oracles(tmp_path):
    assert scale_fixture(tmp_path,240)['status']=='passed'
    assert semantic_stage(tmp_path,240)['checked_rows']==240
    assert taskview_stage(tmp_path,240)['rows']==240
    assert scdc_stage(tmp_path,240)['rows']==240
    assert prediction_stage(tmp_path,240)['status']=='passed'
    assert physical_stage(tmp_path,240)['status'] in ('passed','blocked')


def test_scale_rejects_forged_oracle_and_ragged_nullable(tmp_path):
    import json
    from scripts.generate_scale_data import generate,verify
    generate(tmp_path,100);p=tmp_path/'ORACLE_100.json';doc=json.loads(p.read_text());doc['dataset']='../another.csv';p.write_text(json.dumps(doc))
    with pytest.raises(ValueError,match='oracle'):verify(tmp_path,100)
    from scripts.accept_industrial_scale import ScaleSource
    from scripts.accept_industrial_workflow_v0419 import ScopedCatalog
    from timepilot.data_foundation.contracts import AssetSemantic,FieldRule
    source=tmp_path/'ragged.csv';source.write_text('id,value\nA\n');digest=hashlib.sha256(source.read_bytes()).hexdigest();home=tmp_path/'home';home.mkdir()
    f=DataFoundationService(ScopedCatalog(home),ScaleSource(source,'ragged',['id','value'],1,digest))
    sem=AssetSemantic(asset_id='ragged',version_id='v1',shapes=['table'],grain='synthetic static record',fields=[FieldRule(source_column='id',semantic_type='identifier',status='confirmed',physical_type='string'),FieldRule(source_column='value',semantic_type='measurement',status='confirmed',physical_type='float',nullable=True)],primary_key=['id'],availability='reviewed_static',confirmed=True,review_note='Ragged source negative example')
    with pytest.raises(FoundationError,match='CSV column count'):f.register_semantic('factory',sem)
