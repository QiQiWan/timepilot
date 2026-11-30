"""Actual source capture and same-cohort model maintenance acceptance."""
import csv,hashlib,json,sqlite3
from datetime import timedelta
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from threading import Thread
from urllib.parse import urlsplit,parse_qs
from pathlib import Path
import numpy as np
import pytest
from prepare_source_snapshot import capture,digest
from timepilot.data_foundation.contracts import content_sha,TaskViewInput,FoundationError
from timepilot.data_foundation import partition_forecasts as pf,partition_training as pt,partitioned_views as pv,partition_model_results as pm,forecast_monitoring as fm
from test_release_v04227 import fixture
from generate_scale_data import START,stable_row


def parent(path):return {'previous':path,'previous_sha256':digest(path/'connector.json')}
def records(path):
    with (path/'data.csv').open(newline='',encoding='utf-8') as f:return list(csv.DictReader(f))


def test_directory(tmp_path):
    folder=tmp_path/'drop';folder.mkdir();(folder/'a.csv').write_text('code,v\n0001,3\n0002,4\n')
    cfg={'kind':'directory','path':str(folder),'columns':{'entity_id':'code','value':'v'},'primary_key':['entity_id']}
    first=tmp_path/'first';r=capture(cfg,first);assert r['output_rows']==2
    noop=tmp_path/'noop';assert capture(cfg,noop,**parent(first))['status']=='unchanged' and not noop.exists()
    (folder/'b.csv').write_text('code,v\n0002,4\n0003,5\n')
    second=tmp_path/'second';r2=capture(cfg,second,**parent(first));assert r2['output_rows']==3 and r2['identical_replays']==1
    assert records(second)==[{'entity_id':'0001','value':'3'},{'entity_id':'0002','value':'4'},{'entity_id':'0003','value':'5'}]
    assert r2['previous_receipt_sha256']==r['connector_receipt_sha256'] and len(r2['state']['files'])==2
    (folder/'c.csv').write_text('code,v\n0003,99\n')
    with pytest.raises(ValueError,match='conflicting'):capture(cfg,tmp_path/'bad',**parent(second))
    assert not (tmp_path/'bad').exists()
    (folder/'a.csv').write_text('code,v\n0001,7\n')
    with pytest.raises(ValueError,match='changed or disappeared'):capture(cfg,tmp_path/'bad',**parent(second))
    with pytest.raises(ValueError,match='SHA256'):capture(cfg,tmp_path/'bad',previous=second,previous_sha256='0'*64)
    assert records(first)[0]['value']=='3'


def test_sqlite(tmp_path):
    dbpath=tmp_path/'source.sqlite'
    with sqlite3.connect(dbpath) as db:
        db.execute('CREATE TABLE obs(seq INTEGER,code TEXT,val REAL)');db.executemany('INSERT INTO obs VALUES (?,?,?)',[(1,'0001',1.5),(2,'0002',2.5)])
    cfg={'kind':'sqlite','path':str(dbpath),'table':'obs','cursor_field':'seq','initial_cursor':0,'columns':{'cursor':'seq','id':'code','value':'val'},'primary_key':['id']}
    before=digest(dbpath);one=tmp_path/'one';r=capture(cfg,one);assert r['state']['cursor']==2 and digest(dbpath)==before
    with sqlite3.connect(dbpath) as db:db.execute('INSERT INTO obs VALUES(?,?,?)',(3,'0003',3.5))
    two=tmp_path/'two';r=capture(cfg,two,**parent(one));assert r['rows_received']==1 and r['output_rows']==3 and r['state']['cursor']==3
    assert records(two)[2]=={'cursor':'3','id':'0003','value':'3.5'}
    with sqlite3.connect(dbpath) as db:db.executemany('INSERT INTO obs VALUES (?,?,?)',[(4,'0004',4),(4,'0005',5)])
    with pytest.raises(ValueError,match='strictly increasing'):capture(cfg,tmp_path/'bad',**parent(two))
    with pytest.raises(ValueError,match='identifiers'):capture({**cfg,'table':'obs; DROP TABLE obs'},tmp_path/'bad')
    with pytest.raises(ValueError,match='does not exist'):capture({**cfg,'columns':{**cfg['columns'],'value':'missing'}},tmp_path/'bad')
    assert not (tmp_path/'bad').exists()


