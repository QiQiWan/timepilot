"""Actual HTTP, signed CSV, isolated fitting and independent numerical oracles."""
from datetime import datetime,timedelta,timezone
import json
from pathlib import Path
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sklearn.metrics import average_precision_score,precision_recall_curve,auc,confusion_matrix
from sklearn.linear_model import Ridge
from sklearn.preprocessing import StandardScaler
from timepilot.data_foundation.contracts import AssetSemantic,FieldRule,AssetBinding,DatasetBundleInput,TaskViewInput,FeatureRule,content_sha
from timepilot.data_foundation.feature_studies import FeatureStudies,StudyRequest,_source,_membership
from timepilot.data_foundation.domain_evaluation import binary_evidence
from timepilot.data_foundation.business_templates import BusinessTemplateRequest
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.service import DataFoundationService
from test_data_foundation_v0411 import Project,Sources

START=datetime(2024,1,1,tzinfo=timezone.utc)
def clock(i,minutes=0):return (START+timedelta(hours=i,minutes=minutes)).isoformat()
def semantic(f,aid,rows,target,*,label=False,unit=None):
    f.platform.add(aid,rows)
    clocks={'event_at','known_at','decision_at','label_mature_at','power_known_at'}
    fields=[]
    for col in rows[0]:
        technical=col in clocks or col in ('id','equipment_id','entity_id')
        fields.append(FieldRule(source_column=col,status='confirmed',physical_type='string' if technical else 'float',semantic_type='time' if col in clocks else 'identifier' if technical else 'label' if label and col==target else 'measurement',availability_role='postfact' if label and col==target else 'unspecified' if technical else 'observed',unit=unit if col==target else None,available_at_column='power_known_at' if col=='power_kw' and 'power_known_at' in rows[0] else None))
    sem=AssetSemantic(asset_id=aid,version_id='v1',shapes=['panel','label'] if label else ['panel'],grain='one synthetic equipment observation',record_mode='actual',primary_key=['id'],entity_key='equipment_id' if 'equipment_id' in rows[0] else 'entity_id',entity_namespace='synthetic.equipment',event_time='event_at',known_at='known_at',label_mature_at='label_mature_at' if label else None,availability='known_time',time_zone='UTC',fields=fields,confirmed=True,review_note='Synthetic known feature and label clocks; test only')
    return f.register_semantic('a',sem)['semantic_sha256']


def fixture(tmp_path):
    f=DataFoundationService(Project(tmp_path),Sources(tmp_path));rows=[];rng=np.random.default_rng(431)
    for i in range(150):
        for e in range(6):
            failure=(i*7+e*3)%19 in (0,1,2)
            regime=(i+e)%3
            load=35+regime*11+rng.normal(0,3)+(10 if failure else 0)
            temp=30+load*.18+rng.normal(0,2)+(11 if failure else 0)
            power=2+load*.12+rng.normal(0,.5)
            rows.append(dict(id=f'{e}-{i}',equipment_id=f'D{e:02}',event_at=clock(i),known_at=clock(i,1),decision_at=clock(i,2),label_mature_at=clock(i+4),temperature_c=f'{temp:.8f}',load_pct=f'{load:.8f}',power_kw=f'{power:.8f}',condition_code=regime,failure_label=int(failure)))
    sig=semantic(f,'fault',rows,'failure_label',label=True)
    b=f.create_bundle('a',DatasetBundleInput(name='Synthetic equipment panel',assets=[AssetBinding(alias='equipment',asset_id='fault',version_id='v1',semantic_sha256=sig)],confirm=True))
    features=[FeatureRule(name=n,source_alias='equipment',operation='direct',column=n) for n in ('temperature_c','load_pct','power_kw','condition_code')]
    spec=TaskViewInput(bundle_id=b['bundle_id'],anchor_alias='equipment',anchor_id='id',decision_at='decision_at',target_column='failure_label',training_cutoff=clock(160),features=features,confirm=True)
    v=f.publish_view('a',spec);assert v['row_count']==900
    return f,sig,v


