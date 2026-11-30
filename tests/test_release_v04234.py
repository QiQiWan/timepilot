"""Release reliability: actual SIGKILL, persisted queue pressure and revision clocks."""
import csv, json, os, signal, multiprocessing as mp
from datetime import datetime,timedelta,timezone
from pathlib import Path
import pytest
from test_release_v04227 import fixture
from generate_scale_data import START, FIELDS, stable_row
from accept_industrial_scale import ScaleSource
from timepilot.data_foundation import forecast_cycles as fc, partition_forecasts as pf, forecast_monitoring as fm, actual_revisions as ar
from timepilot.data_foundation.contracts import content_sha
from timepilot.data_foundation.service import hash_file
from prepare_revision_csv import prepare,row_sha,digest


def _kill_test(target):
    if 'fork' not in mp.get_all_start_methods() or not hasattr(signal,'SIGKILL'):
        pytest.skip('Real SIGKILL acceptance requires a POSIX fork host')
    p=mp.get_context('fork').Process(target=target);p.start();p.join(60)
    if p.is_alive():p.kill();p.join();pytest.fail('Child did not reach committed interruption point')
    assert p.exitcode==-signal.SIGKILL


def test_cycle_backlog_real_process_recovery(tmp_path,monkeypatch):
    f,c,root,payload,j,first,path=fixture(tmp_path,n=360)
    queue=pf.PartitionForecasts(f);cycles=fc.ForecastCycles(f)
    now=datetime.now(timezone.utc).replace(microsecond=0)+timedelta(seconds=1);clock=[now]
    for m in (fc,pf,fm,ar):monkeypatch.setattr(m,'utcnow',lambda:clock[0].isoformat())
    due=now+timedelta(minutes=1);interval=7200;lag=int((due-(START+timedelta(minutes=first+120))).total_seconds())
    endpoint=root+'/forecast-cycles';cfg=dict(name='backlog-recovery',model_job_id=j,model_sha256=payload['model_sha256'],first_run_at=due.isoformat(),interval_seconds=interval,data_lag_seconds=lag,partition_rows=100,min_rows_per_slot=120,confirm=True)
    r=c.post(endpoint,json=cfg);assert r.status_code==201,r.text;cid=r.json()['cycle_id'];url=endpoint+'/'+cid
    reg=dict(bundle_id=payload['bundle_id'],replacement_reviews=payload['replacement_reviews'],confirm=True)
    assert c.post(url+'/bundles',json=reg).status_code==200
    ids=[]
    for i in range(20):
        rq=pf.ForecastRequest.model_validate({**payload,'run_at':(due+timedelta(days=30,seconds=i)).isoformat()})
        ids.append(queue.submit('factory',rq)['job_id'])
    clock[0]=due;assert not cycles.work_once();h=c.get(url+'/history').json();bound=h['slots'][0];assert bound['status']=='dispatching' and bound['job_id'] is None
    assert 'capacity' in bound['error'] and bound['request']['as_of']==due.isoformat()
    status=c.get(root+'/forecast-runtime-status').json();assert status['active_due_slots']==1 and status['forecast_jobs']['queued']==20 and status['cycles'][0]['waiting_for_capacity']
    assert not cycles.work_once()
    later=tmp_path/'later.csv'
    with later.open('w',newline='') as stream:
        w=csv.DictWriter(stream,fieldnames=FIELDS);w.writeheader()
        for i in range(first,first+360):
            row=stable_row(i);row.update(produced_units='',label_mature_at='',temperature_c=float(row['temperature_c'])+5);w.writerow(row)
    adapter=ScaleSource(later,'later',list(FIELDS),360,hash_file(later));old=f.platform._physical
    f.platform._physical=lambda pid,aid,ver:adapter._physical(pid,aid,ver) if aid=='later' else old(pid,aid,ver)
    rr=c.post(root+'/partition-forecast-models/'+j+'/review-source',json={'asset_id':'later','version_id':'v1','review_note':'New version after first scheduled cutoff','confirm':True});assert rr.status_code==201,rr.text
    clock[0]=due+timedelta(seconds=1);reg2=rr.json()
    assert c.post(url+'/bundles',json={'bundle_id':reg2['bundle_id'],'replacement_reviews':reg2['replacement_reviews'],'confirm':True}).status_code==200
    clock[0]=due+timedelta(seconds=interval*2)
    for jid in ids:queue.cancel('factory',jid)
    assert c.get(root+'/forecast-runtime-status').json()['active_due_slots']==3
    def after_enqueue():
        real=pf.PartitionForecasts.submit
        def wrapped(self,*a,**kw):real(self,*a,**kw);os.kill(os.getpid(),signal.SIGKILL)
        pf.PartitionForecasts.submit=wrapped;fc.ForecastCycles(f).work_once()
    _kill_test(after_enqueue)
    state=c.get(url+'/history').json()['slots'][0];assert state['status']=='dispatching' and state['request']==bound['request']
    expected=content_sha({'project':'factory','owner':'local','request':content_sha(bound['request'])})
    assert queue.get('factory',expected)['status']=='queued'
    assert cycles.work_once();state=c.get(url+'/history').json()['slots'][0];assert state['job_id']==expected and state['status']=='dispatched'
    assert cycles.work_once() and cycles.work_once() and not cycles.work_once()
    slots=list(reversed(c.get(url+'/history').json()['slots']));assert len(slots)==3
    assert [s['request']['bundle_id'] for s in slots]==[payload['bundle_id'],reg2['bundle_id'],reg2['bundle_id']]
    assert len({s['job_id'] for s in slots})==3 and [s['request']['as_of'] for s in slots]==[(due+timedelta(seconds=i*interval)).isoformat() for i in range(3)]
    def after_publish():
        real=pf._compile
        def wrapped(*a,**kw):real(*a,**kw);os.kill(os.getpid(),signal.SIGKILL)
        pf._compile=wrapped;pf.PartitionForecasts(f).work_once()
    _kill_test(after_publish)
    assert queue.get('factory',expected)['status']=='running'
    dest=pf._root(f,'factory')/expected;published=(dest/'manifest.json').read_bytes()
    hidden=path.with_suffix('.held');path.rename(hidden)
    try:assert queue.work_once();assert queue.get('factory',expected)['status']=='succeeded';assert (dest/'manifest.json').read_bytes()==published
    finally:hidden.rename(path)
    assert queue.work_once() and queue.work_once() and not queue.work_once()
    manifests=[queue.manifest('factory',s['job_id']) for s in slots]
    assert [m['rows'] for m in manifests]==[120,120,120]
    assert queue.get('factory',expected)['attempts']==2
    assert c.get(root+'/forecast-runtime-status').json()['active_due_slots']==0
    assert not list(dest.parent.glob('.staging-*'))
    print('RECOVERY_RECEIPT '+json.dumps({'real_sigkill_points':['after_enqueue','after_publish'],'queue_capacity':20,'overdue_slots':3,'rows':[m['rows'] for m in manifests],'first_attempts':2,'published_bytes_unchanged':True,'original_cutoffs_preserved':True,'source_versions':[s['request']['bundle_id'] for s in slots]},ensure_ascii=False),flush=True)