def test_http(tmp_path,monkeypatch):
    events=[];state={'fail_once':True,'bad':False,'count':7,'redirect':False}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*_):pass
        def do_GET(self):
            after=int(parse_qs(urlsplit(self.path).query)['after'][0]);events.append((after,self.headers.get('Authorization')))
            if state['redirect']:
                self.send_response(302);self.send_header('Location','http://127.0.0.1:1/');self.end_headers();return
            if state['fail_once']:
                state['fail_once']=False;self.send_response(503);self.end_headers();return
            ns=list(range(after+1,min(after+2,state['count'])+1));items=[{'seq':i,'code':f'{i:04}','value':i*2} for i in ns]
            if state['bad'] and items:items[0]['seq']=after
            raw=json.dumps({'items':items,'has_more':bool(ns and ns[-1]<state['count'])}).encode()
            self.send_response(200);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);t=Thread(target=server.serve_forever,daemon=True);t.start()
    try:
        monkeypatch.setenv('TP_SOURCE_TEST_TOKEN','temporary-test-token')
        cfg={'kind':'http','url':f'http://127.0.0.1:{server.server_port}/rows','token_env':'TP_SOURCE_TEST_TOKEN','cursor_field':'seq','initial_cursor':0,'columns':{'cursor':'seq','id':'code','value':'value'},'primary_key':['id']}
        one=tmp_path/'one';r=capture(cfg,one);assert r['output_rows']==7 and r['state']['cursor']==7
        assert [a for a,_ in events]==[0,0,2,4,6] and all(b=='Bearer temporary-test-token' for _,b in events)
        assert 'temporary-test-token' not in (one/'connector.json').read_text()
        state['count']=10;two=tmp_path/'two';r=capture(cfg,two,**parent(one));assert r['output_rows']==10 and r['rows_received']==3 and r['state']['cursor']==10
        assert records(two)[-1]['id']=='0010'
        state['count']=11;state['bad']=True
        with pytest.raises(ValueError,match='strictly increasing'):capture(cfg,tmp_path/'bad',**parent(two))
        state['bad']=False;state['redirect']=True
        with pytest.raises(ValueError,match='redirects'):capture(cfg,tmp_path/'bad',**parent(two))
        assert not (tmp_path/'bad').exists()
    finally:server.shutdown();server.server_close();t.join(timeout=2)