@pytest.mark.parametrize('kind',['entity','condition'])
def test_real_fault_domain_holdout(tmp_path,kind,monkeypatch,operating_point=None):
    f,sig,v=fixture(tmp_path);vid=v['view_id'];queue=FeatureStudies(f)
    import threading
    from timepilot.modeling_workflow import ModelingWorkbench
    from timepilot.model_task_store import ModelTaskStore
    from timepilot.model_task_execution import ModelTaskRunService
    from timepilot.data_foundation.model_bridge import TaskViewModelBridge
    modeling=ModelingWorkbench.__new__(ModelingWorkbench);modeling.catalog=f.catalog;modeling.home=tmp_path/'modeling';modeling.home.mkdir();modeling._lock=threading.RLock();modeling.data_foundation=f
    tasks=ModelTaskStore(f.catalog,modeling);bridge=TaskViewModelBridge(f,tasks,ModelTaskRunService(tasks,modeling))
    app=FastAPI();app.include_router(create_data_foundation_router(f,bridge,feature_studies=queue));client=TestClient(app);base='/api/v1/projects/a/data-foundation';url=base+'/task-views/'+vid+'/feature-study'
    payload=dict(baseline=['temperature_c'],candidates=['load_pct','power_kw'],task_kind='tabular_classification',positive_label='1',negative_label='0',compare_forest=True,domain_holdout={'kind':'entity','entities':['D04','D05']} if kind=='entity' else {'kind':'condition','condition_feature':'condition_code','condition_values':[2]})
    if operating_point is not None:payload['operating_point']=operating_point
    req=StudyRequest.model_validate(payload);view,rows,ids=_source(f,'a',vid)
    config=req.domain_holdout;selected=lambda r:r['entity_id'] in config.entities if kind=='entity' else float(r['condition_code']) in config.condition_values
    expected_dev=[j for j,r in enumerate(rows) if not selected(r) and r['decision_at']<clock(120,2) and r['label_mature_at']<=clock(120,2)]
    expected_test=[j for j,r in enumerate(rows) if selected(r) and r['decision_at']>=clock(120,2)]
    info,dev,test,folds=_membership(view,rows,ids,req);assert dev==expected_dev and test==expected_test
    assert info['excluded_domain_time']['rows']==360 and len(test)==60 and len(dev)==468
    for tr,va,_ in folds:assert all(not selected(rows[i]) for i in tr+va) and not (set(tr+va)&set(test))
    bad={**payload,'domain_holdout':{'kind':'entity','entities':['absent']}}
    assert client.post(url+'/preview',json=bad).status_code==422
    assert client.get(url).json()['status']=='not_created'
    response=client.post(url+'/preview',json=payload);assert response.status_code==200,response.text;p=response.json()
    assert p['plan']['membership']==info
    r=client.post(url,json={'request':payload,'plan_sha256':p['plan_sha256'],'confirm':True,'confirm_test_not_used':True});assert r.status_code==201,r.text
    from timepilot.data_foundation import feature_studies as fs
    old=fs._arrays;phase=['development'];trace=[]
    def traced(rr,indices,cols,req):
        if phase[0]=='development':assert not set(indices)&set(test) and set(indices)<=set(dev)
        trace.append((phase[0],len(indices)));return old(rr,indices,cols,req)
    monkeypatch.setattr(fs,'_arrays',traced)
    assert queue.work_once();d=client.get(url).json();assert d['status']=='development_ready',d
    phase[0]='final';assert client.post(url+'/final',json={'development_sha256':d['development_sha256'],'confirm':True}).status_code==200
    assert queue.work_once();done=client.get(url).json();assert done['status']=='completed',done
    final=done['final'];rec=final['predictions'];assert [x['sample_id'] for x in rec]==[ids[i] for i in test]
    y=np.array([float(rows[i]['target']) for i in test]);pred=np.array([x['prediction'] for x in rec]);assert np.array_equal(y,[x['actual'] for x in rec]);assert 0<y.mean()<.3
    evidence=final['classification_evidence'];tn,fp,fn,tp=confusion_matrix(y,pred>=.5,labels=[0,1]).ravel()
    assert [evidence[k] for k in ('tn','fp','fn','tp')]==[tn,fp,fn,tp]
    assert evidence['false_positive_rate']==pytest.approx(fp/(fp+tn));assert evidence['false_negative_rate']==pytest.approx(fn/(fn+tp));assert evidence['average_precision']==pytest.approx(average_precision_score(y,pred));pr,rc,_=precision_recall_curve(y,pred);assert evidence['pr_auc_trapezoid']==pytest.approx(auc(rc,pr))
    assert final['membership']['domain']==info['domain'] and final['membership']['excluded_domain_time']==info['excluded_domain_time']
    assert final['metrics']['average_precision']==pytest.approx(evidence['average_precision'])
    if operating_point is not None:
        from scipy.special import expit
        from sklearn.linear_model import LogisticRegression
        op=d['development']['classification_operating_point'];assert op['status']=='ready',op
        full=queue._document(queue._row('a',vid,queue.auth._actor('a',write=False)),'development');w=next(x for x in full['variants'] if x['id']==full['winner']);rr=[x for fold in w['folds'] for x in fold['predictions']]
        assert not set(x['sample_id'] for x in rr)&set(x['sample_id'] for x in rec)
        yd=np.array([x['actual'] for x in rr]);pd=np.array([x['prediction'] for x in rr]);logit=lambda z:np.log(np.clip(z,1e-6,1-1e-6)/np.clip(1-z,1e-6,1-1e-6))
        cal=LogisticRegression(C=1.,solver='lbfgs',max_iter=1000,random_state=42).fit(logit(pd).reshape(-1,1),yd)
        assert op['calibration']['slope']==pytest.approx(cal.coef_[0,0]);assert op['calibration']['intercept']==pytest.approx(cal.intercept_[0])
        pc=expit(cal.coef_[0,0]*logit(pd)+cal.intercept_[0]);fnc=operating_point['false_negative_cost'];fpc=operating_point['false_positive_cost']
        cost=lambda i:(fnc*sum((yd==1)&(pc<i/100))+fpc*sum((yd==0)&(pc>=i/100)),abs(i-50),i)
        assert op['threshold']==min(range(101),key=cost)/100
        adj=expit(cal.coef_[0,0]*logit(pred)+cal.intercept_[0]);ev=final['classification_operating_point'];assert ev['development_policy_sha256']==content_sha(op)
        counts=confusion_matrix(y,adj>=op['threshold'],labels=[0,1]).ravel();assert [ev['selected_adjusted'][k] for k in ('tn','fp','fn','tp')]==list(counts)
        assert ev['adjusted_brier']==pytest.approx(np.mean((adj-y)**2));assert ev['selected_cost_per_row']==pytest.approx((counts[2]*fnc+counts[1]*fpc)/len(y))
        print('OPERATING_POINT_RECEIPT '+json.dumps({'development':op,'final':ev},ensure_ascii=False),flush=True)
    print('FAULT_RECEIPT '+json.dumps({'kind':kind,'membership':info,'metrics':final['metrics'],'classification':evidence,'baseline':final['classification_baseline_evidence'],'winner':final['winner'],'model':final['model'],'fit_count':len(d['development']['variants'])*req.folds,'development_reads':sum(a=='development' for a,_ in trace)},ensure_ascii=False),flush=True)


