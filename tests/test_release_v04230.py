"""Periodic forecast dispatch, incremental snapshot and descriptive drift.
Actual application HTTP, signed source fixture, real fitted model/Worker.
"""
import csv,json,math,hashlib
from datetime import datetime,timedelta,timezone
from pathlib import Path
import numpy as np
import pytest
from scipy.stats import ks_2samp
from test_release_v04227 import fixture
from generate_scale_data import START,stable_row,FIELDS
from accept_industrial_scale import ScaleSource
from timepilot.data_foundation import forecast_cycles as fc, forecast_monitoring as fm, partition_forecasts as pf
from timepilot.data_foundation.service import hash_file
from timepilot.data_foundation.contracts import content_sha
from prepare_incremental_csv import prepare,digest


def test_incremental_snapshot(tmp_path):
    a=tmp_path/'base.csv';b=tmp_path/'delta.csv';a.write_text('id,value\n0001,"a,b"\n0002,x\n');b.write_text('id,value\n0002,x\n0003,y\n0003,y\n')
    out=tmp_path/'published';receipt=prepare(a,b,out,['id'],digest(a),digest(b))
    assert receipt['output_rows']==3 and receipt['inserted_rows']==1 and receipt['identical_replays']==2
    assert list(csv.DictReader((out/'data.csv').open()))==[{'id':'0001','value':'a,b'},{'id':'0002','value':'x'},{'id':'0003','value':'y'}]
    assert receipt==json.loads((out/'receipt.json').read_text()) and receipt['output_sha256']==digest(out/'data.csv')
    with pytest.raises(ValueError,match='exists'):prepare(a,b,out,['id'],digest(a),digest(b))
    b.write_text('id,value\n0002,z\n');bad=tmp_path/'bad'
    with pytest.raises(ValueError,match='conflicting'):prepare(a,b,bad,['id'],digest(a),digest(b))
    assert not bad.exists()
    with pytest.raises(ValueError,match='SHA256'):prepare(a,b,bad,['id'],'0'*64,digest(b))
    a.write_text('id,value\n0001,x\n0001,x\n')
    with pytest.raises(ValueError,match='Duplicate'):prepare(a,b,bad,['id'],digest(a),digest(b))
    assert not bad.exists()


def test_drift_exact_counts_and_sampled_ks():
    n=10000;rng=np.random.default_rng(12);x=rng.normal(size=(n,2));y=x.copy();y[:,0]+=4;y[:2000,1]=np.nan
    ref=fm.Profile(['x','z'],[0,0],[1,1],1);cur=fm.Profile(['x','z'],[0,0],[1,1],2);ref.add(x);cur.add(y)
    rep=fm.compare(ref,cur);a,b=rep['items']
    assert a['flags']==['psi','ks'] and 'missing_rate' in b['flags'];assert b['current_missing_rate']==.2
    for j,row in enumerate(rep['items']):
        def hist(v):return [*np.histogram(v[np.isfinite(v)],bins=[-np.inf,*fm.EDGES,np.inf])[0].tolist(),int(np.isnan(v).sum())]
        h1,h2=hist(x[:,j]),hist(y[:,j]);assert row['reference_counts']==h1 and row['current_counts']==h2
        p=(np.array(h1)/n+.5/n)/(1+.5*len(h1)/n);q=(np.array(h2)/n+.5/n)/(1+.5*len(h2)/n)
        assert row['psi']==pytest.approx(sum((q-p)*np.log(q/p)))
        assert row['ks_d']==pytest.approx(ks_2samp(ref.samples[j],cur.samples[j]).statistic)
    # Chunk boundaries must not alter either counts or deterministic sample.
    split=fm.Profile(['x','z'],[0,0],[1,1],2)
    for i in range(0,n,113):split.add(y[i:i+113])
    assert fm.compare(ref,split)==rep
    small=fm.Profile(['x'],[0],[1],3);small.add(np.zeros((30,1)));z=fm.Profile(['x'],[0],[1],4);z.add(np.ones((30,1))*10)
    assert fm.compare(small,z)['items'][0]['flags']==[]
    print('DRIFT_RECEIPT '+json.dumps(rep))


