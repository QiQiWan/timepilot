"""Reproduce a deterministic read-only SQLite capture and incremental snapshot."""
import argparse
import csv
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from prepare_source_snapshot import capture,digest,MAX_ROWS


def acceptance(initial=80_000,total=100_000):
    if not 1<=initial<total<=MAX_ROWS:
        raise ValueError('Require 1 <= initial < total <= capture row budget')
    with TemporaryDirectory(prefix='timepilot-source-acceptance-') as directory:
        p=Path(directory);source=p/'source.sqlite';t=perf_counter()
        with sqlite3.connect(source) as db:
            db.execute('CREATE TABLE observations(seq INTEGER PRIMARY KEY, code TEXT, val INTEGER)')
            db.executemany('INSERT INTO observations VALUES(?,?,?)',((i,f'{i:08}',i%211) for i in range(1,initial+1)))
        cfg={'kind':'sqlite','path':str(source),'table':'observations','cursor_field':'seq','initial_cursor':0,'columns':{'seq':'seq','entity_id':'code','value':'val'},'primary_key':['entity_id']}
        setup=perf_counter()-t;t=perf_counter();sha=digest(source);one=capture(cfg,p/'one')
        if digest(source)!=sha or one['output_rows']!=initial:raise AssertionError('Initial capture changed source or row count')
        first=perf_counter()-t
        with sqlite3.connect(source) as db:
            db.executemany('INSERT INTO observations VALUES(?,?,?)',((i,f'{i:08}',i%211) for i in range(initial+1,total+1)))
        t=perf_counter();sha=digest(source);two=capture(cfg,p/'two',previous=p/'one',previous_sha256=one['connector_receipt_sha256'])
        if digest(source)!=sha or two['output_rows']!=total or two['rows_received']!=total-initial:raise AssertionError('Incremental capture changed source or row count')
        second=perf_counter()-t;t=perf_counter();n=0
        with (p/'two'/'data.csv').open(newline='',encoding='utf-8') as f:
            for n,r in enumerate(csv.DictReader(f),1):
                if r!={'seq':str(n),'entity_id':f'{n:08}','value':str(n%211)}:raise AssertionError(f'Independent row verification failed at {n}')
        if n!=total:raise AssertionError('Independent row count mismatch')
        return {'scope':'deterministic read-only SQLite source capture and independent exact row verification','initial_rows':initial,'delta_rows':total-initial,'output_rows':n,'watermark':two['state']['cursor'],'unchanged_source_digest':True,'seconds':{'setup':setup,'first_capture':first,'incremental_capture':second,'independent_verification':perf_counter()-t},'receipts':[one,two]}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--initial',type=int,default=80_000);p.add_argument('--rows',type=int,default=100_000);p.add_argument('--out',type=Path);q=p.parse_args()
    result=acceptance(q.initial,q.rows);raw=json.dumps(result,ensure_ascii=False,indent=2)+'\n'
    if q.out:q.out.write_text(raw,encoding='utf-8')
    print(raw,end='')


if __name__=='__main__':main()