def test_business_templates_signed_and_ambiguous(tmp_path):
    f,sig,v=fixture(tmp_path);app=FastAPI();app.include_router(create_data_foundation_router(f));c=TestClient(app);base='/api/v1/projects/a/data-foundation';url=base+'/assets/fault/versions/v1/business-template'
    assert len(c.get(base+'/business-templates').json()['items'])==5
    d=c.post(url,json={'template_id':'equipment_failure','semantic_sha256':sig});assert d.status_code==200,d.text;d=d.json();assert d['ready_for_review'] and d['mapping']['target']=='failure_label' and len(d['suggested_features'])==3
    assert d['suggestion_sha256']==content_sha({k:v for k,v in d.items() if k!='suggestion_sha256'})
    assert c.post(url,json={'template_id':'equipment_failure','semantic_sha256':sig,'target_column':'temperature_c'}).status_code==422
    assert c.post(url.replace('/a/','/b/'),json={'template_id':'equipment_failure','semantic_sha256':sig}).status_code==404
    for k,col in [('vehicle_sales','sales_qty'),('material_price','unit_price'),('work_order_demand','demand_qty'),('equipment_temperature','temperature_c')]:
        rows=[dict(id=str(i),entity_id='0001',event_at=clock(i),known_at=clock(i),**{col:1+i}) for i in range(60)]
        sd=semantic(f,k,rows,col,unit='reviewed_unit');u=base+'/assets/'+k+'/versions/v1';t=c.post(u+'/business-template',json={'template_id':k,'semantic_sha256':sd});assert t.status_code==200,t.text;t=t.json();assert t['mapping']['target']==col and t['ready_for_review'] and t['mapping']['unit']=='reviewed_unit'
        rev=c.get(u+'/sequence-context').json()['revisions'][0];assert any(a['template_id']==k and a['mapping']['target']==col for a in rev['business_templates'])
        assert 'origins' in t['manual_inputs'] and t['sequence_defaults']['horizons']
    rows=[dict(id=str(i),entity_id='0001',event_at=clock(i),known_at=clock(i),unit_price=1+i,price=2+i) for i in range(60)]
    sig2=semantic(f,'ambiguous',rows,'unit_price');u=base+'/assets/ambiguous/versions/v1/business-template';r=c.post(u,json={'template_id':'material_price','semantic_sha256':sig2}).json();assert r['mapping']['target'] is None and 'target_selection' in r['missing_roles'];assert c.post(u,json={'template_id':'material_price','semantic_sha256':sig2,'target_column':'unit_price'}).json()['mapping']['target']=='unit_price'
    assert binary_evidence([1,1],[.3,.8])['false_positive_rate'] is None
    assert binary_evidence([0,0],[.3,.8])['false_negative_rate'] is None


