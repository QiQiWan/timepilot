"""Independent 100k multi-source partition oracle; signed synthetic CSV adapters.
Run with PYTHONPATH=src:scripts:tests; no real business accuracy claim.
"""
import argparse,csv,json,tempfile,time
from pathlib import Path
from unittest.mock import patch
from test_data_foundation_v0410 import Sources, fixture
from timepilot.data_foundation.partitioned_views import PartitionedViewInput,create,_root


def run(n,partition_rows):
    if n<100 or n%3:raise ValueError('rows must be a multiple of three >=100')
    add=Sources.add
    def expand(self,aid,rows,**kw):
        if aid=='orders':rows=[{**row,'order_id':f"{row['order_id']}_{i}"} for i in range(n//3) for row in rows]
        return add(self,aid,rows,**kw)
    with tempfile.TemporaryDirectory(prefix='tp-multisource-accept-') as folder:
        start=time.monotonic()
        with patch.object(Sources,'add',expand):f,_,_,spec=fixture.__wrapped__(Path(folder))
        ready=time.monotonic();d=create(f,'project-a',PartitionedViewInput(specification=spec,partition_rows=partition_rows));compiled=time.monotonic()
        root=_root(f,'project-a')/d['partitioned_view_id'];seen=0
        expected=[('100','1',1,[1]),('200','3',2,[1,2,3]),('300','0',3,[])]
        for p in d['partitions']:
            number=p['partition'];links=json.loads((root/f'{number:05}.json').read_text())
            with (root/f'{number:05}.csv').open(newline='') as file:
                rows=csv.DictReader(file)
                for i,r in enumerate(rows):
                    link=links[i];cap,rep,dim,events=expected[seen%3]
                    assert int(r['source_row'])==seen+1 and r['sample_id']==link['sample_id']
                    assert (r['rated_capacity'],r['repairs_last_week'])==(cap,rep)
                    assert r['feature_available_at']<=r['decision_at']
                    assert [x['source_row'] for x in link['source_rows'] if x['alias']=='devices']==[dim]
                    assert [x['source_row'] for x in link['source_rows'] if x['alias']=='maintenance']==events
                    assert [x['source_row'] for x in link['source_rows'] if x['alias']=='orders']==[seen+1]
                    seen+=1
                assert i+1==len(links)==p['row_count']
        assert seen==n==d['rows']
        assert d['issues']['future_event_excluded']==n//3
        return {'status':'passed','scope':'independent repeated three-decision synthetic oracle; dimension+event PIT and complete row lineage checked','rows':n,'partitions':len(d['partitions']),'excluded_late_events':n//3,'prepare_seconds':round(ready-start,3),'compile_and_verify_seconds':round(compiled-ready,3),'oracle_seconds':round(time.monotonic()-compiled,3),'manifest_sha256':d['manifest_sha256']}


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--rows',type=int,default=99999);p.add_argument('--partition-rows',type=int,default=5000);p.add_argument('--out',type=Path,required=True);a=p.parse_args();result=run(a.rows,a.partition_rows);a.out.write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result),flush=True)
