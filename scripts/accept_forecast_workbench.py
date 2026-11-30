"""Independent CSV oracle for full-range trends and 5,000 business-key actuals."""
import argparse,csv,json,sys,tempfile,time,math
from collections import defaultdict
from datetime import datetime,timezone,timedelta
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'src'),str(ROOT/'tests'),str(ROOT/'scripts')]
import test_release_v04227 as fixtures
import generate_scale_data as scale_data
from timepilot.data_foundation import partition_forecasts as pf
from timepilot.data_foundation.forecast_workbench import BusinessActualBatch,business_actuals,trend

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--rows',type=int,default=100000);p.add_argument('--out',type=Path,required=True);a=p.parse_args();assert 5000<=a.rows<=1000000
    scale_data.START=fixtures.START=datetime(2024,1,1,tzinfo=timezone.utc)
    with tempfile.TemporaryDirectory(prefix='tp-workbench-') as tmp:
        start=time.monotonic();f,c,root,payload,j,first,path=fixtures.fixture(Path(tmp),n=a.rows);ready=time.monotonic()
        q=pf.PartitionForecasts(f);req=pf.ForecastRequest.model_validate({**payload,'partition_rows':10000});jid=q.submit('factory',req)['job_id'];assert q.work_once();state=q.get('factory',jid);assert state['status']=='succeeded',state;d=q.manifest('factory',jid);published=time.monotonic()
        folder=pf._root(f,'factory')/jid;counts=defaultdict(lambda:[0,0,0.,0.,0.,0.,0.,0.,0.]);items=[];i=0;step=a.rows//5000;cutoff=(fixtures.START+timedelta(minutes=first+a.rows+1000)).isoformat()
        for part in d['parts']:
            with (folder/f"{part['partition']:05}.csv").open(newline='') as fh:
                for r in csv.DictReader(fh):
                    period=pf._clock(r['target_at']).date().isoformat()[:7];v=counts[period];pred=float(r['prediction']);v[0]+=1;v[2]+=pred
                    if i%step==0 and len(items)<5000:
                        actual=pred+(i%7)-3;err=pred-actual;v[1]+=1;v[3]+=pred;v[4]+=actual;v[5]+=abs(err);v[6]+=err*err;v[7]+=abs(actual);v[8]+=err
                        items.append(dict(entity_id=r['entity_id'],target_at=r['target_at'],business_key=r['business_key'],actual=actual,available_at=cutoff))
                    i+=1
        assert i==a.rows and len(items)==5000;oracle_ready=time.monotonic()
        batch=BusinessActualBatch(manifest_sha256=d['manifest_sha256'],evaluation_as_of=cutoff,source_reference='Independent synthetic actual batch',items=items,confirm=True)
        pre=business_actuals(f,'factory',jid,batch,True);assert pre['ready'] and pre['matched_rows']==5000 and pre['writes_performed']==0;previewed=time.monotonic()
        res=business_actuals(f,'factory',jid,batch);assert res['inserted']==5000,res;written=time.monotonic()
        report=trend(f,'factory',jid,bucket='month');aggregated=time.monotonic();assert report['summary']['rows']==a.rows and report['summary']['matched']==5000 and len(report['items'])==len(counts)
        maxerr=0.;checks=0
        for row in report['items']:
            n,m,p,pp,ac,ae,se,den,bias=counts[row['period']];expected=dict(rows=n,matched=m,pending=n-m,mean_prediction=p/n,mean_paired_prediction=pp/m if m else None,mean_actual=ac/m if m else None,mae=ae/m if m else None,rmse=math.sqrt(se/m) if m else None,wape=ae/den if den else None,bias=bias/m if m else None)
            for k,x in expected.items():
                y=row[k];assert (y is None if x is None else math.isclose(x,y,rel_tol=1e-10,abs_tol=1e-10)),(k,x,y);checks+=1
                if x is not None:maxerr=max(maxerr,abs(x-y))
        result=dict(status='passed',synthetic=True,forecast_rows=a.rows,business_actual_rows=5000,periods=len(counts),numeric_checks=checks,max_absolute_error=maxerr,summary=report['summary'],timings_seconds=dict(training_source_review=ready-start,forecast_publish=published-ready,independent_csv_scan=oracle_ready-published,business_preview=previewed-oracle_ready,business_commit=written-previewed,full_range_trend=aggregated-written),scope='actual immutable prediction index and append-only business actuals, independently checked against full CSV scan; no native BI claim')
        a.out.write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result,indent=2),flush=True)
if __name__=='__main__':main()
