"""Synthetic approvals only. Real CSV/SQLite; native publication double is explicit."""
import csv
import io
import pytest
from timepilot.enterprise_contract.catalog import get_template
from timepilot.data_foundation.standardization import StandardizationPlan,StandardizationPublish,preview,publish,get_run
from timepilot.data_foundation.service import DataFoundationService
from timepilot.data_foundation.contracts import FoundationError
from test_data_foundation_v0410 import Project,Sources


def fixture():
    contract=get_template('material_price_observation')
    contract['status']='active'
    next(f for f in contract['fields'] if f['name']=='unit_price')['tax_basis']='tax_exclusive'
    contract['governance'].update(approval_status='approved',change_ticket='SYNTHETIC-TEST-ONLY',approvals=[
        dict(role=r,reviewer_id='synthetic-test-'+r,approved_at='2026-01-01T00:00:00Z',evidence_ref='synthetic-test')
        for r in ('business_owner','technical_owner')])
    rows=[dict(source_record_id='r'+str(i),source_system='SRM',material_id='0001',supplier_id='S01',unit_price='12.5000',
        event_at=f'2026-01-{i:02d}T08:00:00+08:00',price_basis='quote',original_currency='CNY',original_price_uom='pc',
        tax_basis='tax_exclusive',published_at=f'2026-01-{i:02d}T09:00:00+08:00',ingested_at=f'2026-01-{i:02d}T10:00:00+08:00') for i in range(1,7)]
    return contract,rows


def plan(contract,asset='source',version='v1'):
    return StandardizationPlan(asset_id=asset,version_id=version,contract=contract,
       column_map={f['name']:f['name'] for f in contract['fields']},source_units={'unit_price':'CNY/pc'},
       source_tax_basis={'unit_price':'tax_exclusive'},entity_key_hint='material_id',review_note='Synthetic reviewed test only')


def test_preview_replays_without_writing(tmp_path):
    contract,rows=fixture();catalog=Project(tmp_path);data=Sources(tmp_path);data.add('source',rows)
    service=DataFoundationService(catalog,data);spec=plan(contract)
    first=preview(service,'project-a',spec)
    assert first['status']=='passed',first
    assert first==preview(service,'project-a',spec)
    assert first['row_count']==6 and first['quality']['scope']=='all_rows'
    with catalog._db() as db:assert db.execute('SELECT COUNT(*) FROM df_standardization_runs').fetchone()[0]==0


@pytest.mark.parametrize('mutation,rule',[(lambda c,r:r[0].update(unit_price='12.50001'),'field:unit_price'),
    (lambda c,r:r[1].update(source_record_id=r[0]['source_record_id']),'primary_key'),
    (lambda c,r:r[0].update(ingested_at='2026-01-01T00:00:00Z'),'consumer_before_publication'),
    (lambda c,r:r[0].update(tax_basis='tax_inclusive'),'tax_basis_mismatch')])
def test_full_gate_blocks(tmp_path,mutation,rule):
    contract,rows=fixture();mutation(contract,rows);catalog=Project(tmp_path);data=Sources(tmp_path);data.add('source',rows)
    service=DataFoundationService(catalog,data);spec=plan(contract)
    result=preview(service,'project-a',spec)
    assert result['status']=='blocked' and result['output_sha256'] is None
    assert rule in [x['rule'] for x in result['quality']['findings']]
    with pytest.raises(FoundationError,match='Quality gate blocked'):
        publish(service,'project-a',StandardizationPublish(plan=spec,preview_sha256=result['preview_sha256'],confirm=True))


def test_draft_and_forged_preview_rejected(tmp_path):
    contract,rows=fixture();catalog=Project(tmp_path);data=Sources(tmp_path);data.add('source',rows)
    service=DataFoundationService(catalog,data);spec=plan(contract)
    with pytest.raises(FoundationError,match='Preview changed'):
        publish(service,'project-a',StandardizationPublish(plan=spec,preview_sha256='0'*64,confirm=True))
    spec.contract=get_template('material_price_observation')
    with pytest.raises(FoundationError,match='externally approved'):
        preview(service,'project-a',spec)