def test_profile_and_comparison(tmp_path,monkeypatch,prospective_review=False):
    f,c,root,payload,j,first,path=fixture(tmp_path,n=120)
    folder,m=pm._load(f,'factory',j,True);model=json.loads(pm.download(f,'factory',j,'model'))
    assert 'drift_reference_sha256' in m and 'samples' not in model
    raw=(folder/'drift-reference.json').read_bytes();assert hashlib.sha256(raw).hexdigest()==m['drift_reference_sha256']
    train=pt.PartitionTraining(f);row=train._row('factory',j,train._actor('factory',write=False));req=pt.PartitionTrainRequest.model_validate(train._document(row,'request'));dev=train._document(row,'development')
    ref,sha=fm.build_training_reference(f,'factory',model,req,dev,lambda *a:None);stored,sha2=fm.training_reference(f,'factory',model,lambda *a:None)
    assert sha==sha2 and ref.rows==stored.rows==12481;np.testing.assert_array_equal(ref.counts,stored.counts)
    for a,b in zip(ref.samples,stored.samples):np.testing.assert_array_equal(np.sort(a),b)
    _,source=pv._manifest(f,'factory',model['asset_id']);spec=TaskViewInput.model_validate(source['identity']['request']['specification']);spec=spec.model_copy(update={'features':spec.features[:1]})
    d=pv.create(f,'factory',pv.PartitionedViewInput(specification=spec,partition_rows=4000));r=pt.PartitionTrainRequest(manifest_sha256=d['manifest_sha256'],features=[spec.features[0].name],train_before=req.train_before,final_from=req.final_from,confirm=True)
    j2=train.submit('factory',d['partitioned_view_id'],r)['job_id'];assert train.work_once();dev2=train.get('factory',j2);assert dev2['status']=='development_ready',dev2
    train.confirm_final('factory',j2,pt.PartitionTrainFinal(development_sha256=dev2['development_sha256'],confirm=True));assert train.work_once();assert train.get('factory',j2)['status']=='completed'
    m2=pm.manifest(f,'factory',j2)
    drop=tmp_path/'incoming';drop.mkdir();(drop/'next.csv').write_bytes(path.read_bytes())
    with path.open(newline='') as stream:fields=csv.DictReader(stream).fieldnames
    cfg={'kind':'directory','path':str(drop),'columns':{k:k for k in fields},'primary_key':[fields[0]]}
    candidate=tmp_path/'candidate';receipt=capture(cfg,candidate);assert receipt['output_rows']==120
    from accept_industrial_scale import ScaleSource
    adapter=ScaleSource(candidate/'data.csv','captured',fields,120,receipt['data_sha256']);old=f.platform._physical
    f.platform._physical=lambda pid,aid,ver:adapter._physical(pid,aid,ver) if aid=='captured' else old(pid,aid,ver)
    endpoint=root+'/partition-forecasts';queue=pf.PartitionForecasts(f);jobs=[];manifests=[]
    for job,sha in [(j,m['model_sha256']),(j2,m2['model_sha256'])]:
        review=c.post(root+'/partition-forecast-models/'+job+'/review-source',json={'asset_id':'captured','version_id':'v1','review_note':'Review connector snapshot captured from source','confirm':True});assert review.status_code==201,review.text
        b=review.json();q={**payload,'model_job_id':job,'model_sha256':sha,'bundle_id':b['bundle_id'],'replacement_reviews':b['replacement_reviews']}
        rr=c.post(endpoint,json=q);assert rr.status_code==202,rr.text;jobs.append(rr.json()['job_id'])
        if job==j:cycle_bundle=b
    def forbidden(*a,**kw):raise AssertionError('repeated training scan')
    monkeypatch.setattr(fm,'build_training_reference',forbidden)
    for jid in jobs:
        assert queue.work_once();state=queue.get('factory',jid);assert state['status']=='succeeded',state
        manifest=queue.manifest('factory',jid);assert manifest['feature_drift']['reference_source']=='frozen_profile';manifests.append(manifest)
    assert manifests[0]['identity']['source_refs']['source']['source_sha256']==receipt['data_sha256']
    from timepilot.data_foundation import forecast_cycles as fc
    now=pf._clock(pf.utcnow()).replace(microsecond=0)+timedelta(seconds=1);due=now+timedelta(minutes=1);clock=[now]
    with monkeypatch.context() as mc:
        mc.setattr(fc,'utcnow',lambda:clock[0].isoformat());mc.setattr(pf,'utcnow',lambda:clock[0].isoformat())
        end=START+timedelta(minutes=first+120);lag=int((due-end).total_seconds());cycles=fc.ForecastCycles(f);endpoint_cycle=root+'/forecast-cycles'
        cfg=dict(name='captured-data',model_job_id=j,model_sha256=m['model_sha256'],first_run_at=due.isoformat(),interval_seconds=7200,data_lag_seconds=lag,partition_rows=100,min_rows_per_slot=120,confirm=True)
        r=c.post(endpoint_cycle,json=cfg);assert r.status_code==201,r.text;cu=endpoint_cycle+'/'+r.json()['cycle_id'];claim={'receipt':{k:v for k,v in receipt.items() if k!='connector_receipt_sha256'},'connector_receipt_sha256':receipt['connector_receipt_sha256']}
        reg={'bundle_id':cycle_bundle['bundle_id'],'replacement_reviews':cycle_bundle['replacement_reviews'],'capture_receipts':{'source':claim},'confirm':True}
        assert c.post(cu+'/bundles',json={**reg,'capture_receipts':{'source':{**claim,'connector_receipt_sha256':'0'*64}}}).status_code==422
        result=c.post(cu+'/bundles',json=reg);assert result.status_code==200,result.text;record=result.json();assert record['capture_evidence']['source']['connector_receipt_sha256']==receipt['connector_receipt_sha256'];assert c.post(cu+'/bundles',json=reg).json()==record
        clock[0]=due;assert cycles.work_once();slot=c.get(cu+'/history').json();assert slot['versions'][0]==record and slot['slots'][0]['status']=='dispatched',slot
        assert queue.work_once();cycle_job=slot['slots'][0]['job_id'];assert queue.get('factory',cycle_job)['status']=='succeeded';assert queue.manifest('factory',cycle_job)['rows']==120

    q={'reference_job_id':jobs[0],'reference_manifest_sha256':manifests[0]['manifest_sha256'],'candidate_job_id':jobs[1],'candidate_manifest_sha256':manifests[1]['manifest_sha256'],'evaluation_as_of':pf.utcnow()}
    url=root+'/forecast-comparison';response=c.post(url,json=q);assert response.status_code==200,response.text;assert response.json()['recommendation']=='insufficient_paired_actuals'
    rows=[queue.query('factory',jid,0,200)['items'] for jid in jobs];actual=[float(stable_row(first+i)['produced_units']) for i in range(120)]
    cutoff=pf.utcnow();available=(START+timedelta(minutes=first+500)).isoformat()
    if prospective_review:
        from timepilot.data_foundation import forecast_comparison as fc_compare
        from timepilot.data_foundation import maintenance_review as mr, actual_revisions as ar
        future=pf._clock(cutoff)+timedelta(minutes=2)
        available=(future-timedelta(minutes=1)).isoformat();cutoff=future.isoformat()
        for mod in (pf,fc_compare,mr,ar):monkeypatch.setattr(mod,'utcnow',lambda:cutoff)
    for i,jid in enumerate(jobs):
        items=[{'sample_id':r['sample_id'],'actual':y,'available_at':available} for r,y in zip(rows[i],actual)]
        rr=c.post(endpoint+'/'+jid+'/actuals',json={'manifest_sha256':manifests[i]['manifest_sha256'],'evaluation_as_of':cutoff,'source_reference':'Same independent fixture outcomes','items':items,'confirm':True});assert rr.status_code==200,rr.text
    q['evaluation_as_of']=pf.utcnow();response=c.post(url,json=q);assert response.status_code==200,response.text;rep=response.json();assert rep['rows']==rep['matched']==120 and rep['coverage']==1 and (rep['recommendation'] in ('review_candidate','retain_reference_pending_review') if prospective_review else rep['recommendation']=='review_retrospective_evidence')
    for key,rs in zip(('reference','candidate'),rows):
        pred=np.array([r['prediction'] for r in rs]);y=np.array(actual);e=pred-y
        assert rep[key]['mae']==pytest.approx(np.mean(abs(e)));assert rep[key]['rmse']==pytest.approx(np.sqrt(np.mean(e*e)));assert rep[key]['wape']==pytest.approx(sum(abs(e))/sum(abs(y)))
    assert rep['candidate_wins']+rep['ties']+rep['candidate_losses']==120 and rep['comparison_sha256']==content_sha({k:v for k,v in rep.items() if k!='comparison_sha256'})
    assert c.post(url,json=q).json()==rep
    assert c.post(url,json={**q,'candidate_manifest_sha256':'0'*64}).status_code==422
    assert c.post(url.replace('/factory/','/other/'),json=q).status_code==404
    q_review=q.copy();rjob=j;rsha=m['model_sha256'];cjob=j2;csha=m2['model_sha256']
    if prospective_review and rep['candidate_minus_reference_mae']>0:
        q_review.update(reference_job_id=q['candidate_job_id'],reference_manifest_sha256=q['candidate_manifest_sha256'],candidate_job_id=q['reference_job_id'],candidate_manifest_sha256=q['reference_manifest_sha256'])
        rjob,cjob=cjob,rjob;rsha,csha=csha,rsha
    evidence=c.post(url,json=q_review).json()
    slots=root+'/forecast-model-use';review_url=root+'/forecast-maintenance/reviews';history=root+'/forecast-maintenance/maintenance/history'
    slot={'name':'maintenance','expected_revision':0,'model_job_id':rjob,'model_sha256':rsha,'note':'Initial reviewed usage of reference model','confirm':True}
    assert c.post(slots,json=slot).status_code==200
    request={'name':'maintenance','expected_revision':1,'comparison':q_review,'comparison_sha256':evidence['comparison_sha256'],'decision':'retain','note':'Review exact comparison and preserve reference model','confirm':True}
    assert c.post(review_url,json={**request,'confirm':False}).status_code==422
    assert c.post(review_url,json={**request,'comparison_sha256':'0'*64}).status_code==422
    retained=c.post(review_url,json=request);assert retained.status_code==200,retained.text
    assert retained.json()['resulting_revision']==1 and c.post(review_url,json=request).json()==retained.json()
    assert c.get(history).json()['total']==1
    assert c.post(review_url.replace('/factory/','/other/'),json=request).status_code==404
    switch={**request,'decision':'switch','note':'Confirm candidate after reviewing paired comparison evidence'}
    if prospective_review:
        # A late provenance correction invalidates a stale switching decision,
        # even when the numeric outcome is unchanged. Historical reads stay stable.
        cutoff=(pf._clock(cutoff)+timedelta(minutes=2)).isoformat()
        for i,jid in enumerate(jobs):
            sid=rows[i][0]['sample_id'];u=endpoint+'/'+jid
            hist=c.get(u+'/actuals/'+sid+'/history').json()
            correction={'manifest_sha256':manifests[i]['manifest_sha256'],'sample_id':sid,'expected_record_sha256':hist['current_sha256'],'actual':actual[0],'available_at':cutoff,'evaluation_as_of':cutoff,'source_reference':'Reconciled source fixture outcome','reason':'Verified revised provenance record','confirm':True}
            rr=c.post(u+'/actual-revisions',json=correction);assert rr.status_code==200,rr.text
        assert c.post(url,json=q_review).json()==evidence
        stale=c.post(review_url,json=switch);assert stale.status_code==409,stale.text
        q_new={**q_review,'evaluation_as_of':cutoff};fresh=c.post(url,json=q_new);assert fresh.status_code==200,fresh.text
        evidence=fresh.json();switch={**switch,'comparison':q_new,'comparison_sha256':evidence['comparison_sha256']}
        # Exercise the real SQL transaction with an injected failure after
        # the candidate revision INSERT but before the review INSERT commits.
        import sqlite3
        from timepilot.data_foundation import maintenance_review as mr
        with f.catalog._db() as db:db.execute("CREATE TRIGGER fail_maintenance_review BEFORE INSERT ON df_forecast_maintenance_reviews BEGIN SELECT RAISE(ABORT,'synthetic transaction failure'); END")
        try:
            with pytest.raises(sqlite3.IntegrityError):mr.MaintenanceReviews(f).submit('factory',mr.MaintenanceReview.model_validate(switch))
        finally:
            with f.catalog._db() as db:db.execute('DROP TRIGGER fail_maintenance_review')
        assert c.get(slots).json()['items'][0]['revision']==1 and c.get(history).json()['total']==1
        # Force two different confirmed requests to share the same evaluated
        # evidence and revision. Exactly one can commit the switch.
        import threading
        from concurrent.futures import ThreadPoolExecutor
        barrier=threading.Barrier(2);original_compare=mr.compare_forecasts
        def simultaneous(*args,**kwargs):
            evidence=original_compare(*args,**kwargs);barrier.wait(timeout=30);return evidence
        monkeypatch.setattr(mr,'compare_forecasts',simultaneous)
        requests=[switch,{**switch,'note':'Second concurrent reviewed candidate decision'}]
        try:
            with ThreadPoolExecutor(max_workers=2) as executor:responses=list(executor.map(lambda payload:c.post(review_url,json=payload),requests))
        finally:monkeypatch.setattr(mr,'compare_forecasts',original_compare)
        assert sorted(x.status_code for x in responses)==[200,409]
        k=next(i for i,r in enumerate(responses) if r.status_code==200);changed=responses[k];switch=requests[k]
        print('TRANSACTION_RECEIPT '+json.dumps({'transaction_rollback':True,'stale_evidence_status':stale.status_code,'concurrent_switch_statuses':[r.status_code for r in responses],'committed_revision':changed.json()['resulting_revision']}),flush=True)
    else:changed=c.post(review_url,json=switch)
    if prospective_review:
        assert evidence['prospective_evidence_rows']==120 and evidence['candidate_minus_reference_mae']<0
        assert changed.status_code==200,changed.text;assert changed.json()['resulting_revision']==2
        assert c.get(slots).json()['items'][0]['model_job_id']==cjob
        assert c.post(review_url,json=switch).json()==changed.json()
        assert c.post(review_url,json={**switch,'note':'Stale different decision should reject after switching'}).status_code==409
        restored=c.post(slots,json={**slot,'expected_revision':2,'note':'Rollback named version after internal review exercise'})
        assert restored.status_code==200,restored.text;assert restored.json()['revision']==3
        assert c.get(history).json()['total']==2
    else:
        assert changed.status_code==422,changed.text
        assert c.get(slots).json()['items'][0]['model_job_id']==rjob
        assert c.get(history).json()['total']==1
    for a,sha in zip(jobs,[m['model_sha256'],m2['model_sha256']]):assert queue.manifest('factory',a)['identity']['model_sha256']==sha
    print('REVIEW_RECEIPT '+json.dumps({'prospective_fixture':prospective_review,'review':retained.json(),'switch_status':changed.status_code,'switch':changed.json() if prospective_review else None},ensure_ascii=False),flush=True)
    with f.catalog._db() as db:db.execute('UPDATE df_forecast_maintenance_reviews SET digest=? WHERE name=?',('0'*64,'maintenance'))
    assert c.get(history).status_code==422
    assert c.post(review_url,json=request).status_code==422
    with f.catalog._db() as db:db.execute('UPDATE df_forecast_actuals SET actual=actual+1 WHERE job_id=? AND sample_id=?',(jobs[1],rows[1][0]['sample_id']))
    assert c.post(url,json=q).status_code==422
    (folder/'drift-reference.json').write_bytes(raw+b' ')
    with pytest.raises(FoundationError,match='checksum'):fm.training_reference(f,'factory',model,lambda *a:None)
    assert c.get(root+'/partition-training/'+j+'/prediction-asset').status_code==422
    (folder/'drift-reference.json').write_bytes(raw)
    print('MAINTENANCE_RECEIPT '+json.dumps({'capture':receipt,'profile_rows':stored.rows,'profile_bytes':len(raw),'cycle_rows':120,'comparison':rep},ensure_ascii=False),flush=True)


def test_comparison_schema():
    from timepilot.data_foundation.forecast_comparison import ForecastComparisonRequest
    assert json.loads((Path(__file__).resolve().parents[1]/'contracts/data_foundation/forecast_comparison_request.schema.json').read_text())==ForecastComparisonRequest.model_json_schema()


def test_cost_aware_classification(tmp_path,monkeypatch):
    from test_release_v04231 import test_real_fault_domain_holdout
    test_real_fault_domain_holdout(tmp_path,'condition',monkeypatch,operating_point={'false_negative_cost':5,'false_positive_cost':1,'calibrate':True})


def test_insufficient_calibration_support():
    from timepilot.data_foundation.classification_operating_point import OperatingPointPolicy,fit_operating_point,evaluate_operating_point
    w={'id':'baseline','folds':[{'predictions':[{'sample_id':str(i),'actual':int(i==0),'prediction':.2} for i in range(50)]}]}
    op=fit_operating_point(w,OperatingPointPolicy());assert op['status']=='insufficient_class_support' and op['threshold'] is None
    assert evaluate_operating_point([0,1],[.1,.9],op)['status']=='insufficient_class_support'
