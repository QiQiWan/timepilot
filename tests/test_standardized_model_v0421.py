"""Real model worker on a standard asset, with explicit disk-native test double.

The labels, measurements and approvals are synthetic and not business evidence.
CSV/SQLite, asset publication, standardization, feature compilation and fitting are real.
"""
import csv
import io
import json
from datetime import datetime, timedelta, timezone
from uuid import NAMESPACE_URL, uuid5
import pytest
from timepilot.enterprise_contract.catalog import get_template
from timepilot.data_foundation.standardization import StandardizationPlan
from timepilot.data_foundation.standardization_jobs import StandardizationJobs,ConfirmPreview
from timepilot.data_foundation.service import DataFoundationService
from timepilot.data_foundation.contracts import AssetBinding,DatasetBundleInput,TaskViewInput,FeatureRule,ViewModelRequest,FoundationError
from timepilot.worker_runtime import build_worker_runtime
from timepilot.generic_assets import PublishGeneral
from timepilot.projects import ProjectCreate
from test_v0384_publication_identity import DiskNative


class TypedNative(DiskNative):
    def import_from_path(self,path,name,lineage):
        record=super().import_from_path(path,name,lineage)
        with path.open(newline='') as stream:columns=next(csv.reader(stream))
        record['columns']=[{'name':n,'physical_type':lineage.get('standard_schema',{}).get(n,'VARCHAR')} for n in columns]
        docs=self._docs();docs[record['asset_id']]=record
        (self.home/'meta.json').write_text(json.dumps(docs))
        return record
    def _version(self,aid,vid):
        assert vid=='base';return self.asset(aid)


