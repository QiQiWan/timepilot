"""Business-specific numerical oracles, no production accuracy claims."""
import csv
import json
import math
import sqlite3
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from timepilot.model_adapters import predict_context
from timepilot.data_foundation import partitioned_views as pv
from timepilot.data_foundation.contracts import AssetSemantic, AssetBinding, DatasetBundleInput, FeatureRule, FieldRule, RelationRule, TaskViewInput, FoundationError
from timepilot.data_foundation.forecast_workbench import Metrics, _sum_guard, _check_aggregation
from timepilot.data_foundation.sequence_forecast import panel_totals
from timepilot.data_foundation.service import DataFoundationService
from test_data_foundation_v0410 import Project, Sources
from test_release_v04221 import read_parts

START=datetime(2024,1,1,tzinfo=timezone.utc)
def clock(day):return (START+timedelta(days=day)).isoformat()


def test_croston_sba():
    # Fixed alpha=.1: initial size 10, interval 2; second positive at
    # index 5 updates size to 11 and interval to 2.2; third at index 6
    # updates size to 10.7 and interval to 2.08. Later zeros don't change it.
    x=[0,10,0,0,0,20,8,0,0]
    assert predict_context('croston_sba',x,[1,3,7])==pytest.approx([.95*10.7/2.08]*3)
    from timepilot.data_foundation.sequence_execution import SequenceExecution
    checks=[]; runner=SequenceExecution(lambda:checks.append(True),seconds=10)
    assert runner.context('croston_sba',np.asarray(x),[1,3,7],None)==pytest.approx([.95*10.7/2.08]*3)
    assert checks and runner.costs==[]
    assert predict_context('croston_sba',[0]*12,[1,12]).tolist()==[0,0]
    assert predict_context('croston_sba',[0,0,9,0],[1])[0]==pytest.approx(.95*3)
    with pytest.raises(ValueError,match='nonnegative'):predict_context('croston_sba',[1,-1,0],[1])
    with pytest.raises(ValueError,match='Invalid numeric'):predict_context('croston_sba',[1,np.nan,0],[1])


def test_quantity_sum_and_panel_guards():
    m=Metrics();m.add(100,None);m.add(20,10);m.add(0,0)
    assert m.result()['mean_prediction']==40
    assert m.result('sum')['sum_prediction']==120
    assert m.result('sum')['sum_paired_prediction']==20
    assert m.result('sum')['sum_actual']==10
    assert m.result('sum')['mae']==5
    assert Metrics().result('sum')['sum_actual'] is None
    with sqlite3.connect(':memory:') as db:
        db.execute('CREATE TABLE predictions(entity_id,target_at,decision_at)')
        db.executemany('INSERT INTO predictions VALUES (?,?,?)',[('001',clock(1),clock(0)),('002',clock(1),clock(0)),('001',clock(2),clock(1))])
        _sum_guard(db,['target_at>=?'],[clock(1)],'')
        db.execute('INSERT INTO predictions VALUES (?,?,?)',('001',clock(1),clock(-1)))
        with pytest.raises(FoundationError,match='double count'):_sum_guard(db,['target_at>=?'],[clock(1)],'')
        _sum_guard(db,['target_at>=?'],[clock(2)],'')
        db.execute('INSERT INTO predictions VALUES (?,?,?)',('001',None,clock(1)))
        with pytest.raises(FoundationError,match='explicit entity'):_sum_guard(db,['1=1'],[],'')
    with pytest.raises(FoundationError,match='target time'):_check_aggregation('decision','sum')
    rows=[dict(entity=e,model='m',origin_at=clock(o),decision_at=clock(o),horizon=1,target_at=clock(o+1),prediction=3,actual=2) for o in [1,2] for e in ['001','002']]
    totals=panel_totals(rows,['001','002']);assert len(totals)==2
    assert all(r['prediction_sum']==6 and r['actual_sum']==4 and r['net_error']==2 for r in totals)
    with pytest.raises(FoundationError,match='membership'):panel_totals(rows[:-1],['001','002'])
    with pytest.raises(FoundationError,match='membership'):panel_totals(rows+[rows[0]],['001','002'])


