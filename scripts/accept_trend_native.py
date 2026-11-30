"""Actual HTTP trend -> Arrow parity, with no CSV or fake native fallback."""
from __future__ import annotations
import argparse,json,sys,tempfile
from datetime import timedelta
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'src'),str(ROOT/'tests'),str(ROOT/'scripts')]

def run():
    from test_release_v04227 import fixture
    from generate_scale_data import START
    from timepilot.data_foundation.partition_forecasts import PartitionForecasts,ForecastRequest
    with tempfile.TemporaryDirectory(prefix='tp-native-trend-') as tmp:
        f,c,base,payload,_,first,_=fixture(Path(tmp),n=401)
        q=PartitionForecasts(f);jid=q.submit('factory',ForecastRequest.model_validate(payload))['job_id'];assert q.work_once()
        manifest=q.manifest('factory',jid);url=base+'/partition-forecasts/'+jid
        samples=q.query('factory',jid)['items'][:3];cutoff=(START+timedelta(minutes=first+1000)).isoformat()
        actuals={'manifest_sha256':manifest['manifest_sha256'],'evaluation_as_of':cutoff,'source_reference':'Native trend fixture','items':[{'entity_id':r['entity_id'],'target_at':r['target_at'],'actual':r['prediction']+i+1,'available_at':cutoff} for i,r in enumerate(samples)],'confirm':True}
        actual=c.post(url+'/business-actuals',json=actuals);assert actual.status_code==200,actual.text
        receipt={'scope':'actual signed prediction asset + HTTP routes; synthetic catalog adapter; real Arrow only','status':'passed','rows':401,'matched':3,'checks':[]}
        for aggregation in ('mean','sum'):
            params={'axis':'target','bucket':'day','aggregation':aggregation};r=c.get(url+'/trend',params=params);assert r.status_code==200,r.text;t=r.json();assert t['summary']['rows']==401 and t['summary']['matched']==3
            bad=c.get(url+'/trend/arrow',params={**params,'expected_sha256':'0'*64});assert bad.status_code==409,bad.text
            arrow=c.get(url+'/trend/arrow',params={**params,'expected_sha256':t['trend_sha256']})
            if arrow.status_code==422 and 'Native result publication/query blocked' in arrow.text:
                receipt['status']='blocked';receipt['checks'].append({'aggregation':aggregation,'trend_status':'passed','native_status':'blocked','reason':arrow.json()['detail']});continue
            assert arrow.status_code==200,arrow.text
            import pyarrow as pa
            table=pa.ipc.open_stream(arrow.content).read_all();assert table.to_pylist()==t['items'];assert table.schema.field('period')==pa.field('period',pa.string(),nullable=False)
            for k in ('rows','matched','pending'):assert table.schema.field(k).type==pa.int64()
            for k in ('mean_prediction','mean_actual','mae','wape'):assert table.schema.field(k).type==pa.float64()
            assert arrow.headers['X-Trend-SHA256']==t['trend_sha256'];receipt['checks'].append({'aggregation':aggregation,'trend_status':'passed','native_status':'passed','buckets':table.num_rows,'schema':str(table.schema)})
        return receipt

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--out',type=Path,required=True);a=p.parse_args()
    try:r=run()
    except Exception as exc:r={'status':'failed','reason':type(exc).__name__+': '+str(exc)[:800]}
    a.out.parent.mkdir(parents=True,exist_ok=True);a.out.write_text(json.dumps(r,ensure_ascii=False,indent=2)+'\n');print(json.dumps(r,ensure_ascii=False));return {'passed':0,'blocked':2,'failed':1}[r['status']]
if __name__=='__main__':raise SystemExit(main())