def test_standardized_publish_real_catalog(tmp_path):
    from timepilot.projects import ProjectCreate
    from timepilot.worker_runtime import build_worker_runtime
    from timepilot.generic_assets import PublishGeneral
    from test_v0384_publication_identity import DiskNative
    contract,rows=fixture();runtime=build_worker_runtime('publication',home=tmp_path)
    try:
        catalog=runtime.services['projects'];pid=catalog.create(ProjectCreate(name='Standardization test'))['id']
        jobs=runtime.services['publication_jobs'];svc=jobs.service
        class TypedDiskNative(DiskNative):
            def import_from_path(self,path,name,lineage):
                super().import_from_path(path,name,lineage)
                docs=self._docs();aid=next(reversed(docs));record=docs[aid]
                with path.open(newline='') as stream:columns=next(csv.reader(stream))
                record['columns']=[{'name':n,'physical_type':lineage.get('standard_schema',{}).get(n,'VARCHAR')} for n in columns]
                import json
                (self.home/'meta.json').write_text(json.dumps(docs))
                return record
            def _version(self,aid,vid):
                assert vid=='base';return self.asset(aid)
        fake=TypedDiskNative(tmp_path);svc.native=fake;svc.platform.native=fake
        stream=io.StringIO(newline='');w=csv.DictWriter(stream,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
        manifest=catalog.imports.ingest(io.BytesIO(stream.getvalue().encode()),'source.csv');iid=manifest['import_id'];cid=manifest['candidates'][0]['candidate_id']
        catalog.attach_import(pid,iid)
        raw=svc.publish(pid,iid,cid,PublishGeneral(name='Original',confirm=True))
        from uuid import uuid5,NAMESPACE_URL
        aid=str(uuid5(NAMESPACE_URL,'timepilot-asset:'+pid+':'+iid+':'+cid));vid=raw['meta']['version_id']
        service=DataFoundationService(catalog,svc.platform);spec=plan(contract,aid,vid)
        pre=preview(service,pid,spec);assert pre['status']=='passed',pre
        req=StandardizationPublish(plan=spec,preview_sha256=pre['preview_sha256'],confirm=True)
        result=publish(service,pid,req)
        assert result['status']=='published' and result['asset_id']!=aid
        assert publish(service,pid,req)==result
        sem,source,_=service.semantic(pid,result['asset_id'],result['version_id'],result['semantic_sha256'])
        assert sem.enterprise_contract_sha256==pre['contract_sha256']
        assert sem.consumer_received_at=='ingested_at'
        with source['path'].open(newline='') as f:actual=list(csv.DictReader(f))
        assert actual[0]['material_id']=='0001' and actual[0]['unit_price']=='12.5000'
        assert actual[0]['event_at']=='2026-01-01T00:00:00+00:00'
        assert source['manifest']['data_sha256']==pre['output_sha256']
        # New exact preview + signed export are independent of native type inference.
        from timepilot.data_foundation.standardization import published_rows,export_archive
        import hashlib,json,zipfile
        page=published_rows(service,pid,result['run_id'],limit=2,offset=0)
        assert page['rows'][0]['material_id']=='0001' and page['rows'][0]['unit_price']=='12.5000'
        assert len(page['rows'])==2 and page['total']==6
        assert published_rows(service,pid,result['run_id'],limit=2,offset=6)['rows']==[]
        from timepilot.data_foundation.contracts import content_sha
        with zipfile.ZipFile(io.BytesIO(export_archive(service,pid,result['run_id']))) as archive:
            assert archive.testzip() is None
            data=archive.read('data.csv');rec=json.loads(archive.read('receipt.json'))
            assert hashlib.sha256(data).hexdigest()==pre['output_sha256']
            assert content_sha(rec['document'])==result['run_id'] and content_sha(rec['semantic_document'])==result['semantic_sha256']
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from timepilot.data_foundation.api import create_data_foundation_router
        app=FastAPI();app.include_router(create_data_foundation_router(service));client=TestClient(app)
        route=f'/api/v1/projects/{pid}/data-foundation/standardizations/{result["run_id"]}'
        response=client.get(route+'/download');assert response.status_code==200 and response.headers['content-type']=='application/zip'
        assert client.get(route+'/rows?limit=201').status_code==422
        assert client.get(route.replace(pid,catalog.create(ProjectCreate(name='Other project'))['id'])+'/download').status_code==404

        assert svc.platform.latest_quality(pid,result['asset_id'],result['version_id'])['standardization_quality']['checked_rows']==6
        assert len(catalog.generic_for(pid))==2
        assert len((fake.home/'writes.log').read_text().splitlines())==2
        from timepilot.data_foundation.contracts import AssetBinding,DatasetBundleInput
        bundle=service.create_bundle(pid,DatasetBundleInput(name='standardized bundle',confirm=True,assets=[AssetBinding(alias='prices',asset_id=result['asset_id'],version_id=result['version_id'],semantic_sha256=result['semantic_sha256'])]))
        assert service.bundle(pid,bundle['bundle_id'])['assets'][0]['semantic_sha256']==result['semantic_sha256']
        # v0.42.34: exact capture bytes bind the server-owned standardization receipt.
        from timepilot.data_foundation.source_capture import CaptureEvidence, bind_capture_evidence
        from timepilot.data_foundation.partition_forecasts import _sources
        raw_src=service._source(pid,aid,vid);raw_sha=raw_src['manifest']['data_sha256']
        capture={'format':'source-candidate-v1','configuration_sha256':'a'*64,'kind':'sqlite','state':{'cursor':6},'previous_receipt_sha256':None,'data_sha256':raw_sha,'merge_receipt_sha256':'b'*64,'rows_received':6,'output_rows':6,'inserted_rows':6,'identical_replays':0,'status':'awaiting_import_and_semantic_review'}
        def claim(capture):
            h=hashlib.sha256((json.dumps(capture,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)+'\n').encode()).hexdigest()
            return CaptureEvidence(receipt=capture,connector_receipt_sha256=h)
        _,_,refs=_sources(service,pid,service.bundle(pid,bundle['bundle_id']));assert raw_sha!=refs['prices']['source_sha256']
        evidence=bind_capture_evidence({'prices':claim(capture)},refs,service=service,pid=pid)
        assert evidence['prices']['standardization']['standardization_run_id']==result['run_id']
        assert evidence['prices']['standardization']['output_sha256']==pre['output_sha256']
        with pytest.raises(FoundationError,match='Capture receipt'):
            bind_capture_evidence({'prices':claim({**capture,'data_sha256':'0'*64})},refs,service=service,pid=pid)

        from timepilot.data_foundation.contracts import TaskViewInput,FeatureRule
        view=service.publish_view(pid,TaskViewInput(bundle_id=bundle['bundle_id'],anchor_alias='prices',anchor_id='source_record_id',decision_at='ingested_at',features=[FeatureRule(name='current_price',source_alias='prices',operation='direct',column='unit_price')],confirm=True))
        read=service.view(pid,view['view_id']);assert read['standardization_sources']['prices']['source_asset_id']==aid
        assert service.view_rows(pid,view['view_id'])['items'][0]['current_price']=='12.5000'
        native_id=source['version']['native_asset_id']
        from timepilot.feature_semantics import FeatureSemanticService
        from timepilot.feature_safety import ensure_supervised_contract
        from timepilot.feature_contracts import TaskSpecV2
        feature=FeatureSemanticService(catalog,fake)
        projected=feature.latest(pid,native_id)
        assert next(f for f in projected.fields if f.source_name=='unit_price').unit=='CNY/pc'
        assert feature.get_revision(pid,native_id,'base',1)==projected
        with pytest.raises(ValueError,match='标准资产字段'):
            feature.confirm(pid,native_id,'base',1)
        with pytest.raises(ValueError,match='TaskView'):
            ensure_supervised_contract(projected,TaskSpecV2.model_construct(mode='supervised'))
        from timepilot.modeling_workflow import ModelingWorkbench,ModelingError
        with pytest.raises(ModelingError,match='TaskView'):
            ModelingWorkbench(catalog,fake)._source(pid,native_id)
        with pytest.raises(FoundationError):service.register_semantic(pid,sem.model_copy(update={'review_note':'Modified without new audit'}))
    finally:runtime.close()