def test_actual_revision_asof_http(tmp_path,monkeypatch):
    f,c,root,payload,j,first,path=fixture(tmp_path,n=120)
    queue=pf.PartitionForecasts(f);r=c.post(root+'/partition-forecasts',json=payload);assert r.status_code==202,r.text
    jid=r.json()['job_id'];assert queue.work_once();d=queue.manifest('factory',jid);url=root+'/partition-forecasts/'+jid
    rows=queue.query('factory',jid,0,200)['items'];row=rows[0];sid=row['sample_id'];prediction=row['prediction']
    now=pf._clock(pf.utcnow())+timedelta(seconds=1);clock=[now]
    for m in (pf,fm,ar):monkeypatch.setattr(m,'utcnow',lambda:clock[0].isoformat())
    a=dict(manifest_sha256=d['manifest_sha256'],evaluation_as_of=now.isoformat(),source_reference='Original outcome receipt',items=[dict(sample_id=sid,actual=prediction+2,available_at=(now-timedelta(seconds=1)).isoformat())],confirm=True)
    assert c.post(url+'/actuals',json=a).status_code==200
    before=c.get(url+'/actuals/'+sid+'/history').json();assert before['revision']==0 and before['current']['actual']==pytest.approx(prediction+2)
    from timepilot.data_foundation.forecast_comparison import _actuals
    cutoff=now.isoformat();end=pf._clock(rows[-1]['target_at'])+timedelta(minutes=1)
    mon={'manifest_sha256':d['manifest_sha256'],'evaluation_as_of':cutoff,'target_before':end.isoformat(),'window_seconds':7200,'min_matched':20,'min_coverage':.8}
    report=c.post(url+'/monitor',json=mon);assert report.status_code==200,report.text;original=report.json();assert original['overall']['recent']['mae']==pytest.approx(2)
    clock[0]+=timedelta(seconds=10)
    revise=dict(manifest_sha256=d['manifest_sha256'],sample_id=sid,expected_record_sha256=before['current_sha256'],actual=prediction+6,available_at=(clock[0]-timedelta(seconds=1)).isoformat(),evaluation_as_of=clock[0].isoformat(),source_reference='Corrected outcome receipt',reason='Correct supplier invoice after reconciliation',confirm=True)
    ep=url+'/actual-revisions';assert c.post(ep,json={**revise,'confirm':False}).status_code==422
    assert c.post(ep,json={**revise,'available_at':a['items'][0]['available_at']}).status_code==422
    rr=c.post(ep,json=revise);assert rr.status_code==200,rr.text;doc=rr.json();assert doc['revision']==1
    assert c.post(ep,json=revise).json()==doc
    assert c.post(ep,json={**revise,'reason':'Concurrent stale correction request'}).status_code==422
    assert c.get(url+'/query').json()['monitoring']['mae']==pytest.approx(6)
    assert c.post(url+'/monitor',json=mon).json()==original
    recent=c.post(url+'/monitor',json={**mon,'evaluation_as_of':clock[0].isoformat()}).json();assert recent['overall']['recent']['mae']==pytest.approx(6)
    h=c.get(url+'/actuals/'+sid+'/history').json();assert h['revision']==1 and h['history'][0]['before']==before['current']
    with f.catalog._db() as db:
        old=_actuals(db,jid,[row],pf._clock(cutoff));new=_actuals(db,jid,[row],clock[0]);assert old[sid][0]==pytest.approx(prediction+2) and new[sid][0]==pytest.approx(prediction+6) and new[sid][3]==old[sid][1]
    assert c.get((url+'/actuals/'+sid+'/history').replace('/factory/','/other/')).status_code==404
    assert c.get(url+'/manifest').json()==d
    clock[0]+=timedelta(seconds=10)
    q={**revise,'expected_record_sha256':h['current_sha256'],'actual':prediction+8,'available_at':clock[0].isoformat(),'evaluation_as_of':clock[0].isoformat()}
    with f.catalog._db() as db:db.execute("CREATE TRIGGER fail_actual_update BEFORE UPDATE ON df_forecast_actuals BEGIN SELECT RAISE(ABORT,'synthetic commit interruption'); END")
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):ar.revise(queue,'factory',jid,ar.ActualRevision.model_validate(q))
    with f.catalog._db() as db:db.execute('DROP TRIGGER fail_actual_update')
    assert c.get(url+'/actuals/'+sid+'/history').json()==h
    assert c.post(ep,json=q).status_code==200
    assert c.post(url+'/monitor',json=mon).json()==original
    with f.catalog._db() as db:db.execute('UPDATE df_actual_revisions SET digest=? WHERE job_id=? AND sample_id=? AND revision=1',('0'*64,jid,sid))
    assert c.get(url+'/actuals/'+sid+'/history').status_code==422
    assert c.post(url+'/monitor',json=mon).status_code==422
    print('REVISION_RECEIPT '+json.dumps({'prediction_unchanged':True,'old_mae':original['overall']['recent']['mae'],'revised_mae':recent['overall']['recent']['mae'],'old_monitor_digest_preserved':True,'transaction_rollback':True,'revision_count':2},ensure_ascii=False),flush=True)