def test_equipment_multivariate_sequence_http(tmp_path):
    f=DataFoundationService(Project(tmp_path),Sources(tmp_path));rng=np.random.default_rng(2026);data={};rows=[]
    for e in range(3):
        load=rng.uniform(15,95,145);power=rng.uniform(1,20,145);temp=np.zeros(145);temp[0]=40
        for i in range(1,145):temp[i]=.55*temp[i-1]+.16*load[i-1]+.7*power[i-1]+12
        data[f'{e:03}']=(temp,load,power)
        for i in range(145):rows.append(dict(id=f'{e}-{i}',equipment_id=f'{e:03}',event_at=clock(i),known_at=clock(i,1),temperature_c=temp[i],load_pct=load[i],power_kw=power[i],power_known_at=clock(i,2)))
    sig=semantic(f,'telemetry',rows,'temperature_c',unit='Cel');app=FastAPI();app.include_router(create_data_foundation_router(f));c=TestClient(app);url='/api/v1/projects/a/data-foundation/assets/telemetry/versions/v1'
    q=dict(semantic_sha256=sig,target='temperature_c',entities=list(data),historical_columns=['load_pct','power_kw'],history_start_at=clock(0),origins=[clock(96),clock(120)],step_seconds=3600,decision_delay_seconds=120,context_steps=12,horizons=[1,6,12],models=['last_value','seasonal_naive','multioutput_ridge'],seasonal_period=24,evaluation_as_of=clock(145),confirm_development_only=True)
    # Seasonal naive needs window >= period. Use 24 history points in the real test.
    q['context_steps']=24
    p=c.post(url+'/sequence-preflight',json=q);assert p.status_code==200,p.text;assert p.json()['prediction_count']==54
    r=c.post(url+'/sequence-forecast',json=q);assert r.status_code==200,r.text;r=r.json()
    maxdiff=0;checked=0
    for o in (96,120):
        xx=[];yy=[]
        for k in range(23,o-12+1):
            for temp,load,power in data.values():
                xx.append(list(temp[k-23:k+1])+[v for i in range(k-23,k+1) for v in (load[i],power[i])]);yy.append([temp[k+h] for h in (1,6,12)])
        sc=StandardScaler().fit(xx);m=Ridge(alpha=1).fit(sc.transform(xx),yy)
        for entity,(temp,load,power) in data.items():
            x=list(temp[o-23:o+1])+[v for i in range(o-23,o+1) for v in (load[i],power[i])];pred=m.predict(sc.transform([x]))[0]
            got=[p for p in r['forecasts'] if p['entity']==entity and p['origin_at']==clock(o) and p['model']=='multioutput_ridge']
            assert len(got)==3 and all(len(p['historical_x'])==48 for p in got)
            maxdiff=max(maxdiff,float(np.max(np.abs(pred-[p['prediction'] for p in got]))));checked+=len(got)
            assert [p['prediction'] for p in got]==pytest.approx(pred,abs=1e-8)
            assert all(a['available_at']<=p['decision_at'] for p in got for a in p['historical_x'])
    assert checked==18 and all(f['input_width']==72 for f in r['fits'])
    single=c.post(url+'/sequence-forecast',json={**q,'historical_columns':[]});assert single.status_code==200,single.text
    late=[{**row,'power_known_at':clock(121)} if row['id']=='0-120' else row for row in rows];late_sig=semantic(f,'late',late,'temperature_c',unit='Cel');bad=c.post(url.replace('/telemetry/','/late/')+'/sequence-preflight',json={**q,'semantic_sha256':late_sig});assert bad.status_code==422 and 'late historical X' in bad.text
    new=[row for row in rows if int(row['id'].split('-')[1])<=120];ns=semantic(f,'future',new,'temperature_c',unit='Cel');p=c.post(url.replace('/telemetry/','/future/')+'/sequence-forecast',json={**q,'semantic_sha256':ns,'origins':[clock(120)],'models':['multioutput_ridge'],'mode':'future_inference','evaluation_as_of':None,'confirm_development_only':False});assert p.status_code==200,p.text;assert len(p.json()['forecasts'])==9 and all('actual' not in a for a in p.json()['forecasts'])
    print('TELEMETRY_RECEIPT '+json.dumps({'rows':len(rows),'forecasts':len(r['forecasts']),'verified_ridge_predictions':checked,'max_abs_difference':maxdiff,'multivariate_metrics':r['metrics'],'univariate_ridge_metrics':[x for x in single.json()['metrics'] if x['model']=='multioutput_ridge'],'future_predictions':9,'input_width':72},ensure_ascii=False),flush=True)


def test_schema_contracts():
    from timepilot.data_foundation.feature_studies import StudySubmission
    from timepilot.data_foundation.auto_study import AutoStudyRequest,AutoStudySubmission
    root=Path(__file__).resolve().parents[1]/'contracts/data_foundation'
    for name,cls in [('feature_study_request',StudyRequest),('feature_study_submission',StudySubmission),('auto_study_request',AutoStudyRequest),('auto_study_submission',AutoStudySubmission),('business_template_request',BusinessTemplateRequest)]:assert json.loads((root/(name+'.schema.json')).read_text())==cls.model_json_schema()