def _semantic(f,name,rows,shape,pk,numeric,**extra):
    fields=[]
    for c in rows[0]:
        fields.append(FieldRule(source_column=c,status='confirmed',physical_type='float' if c in numeric else 'string',semantic_type='label' if c=='y' else 'measurement' if c in numeric else 'identifier' if c in ('material_id','equipment_id',pk) else 'unknown',availability_role='postfact' if c=='y' else 'unspecified',nullable=False))
    sem=AssetSemantic(asset_id=name,version_id='v1',shapes=[shape],grain='synthetic business record',fields=fields,primary_key=[pk],entity_namespace='material' if 'material_id' in rows[0] else 'equipment',known_at='known_at',availability='known_time',time_zone='UTC',confirmed=True,review_note='Synthetic independent business fixture; reviewed explicit clocks',**extra)
    sig=f.register_semantic('project-a',sem)['semantic_sha256']
    return AssetBinding(alias=name,asset_id=name,version_id='v1',semantic_sha256=sig)


def test_material_price_multisource(tmp_path):
    # Real compiler, real signed CSV and SQLite, real model training. Only
    # the physical catalog provider is a file-backed test adapter.
    f=DataFoundationService(Project(tmp_path),Sources(tmp_path));src=f.platform
    anchor=[];future=[];logistics=[];risks=[];oracle={};n=180
    for e in range(2):
        material=f'M{e:03}'
        for j in range(0,n,30):
            logistics.append(dict(id=f'L{e}-{j}',material_id=material,valid_from=clock(j),valid_to=clock(j+30),known_at=clock(j-1),freight=2+e+(j//30)*.3))
        for j in range(0,n,5):
            risks.append(dict(id=f'R{e}-{j}',material_id=material,event_at=clock(j),known_at=clock(j+2 if j%10==0 else j),kind='disruption'))
        for j in range(n):
            settlement=20+e*3+((j*7)%17)/3
            future.extend([dict(id=f'F{e}-{j}-old',material_id=material,target_at=clock(j+1),known_at=clock(j-1),index_price=settlement),dict(id=f'F{e}-{j}-late',material_id=material,target_at=clock(j+1),known_at=clock(j+1),index_price=99999)])
            price=12+e+((j*3)%11)/5
            freight=2+e+(j//30)*.3
            risk=sum(j-7<=k<=j and (k+2 if k%10==0 else k)<=j for k in range(0,n,5))
            y=price*.7+settlement*.6+freight*2+risk*1.5
            anchor.append(dict(id=f'A{e}-{j}',material_id=material,decision_at=clock(j),target_at=clock(j+1),known_at=clock(j),label_ready=clock(j+2),price=price,y=y))
            oracle[(material,clock(j))]=(price,settlement,freight,risk,y)
    for name,rows in [('anchor',anchor),('futures',future),('logistics',logistics),('risks',risks)]:src.add(name,rows)
    bindings=[_semantic(f,'anchor',anchor,'label','id',{'price','y'},entity_key='material_id',event_time='decision_at',label_mature_at='label_ready'),
              _semantic(f,'futures',future,'external','id',{'index_price'},entity_key='material_id',event_time='target_at',record_mode='forecast'),
              _semantic(f,'logistics',logistics,'entity','id',{'freight'},entity_key='material_id',valid_from='valid_from',valid_to='valid_to'),
              _semantic(f,'risks',risks,'event','id',set(),entity_key='material_id',event_time='event_at',record_mode='actual')]
    relations=[RelationRule(name='future',left_alias='anchor',right_alias='futures',left_key='material_id',right_key='material_id',cardinality='one_to_many_external',temporal_join='asof_external'),
               RelationRule(name='freight',left_alias='anchor',right_alias='logistics',left_key='material_id',right_key='material_id',cardinality='many_to_one',temporal_join='asof_valid'),
               RelationRule(name='disruptions',left_alias='anchor',right_alias='risks',left_key='material_id',right_key='material_id',cardinality='one_to_many_event_count',temporal_join='lookback_event_count')]
    bundle=f.create_bundle('project-a',DatasetBundleInput(name='Material price synthetic four-source contract',assets=bindings,relations=relations,confirm=True))
    features=[FeatureRule(name='price',source_alias='anchor',operation='direct',column='price'),FeatureRule(name='index_price',source_alias='futures',operation='external_value',column='index_price',relation='future'),FeatureRule(name='freight',source_alias='logistics',operation='dimension_lookup',column='freight',relation='freight'),FeatureRule(name='risk_count',source_alias='risks',operation='event_count',relation='disruptions',lookback_seconds=7*86400,event_type_column='kind',event_type_value='disruption')]
    spec=TaskViewInput(bundle_id=bundle['bundle_id'],anchor_alias='anchor',anchor_id='id',decision_at='decision_at',target_at='target_at',target_column='y',training_cutoff=clock(n+2),features=features,confirm=True)
    d=pv.create(f,'project-a',pv.PartitionedViewInput(specification=spec,partition_rows=100));rows,links=read_parts(f,'project-a',d)
    assert len(rows)==len(links)==360 and len(d['partitions'])==4
    for row,link in zip(rows,links):
        expected=oracle[(row['entity_id'],row['decision_at'])]
        assert [float(row[k]) for k in ('price','index_price','freight','risk_count','target')]==pytest.approx(expected)
        assert row['feature_available_at']<=row['decision_at']
        assert all(future[x['source_row']-1]['id'].endswith('-old') for x in link['source_rows'] if x['alias']=='futures')
        assert all(risks[x['source_row']-1]['known_at']<=row['decision_at'] for x in link['source_rows'] if x['alias']=='risks')
    from timepilot.data_foundation.feature_studies import FeatureStudies, StudyRequest, StudySubmission, FinalConfirmation
    view=pv.model_view(f,'project-a',d['partitioned_view_id'],pv.PartitionModelInput(manifest_sha256=d['manifest_sha256'],confirm=True))
    q=FeatureStudies(f);vid=view['view_id'];req=StudyRequest(baseline=['price'],candidates=['index_price','freight','risk_count'])
    plan=q.preview('project-a',vid,req);q.submit('project-a',vid,StudySubmission(request=req,plan_sha256=plan['plan_sha256'],confirm=True,confirm_test_not_used=True));assert q.work_once()
    dev=q.get('project-a',vid);assert dev['status']=='development_ready',dev
    q.confirm_final('project-a',vid,FinalConfirmation(development_sha256=dev['development_sha256'],confirm=True));assert q.work_once()
    state=q.get('project-a',vid);assert state['status']=='completed',state
    final=state['final'];ev=final['metrics'];pred=final['predictions']
    assert len(pred)==72 and ev['mae']==pytest.approx(np.mean([abs(r['prediction']-r['actual']) for r in pred]))
    assert ev['mae']<final['naive_train_mean_metrics']['mae'],ev
    print('MATERIAL_RECEIPT '+json.dumps({'material_rows':len(rows),'source_counts':{'anchor':len(anchor),'futures':len(future),'logistics':len(logistics),'risks':len(risks)},'issues':d['issues'],'final_rows':len(pred),'evaluation':ev,'baseline':final['naive_train_mean_metrics'],'winner':final['winner'],'features':final['features']},ensure_ascii=False),flush=True)


def test_canonical_identity_legacy_and_reviewed_modes(tmp_path):
    from timepilot.smart_import import SmartImportService,TransformRecipe
    from pydantic import ValidationError
    import io,hashlib
    f=SmartImportService(tmp_path)
    raw='Time,vehicle_model_id,\u8f66\u578b,\u884c\u7c7b\u578b,sales_qty,source_name\n2024-01-01,0001,Old,detail,10,A\n2024-02-01,0001,New,detail,12,A\n2024-01-01,0002,Other,detail,20,A\n2024-02-01,0002,Other,detail,23,A\n2024-02-01,TOTAL,Total,total,35,A\n'
    m=f.ingest(io.BytesIO(raw.encode()),'sales.csv');cid=m['candidates'][0]['candidate_id']
    r=TransformRecipe(candidate_ids=[cid],field_mapping={'series_id':'vehicle_model_id','target':'sales_qty','source_name':'source_name'})
    legacy=r.model_dump_json(exclude={'canonical_entity_identity'});assert r.audit_json()==legacy
    first=f.transform(m['import_id'],r);assert first['version_id']==hashlib.sha256((m['source_sha256']+'|'+legacy+'|smart-import-0.9.0').encode()).hexdigest()[:24]
    assert first['series_count']==3
    canonical=r.model_copy(update={'canonical_entity_identity':True});second=f.transform(m['import_id'],canonical);assert second['series_count']==2 and second['counts']['output_rows']==4 and second['recipe']['canonical_entity_identity'] is True
    rows=f.preview_version(m['import_id'],second['version_id'])['rows'];assert rows[0]['series_id']==rows[1]['series_id'] and rows[0]['vehicle']!=rows[1]['vehicle'];assert rows[2]['series_id']!=rows[0]['series_id']
    with pytest.raises(ValidationError):TransformRecipe(candidate_ids=[cid],canonical_entity_identity=True)
    with pytest.raises(ValidationError):TransformRecipe(candidate_ids=[cid],canonical_entity_identity=True,include_aggregate_rows=True,field_mapping={'series_id':'vehicle_model_id'})