def test_revision_snapshot(tmp_path):
    base=tmp_path/'base.csv';patch=tmp_path/'patch.jsonl';out=tmp_path/'version'
    base.write_text('id,event,revision_known_at,price\n0001,2025-01-01T00:00:00Z,2025-01-01T01:00:00Z,10\n0002,2025-01-01T00:00:00Z,2025-01-01T01:00:00Z,20\n')
    rows=list(csv.DictReader(base.open()));fields=list(rows[0]);d={'key':{'id':'0001'},'expected_row_sha256':row_sha(rows[0],fields),'changes':{'price':'12'},'known_at':'2025-01-02T00:00:00Z','reason':'Corrected historical price invoice'}
    patch.write_text(json.dumps(d)+'\n');sha=digest(base);receipt=prepare(base,patch,out,['id'],'revision_known_at','event',sha,digest(patch),['price']);assert receipt['rows']==2 and receipt['revised_rows']==1
    actual=list(csv.DictReader((out/'data.csv').open()));assert actual[0]=={**rows[0],'price':'12','revision_known_at':'2025-01-02T00:00:00+00:00'} and actual[1]==rows[1]
    assert digest(base)==sha and digest(out/'revisions.jsonl')==receipt['ledger_sha256'] and digest(out/'data.csv')==receipt['output_sha256']
    ledger=json.loads((out/'revisions.jsonl').read_text());assert ledger['before']==rows[0] and ledger['after']==actual[0]
    for updates,match in [({'expected_row_sha256':'0'*64},'Stale'),({'known_at':'2024-01-01T00:00:00Z'},'clock'),({'known_at':'2999-01-01T00:00:00Z'},'Future'),({'changes':{'id':'9'}},'business key'),({'changes':{'unreviewed_field':'9'}},'undeclared'),({'changes':{'price':'10'}},'no data values'),({'key':{'id':'9999'}},'not found')]:
        patch.write_text(json.dumps({**d,**updates})+'\n');bad=tmp_path/'bad'
        with pytest.raises(ValueError,match=match):prepare(base,patch,bad,['id'],'revision_known_at','event',sha,digest(patch),['price'])
        assert not bad.exists() and digest(base)==sha
    from types import SimpleNamespace
    from timepilot.data_foundation.temporal import available_at,parse_time
    sem=SimpleNamespace(availability='known_time',known_at='event',availability_clock='source_published',revision_known_at='revision_known_at',time_zone='UTC')
    decision=parse_time('2025-01-01T12:00:00Z',None,name='decision')
    assert available_at(rows[0],semantic=sem,decision=decision,row_id='old') and not available_at(actual[0],semantic=sem,decision=decision,row_id='new')
    assert available_at(actual[0],semantic=sem,decision=parse_time('2025-01-02T00:00:00Z',None,name='decision'),row_id='new')
    patch.write_text(json.dumps(d)+'\n');bad_base=tmp_path/'blank.csv';bad_base.write_text(base.read_text().replace('2025-01-01T01:00:00Z',''))
    with pytest.raises(ValueError):prepare(bad_base,patch,tmp_path/'blank_out',['id'],'revision_known_at','event',digest(bad_base),digest(patch),['price'])
    assert not (tmp_path/'blank_out').exists()
    print('SNAPSHOT_RECEIPT '+json.dumps(receipt),flush=True)


