"""Reproducible bounded append-only snapshot scale acceptance."""
import argparse,csv,json,tempfile,time
from pathlib import Path
from prepare_incremental_csv import prepare,digest

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--rows',type=int,default=1_000_000);p.add_argument('--out',required=True,type=Path);args=p.parse_args()
    n=args.rows
    if not 100<=n<=1_000_000:raise ValueError('Use 100 to 1000000 output rows')
    base_n=n*3//4;replay=n//10
    with tempfile.TemporaryDirectory(prefix='tp-incremental-accept-') as t:
        root=Path(t);a=root/'base.csv';b=root/'delta.csv';start=time.monotonic()
        for path,lo,hi in [(a,0,base_n),(b,base_n-replay,n)]:
            with path.open('w',newline='',encoding='utf-8') as f:
                w=csv.writer(f);w.writerow(['entity_id','quantity','period']);w.writerows((f'{i:09}',i%103,'2025-01-01') for i in range(lo,hi))
        t1=time.monotonic();d=prepare(a,b,root/'snapshot',['entity_id','period'],digest(a),digest(b));t2=time.monotonic()
        with (root/'snapshot'/'data.csv').open(newline='',encoding='utf-8') as f:
            count=0
            for i,row in enumerate(csv.DictReader(f)):
                assert row=={'entity_id':f'{i:09}','quantity':str(i%103),'period':'2025-01-01'};count+=1
        assert count==d['output_rows']==n and d['inserted_rows']==n-base_n and d['identical_replays']==replay and digest(root/'snapshot'/'data.csv')==d['output_sha256']
        result={'status':'passed','synthetic':True,'receipt':d,'independently_verified_rows':count,'seconds':{'prepare_inputs':t1-start,'merge_and_verify_hashes':t2-t1,'independent_output_check':time.monotonic()-t2}}
        args.out.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8');print(json.dumps(result,indent=2))
if __name__=='__main__':main()