@pytest.mark.parametrize("mapped_dimension",[False,True],ids=["original","mapped_dimension"])
def test_approved_standard_data_to_real_classifier(tmp_path,mapped_dimension):
    contract=get_template('failure_label')
    contract['status']='active';contract['name']='Synthetic condition measurement and confirmed failure'
    contract['governance'].update(approval_status='approved',change_ticket='SYNTHETIC-ONLY',approvals=[dict(role=r,reviewer_id='test-'+r,approved_at='2026-01-01T00:00:00Z',evidence_ref='synthetic-test') for r in ('business_owner','technical_owner')])
    measurement=next(f for f in get_template('equipment_telemetry')['fields'] if f['name']=='temperature_c')
    contract['fields'].append(measurement)
    rows=[];start=datetime(2026,1,1,tzinfo=timezone.utc)
    for i in range(120):
        event=start+timedelta(hours=i*3);published=event+timedelta(minutes=10);received=event+timedelta(minutes=20)
        rows.append(dict(source_record_id=f'{i:05}',source_system='MES',equipment_id=f'E{i%3}',event_at=event.isoformat(),quality_label=str(int(i%7>=4)),label_mature_at=(event+timedelta(hours=2)).isoformat(),published_at=published.isoformat(),ingested_at=received.isoformat(),temperature_c=f'{20+i%7:.4f}'))
    runtime=build_worker_runtime('publication',home=tmp_path)
    try:
        catalog=runtime.services['projects'];pid=catalog.create(ProjectCreate(name='Synthetic predictive maintenance'))['id']
        pub=runtime.services['publication_jobs'].service;fake=TypedNative(tmp_path);pub.native=fake;pub.platform.native=fake
        stream=io.StringIO(newline='');writer=csv.DictWriter(stream,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
        imp=catalog.imports.ingest(io.BytesIO(stream.getvalue().encode()),'equipment.csv');iid=imp['import_id'];cid=imp['candidates'][0]['candidate_id'];catalog.attach_import(pid,iid)
        raw=pub.publish(pid,iid,cid,PublishGeneral(name='Raw equipment',confirm=True));aid=str(uuid5(NAMESPACE_URL,'timepilot-asset:'+pid+':'+iid+':'+cid))
        foundation=DataFoundationService(catalog,pub.platform);jobs=StandardizationJobs(foundation)
        spec=StandardizationPlan(asset_id=aid,version_id=raw['meta']['version_id'],contract=contract,column_map={f['name']:f['name'] for f in contract['fields']},source_units={'temperature_c':'Cel'},entity_key_hint='equipment_id',review_note='Synthetic test approval only')
        p=jobs.submit_preview(pid,spec);assert jobs.work_once();p=jobs.get(pid,p['job_id']);assert p['status']=='succeeded',p
        assert p['result']['status']=='passed',p
        q=jobs.submit_publish(pid,ConfirmPreview(preview_job_id=p['job_id'],confirm=True));assert jobs.work_once();q=jobs.get(pid,q['job_id']);assert q['status']=='succeeded',q
        receipt=q['result'];sem,_,_=foundation.semantic(pid,receipt['asset_id'],receipt['version_id'],receipt['semantic_sha256'])
        label=next(f for f in sem.fields if f.source_column=='quality_label');assert label.availability_role=='postfact'
        from timepilot.data_foundation.distributions import DistributionRequest,asset_distribution
        profile=asset_distribution(foundation,pid,receipt['asset_id'],receipt['version_id'],DistributionRequest(columns=['source_record_id','quality_label','temperature_c']))
        assert profile['semantic_sha256']==receipt['semantic_sha256'] and profile['rows_scanned']==120
        assert profile['fields'][0]['shape']=='identity_or_time'
        assert profile['fields'][1]['shape']=='binary_01' and profile['fields'][1]['tukey']['status']=='not_applicable'
        assert profile['fields'][2]['unit']=='Cel' and profile['fields'][2]['semantic_reviewed']
        bindings=[AssetBinding(alias='equipment',asset_id=receipt['asset_id'],version_id=receipt['version_id'],semantic_sha256=receipt['semantic_sha256'])];relations=[];extra_features=[];mapping_id=None
        if mapped_dimension:
            from timepilot.data_foundation.contracts import AssetSemantic,FieldRule,RelationRule
            from timepilot.data_foundation.entity_mappings import EntityMappingInput,register
            dim_rows=[{'canonical_equipment_id':f'G{i}','capacity':str(100+i*20)} for i in range(3)]
            dim=io.StringIO(newline='');w=csv.DictWriter(dim,fieldnames=list(dim_rows[0]));w.writeheader();w.writerows(dim_rows)
            imp2=catalog.imports.ingest(io.BytesIO(dim.getvalue().encode()),'canonical_equipment.csv');iid2=imp2['import_id'];cid2=imp2['candidates'][0]['candidate_id'];catalog.attach_import(pid,iid2)
            raw2=pub.publish(pid,iid2,cid2,PublishGeneral(name='Canonical equipment dimension',confirm=True));aid2=str(uuid5(NAMESPACE_URL,'timepilot-asset:'+pid+':'+iid2+':'+cid2))
            sem2=AssetSemantic(asset_id=aid2,version_id=raw2['meta']['version_id'],shapes=['entity'],grain='one canonical equipment',fields=[FieldRule(source_column='canonical_equipment_id',semantic_type='identifier',physical_type='string',status='confirmed'),FieldRule(source_column='capacity',semantic_type='measurement',physical_type='number',status='confirmed')],primary_key=['canonical_equipment_id'],entity_key='canonical_equipment_id',entity_namespace='canonical.equipment',availability='reviewed_static',confirmed=True,review_note='Synthetic immutable dimension only')
            sig=foundation.register_semantic(pid,sem2);bindings.append(AssetBinding(alias='canonical',asset_id=aid2,version_id=sem2.version_id,semantic_sha256=sig['semantic_sha256']))
            mappings=[dict(schema_version='scmap-1.0',mapping_id=f'm{i}',source_system='MES',source_namespace=sem.entity_namespace,source_id=f'E{i}',canonical_namespace='canonical.equipment',canonical_id=f'G{i}',valid_from='2025-01-01T00:00:00Z',valid_to='2027-01-01T00:00:00Z',known_at='2025-12-31T00:00:00Z',evidence_ref='synthetic-only',reviewer='synthetic-only',status='approved') for i in range(3)]
            mapping_id=register(foundation,pid,EntityMappingInput(name='MES to canonical equipment',source_system='MES',source_namespace=sem.entity_namespace,canonical_namespace='canonical.equipment',mappings=mappings,approval_ref='SYNTHETIC-ONLY',review_note='Synthetic reviewed identity',confirm=True))['mapping_set_id']
            relations=[RelationRule(name='canonical_dim',left_alias='equipment',right_alias='canonical',left_key='equipment_id',right_key='canonical_equipment_id',cardinality='many_to_one',temporal_join='current',crosswalk_id=mapping_id)]
            extra_features=[FeatureRule(name='rated_capacity',source_alias='canonical',operation='dimension_lookup',column='capacity',relation='canonical_dim')]
        b=foundation.create_bundle(pid,DatasetBundleInput(name='Equipment',confirm=True,assets=bindings,relations=relations))
        view_spec=TaskViewInput(bundle_id=b['bundle_id'],anchor_alias='equipment',anchor_id='source_record_id',decision_at='ingested_at',target_column='quality_label',training_cutoff='2026-03-01T00:00:00Z',confirm=True,features=[FeatureRule(name='temperature',source_alias='equipment',operation='direct',column='temperature_c'),FeatureRule(name='historical_mean',source_alias='equipment',operation='history_mean',column='temperature_c',lookback_seconds=86400*3)]+extra_features)
        training_names=['temperature','historical_mean']+(['rated_capacity'] if mapped_dimension else [])
        if mapped_dimension:
            from timepilot.data_foundation.feature_proposals import FeatureProposalInput,proposals
            recommended=proposals(foundation,pid,FeatureProposalInput(bundle_id=b['bundle_id'],anchor_alias='equipment',anchor_id='source_record_id',decision_at='ingested_at',target_column='quality_label',lookback_seconds=86400*3))['candidates']
            chosen=[next(FeatureRule.model_validate(r['rule']) for r in recommended if r['rule']['operation']==op and r['rule'].get('column')==column) for op,column in [('direct','temperature_c'),('history_mean','temperature_c'),('dimension_lookup','capacity')]]
            view_spec=TaskViewInput.model_validate({**view_spec.model_dump(),'features':chosen})
            training_names=[r.name for r in chosen]
        view=foundation.publish_view(pid,view_spec);assert view['row_count']==120
        assert foundation.view(pid,view['view_id'])['standardization_sources']['equipment']['run_id']==receipt['run_id']
        from timepilot.modeling_workflow import ModelingWorkbench
        from timepilot.model_task_store import ModelTaskStore
        from timepilot.model_task_execution import ModelTaskRunService
        from timepilot.data_foundation.model_bridge import TaskViewModelBridge
        modeling=ModelingWorkbench(catalog,fake);modeling.data_foundation=foundation;tasks=ModelTaskStore(catalog,modeling);runs=ModelTaskRunService(tasks,modeling);bridge=TaskViewModelBridge(foundation,tasks,runs)
        with (foundation.view_path(pid,view['view_id'])/'data.csv').open(newline='') as data:
            actual=list(csv.DictReader(data))
        assert {row['entity_id'] for row in actual}=={'E0','E1','E2'}
        assert len({row['sample_id'] for row in actual})==120
        if mapped_dimension:
            assert [row[training_names[-1]] for row in actual]==[str(100+i%3*20) for i in range(120)]
            assert foundation.view(pid,view['view_id'])['mapping_sets']=={'canonical_dim':mapping_id}
        assert bridge.available_features(pid,view['view_id'])['distinct_entity_groups']==3
        q=bridge.register_task(pid,view['view_id'],ViewModelRequest(name='Synthetic equipment classification',task_kind='tabular_classification',features=training_names,positive_values=['1'],negative_values=['0'],confirm_target=True,confirm_availability=True,confirm_split=True,queue_after_approval=True));assert q['status']=='queued',q
        assert runs.work_once();done=runs.get(pid,q['run']['run_id']);assert done['state']=='succeeded',done
        assert done['source_sha256']==view['data_sha256']
        assert done['result'] is not None
    finally:runtime.close()