def test_schema():
    assert json.loads((Path(__file__).resolve().parents[1]/'contracts/data_foundation/forecast_actual_revision.schema.json').read_text())==ar.ActualRevision.model_json_schema()


def test_revision_snapshot_scale(tmp_path):
    import time
    n=100_000; edits=set(range(0,n,100));base=tmp_path/'large.csv';patch=tmp_path/'edits.jsonl';out=tmp_path/'revised'
    fields=['id','event','revision_known_at','price'];old_clock='2025-01-01T01:00:00Z';new_clock='2025-01-02T00:00:00Z'
    with base.open('w',newline='') as f,patch.open('w') as p:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader()
        for i in range(n):
            row=dict(id=f'{i:06d}',event='2025-01-01T00:00:00Z',revision_known_at=old_clock,price=str(i%997));w.writerow(row)
            if i in edits:p.write(json.dumps(dict(key={'id':row['id']},expected_row_sha256=row_sha(row,fields),changes={'price':str(i%997+1000)},known_at=new_clock,reason='Corrected historical source record'))+'\n')
    start=time.perf_counter();sha=digest(base);r=prepare(base,patch,out,['id'],'revision_known_at','event',sha,digest(patch),['price']);elapsed=time.perf_counter()-start
    assert r['rows']==n and r['revised_rows']==len(edits) and digest(base)==sha
    start=time.perf_counter();count=0
    with (out/'data.csv').open(newline='') as f:
        for i,row in enumerate(csv.DictReader(f)):
            assert row['id']==f'{i:06d}' and row['event']=='2025-01-01T00:00:00Z'
            assert row['price']==str(i%997+(1000 if i in edits else 0)) and row['revision_known_at']==('2025-01-02T00:00:00+00:00' if i in edits else old_clock)
            count+=1
    assert count==n
    with (out/'revisions.jsonl').open() as f:
        ledger=[json.loads(line) for line in f]
    assert [int(d['key']['id']) for d in ledger]==sorted(edits)
    for d in ledger:assert d['before_sha256']==row_sha(d['before'],fields) and d['after_sha256']==row_sha(d['after'],fields)
    print('SCALE_RECEIPT '+json.dumps({'rows':n,'corrections':len(edits),'revision_seconds':elapsed,'independent_check_seconds':time.perf_counter()-start,'all_rows_verified':count,'source_unchanged':True}),flush=True)
