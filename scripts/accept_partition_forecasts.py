"""Run actual reviewed source to frozen forecast at scale with independent scalar replay."""
import argparse,csv,json,sys,tempfile,time
from pathlib import Path
import numpy as np
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'src'),str(ROOT/'tests'),str(ROOT/'scripts')]
import test_release_v04227 as fixtures
from test_release_v04227 import fixture
import generate_scale_data as scale_data
from datetime import datetime, timezone
from timepilot.data_foundation import partition_forecasts as pf,partition_model_results as pm
from timepilot.data_foundation.service import hash_file
from timepilot.data_foundation.forecast_monitoring import EDGES
from generate_scale_data import stable_row

def oracle(doc,i):
    row=stable_row(i);x=[float(row['temperature_c']),float(row['load_kw'])];m=doc['model']
    if m['kind']=='mean':return m['intercept']
    z=[(a-b)/s for a,b,s in zip(x,doc['train_mean_x'],doc['train_scale_x'])];z=[z[k] for k in m['indices']]
    if m['kind'] in ('ridge','sgd'):return sum(a*b for a,b in zip(z,m['coef_z']))+m['intercept']
    tree=m['tree'];node=0;z=np.asarray(z,dtype=np.float32)
    for _ in range(m['max_depth']+1):
        if tree['left'][node]<0:return tree['value'][node]
        node=tree['left'][node] if float(z[tree['feature'][node]])<=tree['threshold'][node] else tree['right'][node]
    raise AssertionError('Invalid tree')

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--rows',type=int,default=100000);p.add_argument('--out',type=Path,required=True);a=p.parse_args();assert 1<=a.rows<=1000000
    # Use historical synthetic clocks even at 1M rows; production clock is unchanged.
    scale_data.START=fixtures.START=datetime(2024,11,1,tzinfo=timezone.utc)
    with tempfile.TemporaryDirectory(prefix='tp-forecast-accept-') as t:
        start=time.monotonic();f,c,root,payload,j,first,path=fixture(Path(t),n=a.rows);ready=time.monotonic()
        q=pf.PartitionForecasts(f);req=pf.ForecastRequest.model_validate({**payload,'partition_rows':10000});preview=q.preflight('factory',req);checked=time.monotonic();assert preview['selected_rows']==a.rows
        jid=q.submit('factory',req)['job_id'];assert q.work_once();state=q.get('factory',jid);assert state['status']=='succeeded',state;d=q.manifest('factory',jid);published=time.monotonic()
        doc=json.loads(pm.download(f,'factory',j,'model'));count=0;max_error=0.;folder=pf._root(f,'factory')/jid;files=0
        drift=d['feature_drift'];assert drift['current_rows']==a.rows
        mean=np.asarray(doc['train_mean_x']);scale=np.asarray(doc['train_scale_x']);bins=[-np.inf,*EDGES,np.inf];forecast_hist=np.zeros((2,8),dtype=np.int64)
        train=[]
        for i in range(21000):
            row=stable_row(i)
            if pf._clock(row['decision_at'])<pf._clock(doc['train_before']) and pf._clock(row['label_mature_at'])<=pf._clock(doc['train_before']):train.append([float(row['temperature_c']),float(row['load_kw'])])
        assert len(train)==drift['reference_rows'];z=(np.asarray(train)-mean)/scale
        for j1,item in enumerate(drift['items']):assert item['reference_counts']==[*np.histogram(z[:,j1],bins=bins)[0].tolist(),0]
        for part in d['parts']:
            path=folder/f"{part['partition']:05}.csv";links=folder/f"{part['partition']:05}.json";assert hash_file(path)==part['sha256'] and hash_file(links)==part['lineage_sha256'];files+=path.stat().st_size+links.stat().st_size
            lineage=json.loads(links.read_text());current=[]
            with path.open(newline='') as stream:
                for r,l in zip(csv.DictReader(stream),lineage,strict=True):
                    expected=stable_row(first+count);assert r['business_key']==expected['sample_id'] and r['entity_id']==expected['device_id'] and r['sample_id']==l['sample_id'];assert r['source_row']==str(count+1)
                    assert pf._clock(r['decision_at'])==pf._clock(expected['decision_at']) and pf._clock(r['target_at'])==pf._clock(r['decision_at']);assert pf._clock(r['feature_available_at'])<=pf._clock(r['decision_at'])
                    current.append([float(expected['temperature_c']),float(expected['load_kw'])]);max_error=max(max_error,abs(float(r['prediction'])-oracle(doc,first+count)));count+=1
            z=(np.asarray(current)-mean)/scale
            for j1 in range(2):forecast_hist[j1]+=np.histogram(z[:,j1],bins=bins)[0]
        assert count==a.rows and max_error<1e-9
        for j1,item in enumerate(drift['items']):assert item['current_counts']==[*forecast_hist[j1].tolist(),0]
        result={'status':'passed','synthetic':True,'synthetic_start':fixtures.START.isoformat(),'training_source_rows':21000,'forecast_source_rows':a.rows,'forecast_rows':count,'parts':len(d['parts']),'model_kind':doc['model']['kind'],'max_absolute_prediction_error':max_error,'asset_data_and_lineage_bytes':files,'index_bytes':(folder/'index.sqlite').stat().st_size,'drift_exact_counts_verified':True,'feature_drift':drift,'timings_seconds':{'training_and_source_review':ready-start,'read_only_preflight':checked-ready,'worker_and_manifest_validation':published-checked,'independent_scalar_and_lineage_verification':time.monotonic()-published},'scope':'synthetic signed file catalog; no native BI or live business claims'}
        a.out.write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result,indent=2),flush=True)
if __name__=='__main__':main()