def test_cycle_dispatch_monitor_and_late_registration(tmp_path,monkeypatch):
    f,c,root,payload,j,first,path=fixture(tmp_path,n=240)
    queue=pf.PartitionForecasts(f);cycles=fc.ForecastCycles(f)
    # Wall-clock simulation advances the dispatcher, not source feature clocks.
    now=datetime.now(timezone.utc).replace(microsecond=0)+timedelta(seconds=1);clock=[now];monkeypatch.setattr(fc,'utcnow',lambda:clock[0].isoformat());monkeypatch.setattr(pf,'utcnow',lambda:clock[0].isoformat());monkeypatch.setattr(fm,'utcnow',lambda:clock[0].isoformat())
    interval=120*60;due=now+timedelta(minutes=1);first_end=START+timedelta(minutes=first+120);lag=int((due-first_end).total_seconds())
    endpoint=root+'/forecast-cycles';cfg=dict(name='equipment-hourly',model_job_id=j,model_sha256=payload['model_sha256'],first_run_at=due.isoformat(),interval_seconds=interval,data_lag_seconds=lag,partition_rows=100,min_rows_per_slot=120,confirm=True)
    r=c.post(endpoint,json=cfg);assert r.status_code==201,r.text;cid=r.json()['cycle_id'];url=endpoint+'/'+cid
    assert c.post(endpoint,json=cfg).json()['cycle_id']==cid
    assert c.get(endpoint.replace('/factory/','/other/')).json()['items']==[]
    register=dict(bundle_id=payload['bundle_id'],replacement_reviews=payload['replacement_reviews'],confirm=True)
    assert c.post(url+'/bundles',json={**register,'confirm':False}).status_code==422
    old=c.post(url+'/bundles',json=register);assert old.status_code==200,old.text;old=old.json()
    assert c.post(url+'/bundles',json=register).json()==old
    assert cycles.work_once() is False
    # Separate cycle without a registered version: delayed worker cannot use a
    # version first registered after its scheduled cutoff. Pause it thereafter.
    late_due=due-timedelta(seconds=10);late_cfg={**cfg,'name':'late-input','first_run_at':late_due.isoformat()}
    late=c.post(endpoint,json=late_cfg).json()['cycle_id'];late_url=endpoint+'/'+late
    clock[0]=late_due+timedelta(seconds=1);assert c.post(late_url+'/bundles',json=register).status_code==200
    assert cycles.work_once();late_history=c.get(late_url+'/history').json();assert late_history['slots'][0]['status']=='blocked' and 'No reviewed input' in late_history['slots'][0]['error']
    assert c.post(late_url+'/state',json={'paused':True,'expected_revision':1,'confirm':True}).json()['paused']
    # Crash after enqueue: request binding survives, deterministic replay must not create another job.
    clock[0]=due;real=pf.PartitionForecasts.submit
    class Crash(BaseException):pass
    def crash(self,*a,**kw):real(self,*a,**kw);raise Crash()
    monkeypatch.setattr(pf.PartitionForecasts,'submit',crash)
    with pytest.raises(Crash):cycles.work_once()
    state=c.get(url+'/history').json();assert state['slots'][0]['status']=='dispatching' and len(queue.list('factory')['items'])==1
    first_job=queue.list('factory')['items'][0]['job_id'];monkeypatch.setattr(pf.PartitionForecasts,'submit',real)
    assert cycles.work_once();assert len(queue.list('factory')['items'])==1
    assert queue.work_once();st=queue.get('factory',first_job);assert st['status']=='succeeded',st
    m1=queue.manifest('factory',first_job);assert m1['rows']==120 and m1['feature_drift']['current_rows']==120
    assert m1['feature_drift']['reference_rows']==st_training(f,j)['membership']['train']
    # Create genuinely changed reviewed new version after first due. It is
    # eligible for the next slot but cannot alter the bound first request.
    second=tmp_path/'next2.csv';cols=list(FIELDS)
    with second.open('w',newline='') as stream:
        w=csv.DictWriter(stream,fieldnames=cols);w.writeheader()
        for i in range(first+120,first+240):
            row=stable_row(i);row.update(produced_units='',label_mature_at='',temperature_c=float(row['temperature_c'])+100);w.writerow(row)
    adapter=ScaleSource(second,'next2',cols,120,hash_file(second));original=f.platform._physical
    f.platform._physical=lambda pid,aid,ver:adapter._physical(pid,aid,ver) if aid=='next2' else original(pid,aid,ver)
    rr=c.post(root+'/partition-forecast-models/'+j+'/review-source',json={'asset_id':'next2','version_id':'v1','review_note':'Reviewed subsequent update with independent shifted measurements','confirm':True});assert rr.status_code==201,rr.text
    clock[0]=due+timedelta(seconds=1);b2=rr.json();r2=c.post(url+'/bundles',json={'bundle_id':b2['bundle_id'],'replacement_reviews':b2['replacement_reviews'],'confirm':True});assert r2.status_code==200,r2.text
    assert queue.get('factory',first_job)['request']['bundle_id']==payload['bundle_id']
    assert c.post(url+'/state',json={'paused':True,'expected_revision':1,'confirm':True}).json()['paused']
    assert c.post(url+'/state',json={'paused':False,'expected_revision':1,'confirm':True}).status_code==422
    clock[0]=due+timedelta(seconds=interval);assert cycles.work_once() is False
    assert c.post(url+'/state',json={'paused':False,'expected_revision':2,'confirm':True}).json()['revision']==3
    assert cycles.work_once();hist=c.get(url+'/history').json();second_job=hist['slots'][0]['job_id'];assert hist['slots'][0]['request']['bundle_id']==b2['bundle_id'];assert queue.work_once();st=queue.get('factory',second_job);assert st['status']=='succeeded',st
    m2=queue.manifest('factory',second_job);assert m2['rows']==120;assert 'psi' in m2['feature_drift']['items'][0]['flags'] and 'ks' in m2['feature_drift']['items'][0]['flags']
    # Monitor actuals registered at current wall clock and compare two slot windows.
    cutoff=clock[0]+timedelta(seconds=1);clock[0]=cutoff
    for jid,m,err in [(first_job,m1,1.),(second_job,m2,3.)]:
        rows=queue.query('factory',jid,0,200)['items'];r=c.post(root+'/partition-forecasts/'+jid+'/actuals',json={'manifest_sha256':m['manifest_sha256'],'evaluation_as_of':cutoff.isoformat(),'source_reference':'Independent synthetic observed outcome evidence','items':[{'sample_id':x['sample_id'],'actual':x['prediction']+err,'available_at':(START+timedelta(minutes=first+241)).isoformat()} for x in rows],'confirm':True});assert r.status_code==200,r.text
    req={'slot_from':due.isoformat(),'slot_through':(due+timedelta(seconds=interval)).isoformat(),'evaluation_as_of':cutoff.isoformat(),'target_before':(first_end+timedelta(seconds=interval)).isoformat(),'window_seconds':interval,'min_matched':20,'min_coverage':.8}
    r=c.post(url+'/monitor',json=req);assert r.status_code==200,r.text;r=r.json();assert r['all_slots_published'] and r['overall']['previous']['matched']==120 and r['overall']['recent']['matched']==120
    assert r['overall']['previous']['mae']==pytest.approx(1) and r['overall']['recent']['mae']==pytest.approx(3) and r['recommendation']=='review_retraining'
    assert r['monitor_sha256']==content_sha({k:v for k,v in r.items() if k!='monitor_sha256'})
    assert c.post(url+'/monitor',json=req).json()['monitor_sha256']==r['monitor_sha256']
    prior=(due+timedelta(seconds=interval)).isoformat();early=c.post(url+'/monitor',json={**req,'evaluation_as_of':prior});assert early.status_code==200,early.text;assert early.json()['overall']['recent']['matched']==0
    # Missing input at third slot: no implicit fallback/reopening. Incomplete cycle history blocks alert.
    clock[0]=due+timedelta(seconds=2*interval);assert cycles.work_once();last=c.get(url+'/history').json()['slots'][0];assert last['status']=='blocked' and last['job_id'] is None
    partial=c.post(url+'/monitor',json={**req,'slot_through':clock[0].isoformat(),'evaluation_as_of':clock[0].isoformat()}).json();assert partial['recommendation']=='insufficient_cycle_slots' and not partial['all_slots_published']
    single=c.post(root+'/partition-forecasts/'+second_job+'/monitor',json={k:v for k,v in req.items() if k not in ('slot_from','slot_through')}|{'manifest_sha256':m2['manifest_sha256']});assert single.status_code==200,single.text;assert single.json()['recommendation']=='review_data_drift'
    print('CYCLE_RECEIPT '+json.dumps({'slots':hist['slots'],'rows':[m1['rows'],m2['rows']],'feature_drift':m2['feature_drift'],'monitor':{k:r[k] for k in ('overall','recommendation','flagged_features','monitor_sha256')},'third_slot':last['status'],'incomplete':partial['recommendation']}))


def st_training(f,jid):
    from timepilot.data_foundation.partition_training import PartitionTraining
    return PartitionTraining(f).get('factory',jid)['development']


def test_release_contracts():
    root=Path(__file__).resolve().parents[1]
    for name,cls in [('forecast_cycle_request',fc.CycleRequest),('forecast_cycle_bundle',fc.CycleBundle),('forecast_cycle_state',fc.CycleState),('forecast_monitor_request',fm.MonitorRequest),('forecast_cycle_monitor_request',fm.CycleMonitorRequest)]:
        assert json.loads((root/'contracts'/'data_foundation'/(name+'.schema.json')).read_text())==cls.model_json_schema()
