"""Measured scale gates; deterministic synthetic data, no physical substitutes.

Each stage runs in a fresh process with bounded time and process-tree RSS
sampling. Source/semantic/standardization/physical and model-query checks are
separate; no stage claims million-row model fitting or production readiness.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import platform
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'scripts')]
SIZES = (20_000, 100_000, 1_000_000)
TIMEOUT = 300


def write_json(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.partial')
    temporary.write_text(json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False)+'\n', encoding='utf-8')
    temporary.replace(path)


def timed(fn):
    start = time.monotonic()
    result = fn()
    return dict(result, wall_seconds=round(time.monotonic()-start, 6))


def scale_fixture(path, count):
    from generate_scale_data import generate, verify
    generated = timed(lambda: generate(path, count))
    checked = timed(lambda: verify(path, count))
    return {'status':'passed','generation':generated,'verification':checked}


class ScaleSource:
    """Acceptance-only file catalog, never a native BI publication substitute."""
    def __init__(self, path, aid, columns, count, digest):
        self.path, self.aid, self.columns, self.count, self.digest = path, aid, columns, count, digest

    def _physical(self, pid, aid, version):
        from timepilot.data_foundation.service import hash_file
        if (pid,aid,version)!=('factory',self.aid,'v1'):
            raise KeyError('Unknown synthetic source')
        if hash_file(self.path)!=self.digest:
            raise ValueError('Synthetic source changed')
        return ({'asset_id':aid},{'version_id':version,'data_sha256':self.digest},
                {'row_count':self.count,'data_sha256':self.digest,'columns':[{'name':x} for x in self.columns]},self.path)


def semantic_stage(path, count):
    from generate_scale_data import FIELDS
    from accept_industrial_workflow_v0419 import ScopedCatalog
    from timepilot.data_foundation.service import DataFoundationService
    from timepilot.data_foundation.contracts import AssetSemantic, FieldRule, FoundationError
    from timepilot.data_foundation.task_views import read_verified_csv
    oracle=json.loads((path/f'ORACLE_{count}.json').read_text())
    source=path/oracle['dataset']; home=path/'semantic_home'; home.mkdir()
    service=DataFoundationService(ScopedCatalog(home), ScaleSource(source,'scale',list(FIELDS),count,oracle['sha256']))
    sem=AssetSemantic(asset_id='scale',version_id='v1',shapes=['panel'],grain='one minute decision row',
        fields=[FieldRule(source_column=n,status='confirmed',semantic_type='identifier' if n.endswith('_id') else 'time' if n.endswith('_at') else 'label' if n=='produced_units' else 'measurement',
          physical_type='float' if n in ('temperature_c','load_kw') else 'integer' if n=='produced_units' else 'string',nullable=False) for n in FIELDS],
        primary_key=['sample_id'],entity_key='device_id',entity_namespace='synthetic_device',event_time='decision_at',known_at='known_at',label_mature_at='label_mature_at',time_zone='UTC',availability='known_time',confirmed=True,review_note='Deterministic synthetic scale fixture')
    if count>1_000_000:
        try:service.register_semantic('factory',sem)
        except FoundationError as exc:
            assert '1,000,000 rows' in str(exc)
            return {'status':'blocked','reason':str(exc),'limit_rejection_verified':True}
        raise AssertionError('Above-limit semantic review was accepted')
    result=service.register_semantic('factory',sem)
    assert result['checked_rows']==count and result['source_sha256']==oracle['sha256']
    return {**result,'status':'passed','scope':'actual full semantic/key/clock audit; signed file catalog adapter'}


def taskview_stage(path,count):
    from generate_scale_data import FIELDS
    from timepilot.data_foundation.task_views import read_verified_csv
    from timepilot.data_foundation.contracts import FoundationError
    if count>20000:
        try:read_verified_csv(path/f'device_panel_{count}.csv',expected_columns=list(FIELDS),max_rows=20000)
        except FoundationError as exc:
            assert 'max_rows=20000' in str(exc)
            return {'status':'blocked','reason':str(exc),'limit_rejection_verified':True}
        raise AssertionError('Oversized TaskView was accepted')
    from accept_scale_taskview import check_scale_taskview
    return check_scale_taskview(path,count)


def scdc_stage(path,count):
    from accept_industrial_workflow_v0419 import ScopedCatalog
    from timepilot.data_foundation.service import DataFoundationService,hash_file
    from timepilot.enterprise_contract.catalog import get_template
    from timepilot.data_foundation.standardization import StandardizationPlan,_prepare
    from decimal import Decimal
    if count>1_000_000:
        return {'status':'blocked','reason':'Full SCDC audit cap 1000000; larger standardization not certified'}
    contract=get_template('material_price_observation');contract['status']='active'
    next(f for f in contract['fields'] if f['name']=='unit_price')['tax_basis']='tax_exclusive'
    contract['governance'].update(approval_status='approved',change_ticket='SYNTHETIC-ONLY',approvals=[dict(role=r,reviewer_id='synthetic-'+r,approved_at='2026-01-01T00:00:00Z',evidence_ref='synthetic-only') for r in ('business_owner','technical_owner')])
    names=[f['name'] for f in contract['fields']]
    original=path/'price.csv'; normalized=path/'price_standard.csv'
    start=datetime(2025,1,1,tzinfo=timezone.utc)
    def row(i):
        stamp=start+timedelta(minutes=i)
        return dict(source_record_id=f'P{i:07d}',source_system='SRM',material_id=f'{i%64:04d}',supplier_id=f'S{i%8:02d}',unit_price=f'{Decimal(100000+i%1001)/10000:.4f}',event_at=stamp.isoformat(),price_basis='quote',original_currency='CNY',original_price_uom='pc',tax_basis='tax_exclusive',published_at=(stamp+timedelta(minutes=2)).isoformat(),ingested_at=(stamp+timedelta(minutes=4)).isoformat())
    begin=time.monotonic()
    with original.open('w',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,fieldnames=names);w.writeheader();w.writerows(row(i) for i in range(count))
    gen_time=time.monotonic()-begin
    digest=hash_file(original);home=path/'standard_home';home.mkdir()
    service=DataFoundationService(ScopedCatalog(home),ScaleSource(original,'price',names,count,digest))
    plan=StandardizationPlan(asset_id='price',version_id='v1',contract=contract,column_map={n:n for n in names},source_units={'unit_price':'CNY/pc'},source_tax_basis={'unit_price':'tax_exclusive'},entity_key_hint='material_id',review_note='Synthetic contract only; not a business approval')
    begin=time.monotonic();receipt=_prepare(service,'factory',plan,normalized);elapsed=time.monotonic()-begin
    assert receipt['quality']['status']=='passed',receipt['quality']
    assert receipt['row_count']==count and receipt['output_sha256']==hash_file(normalized)
    n=0;total=Decimal(0)
    with normalized.open(newline='',encoding='utf-8') as f:
        reader=csv.DictReader(f);assert reader.fieldnames==names
        for i,actual in enumerate(reader):
            assert actual==row(i), f'Canonical SCDC row mismatch at {i+1}'
            n+=1;total+=Decimal(actual['unit_price'])
    assert n==count
    with service.catalog._db() as db:
        assert db.execute('SELECT COUNT(*) FROM df_standardization_runs').fetchone()[0]==0
    return {'status':'passed','scope':'actual SCDC full transform and quality rules; signed file catalog adapter, no native asset publication','rows':n,'source_sha256':digest,'output_sha256':receipt['output_sha256'],'price_sum':str(total),'input_bytes':original.stat().st_size,'output_bytes':normalized.stat().st_size,'generation_seconds':round(gen_time,6),'standardization_seconds':round(elapsed,6),'rules':receipt['quality']['executed_rules']}


def prediction_stage(path,count):
    from accept_prediction_scale_v0404 import rows_to_csv
    from timepilot.model_prediction_query import _csv_query,_filters,_duckdb_query
    from timepilot.data_foundation.service import hash_file
    target=path/'prediction.csv';begin=time.monotonic();written=rows_to_csv(target,count);write_time=time.monotonic()-begin
    query=_filters(model='forest',fold=2,month='2026-02',device='D2',min_abs_error=.2,offset=5,limit=100)
    # independent arithmetic oracle, generated from the stated business pattern,
    # not computed by the tested query or the writer's match counter.
    ids=[];n=0;tenths=0;sum2=0
    for i in range(count):
        if (i%3,(i//3)%3,(i//9)%3,(i//27)%4)==(1,1,1,2) and i%5>=2:
            if 5<=n<105:ids.append(i)
            n+=1;tenths+=i%5;sum2+=(i%5)**2
    assert n==written
    begin=time.monotonic();page,metrics,backend=_csv_query(target,query,deadline=time.monotonic()+60);query_time=time.monotonic()-begin
    assert [int(r['__tp_rowid']) for r in page]==ids and metrics['prediction_rows']==n
    assert (metrics['mae'] is None and metrics['rmse'] is None) if not n else (math.isclose(metrics['mae'],tenths/(10*n),abs_tol=1e-9) and math.isclose(metrics['rmse'],math.sqrt(sum2/(100*n)),abs_tol=1e-9))
    result={'status':'passed','scope':'verified source CSV query only; preconstructed synthetic prediction rows, no training','rows':count,'bytes':target.stat().st_size,'sha256':hash_file(target),'write_seconds':round(write_time,6),'query_seconds':round(query_time,6),'backend':backend,'returned_rows':len(page),'metrics':metrics,'page_ids':ids}
    try:import duckdb;import pyarrow  # noqa: F401
    except ImportError as exc:result['native_query']={'status':'blocked','reason':str(exc)};return result
    parquet=path/'predictions.parquet'
    with duckdb.connect(':memory:') as db:
        db.execute('SET threads=1');db.execute("SET memory_limit='256MB'")
        quoted=lambda x: "'"+str(x).replace("'","''")+"'"
        db.execute("COPY (SELECT * FROM read_csv_auto("+quoted(target)+",header=true)) TO "+quoted(parquet)+" (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 32768)")
    page2,metrics2,backend2=_duckdb_query(parquet,True,query)
    assert [int(r['__tp_rowid']) for r in page2]==ids and metrics2==metrics
    result['native_query']={'status':'passed','backend':backend2,'parquet_bytes':parquet.stat().st_size,'sha256':hash_file(parquet)}
    return result


def physical_stage(path,count):
    from physical_data_gate import run
    result=run(path/f'device_panel_{count}.csv','produced_units',require_bundle=False)
    assert result['csv_rows']==count
    return result


STAGES={'fixture':scale_fixture,'semantic':semantic_stage,'taskview':taskview_stage,'scdc':scdc_stage,'prediction_query':prediction_stage,'physical':physical_stage}


def child_stage(name,path,count,out):
    try:result=STAGES[name](path,count)
    except Exception as exc:result={'status':'failed','reason':type(exc).__name__+': '+str(exc)[:1500]}
    write_json(out,result)
    return 1 if result['status']=='failed' else 2 if result['status']=='blocked' else 0


def measure(name,path,count,timeout=TIMEOUT):
    import psutil
    output=path/(name+'.json');output.unlink(missing_ok=True)
    env={**os.environ,'OPENBLAS_NUM_THREADS':'1','OMP_NUM_THREADS':'1','MKL_NUM_THREADS':'1'}
    begin=time.monotonic();peak=0;samples=0;expired=False
    with (path/(name+'.log')).open('wb') as log:
        p=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'--child',name,'--work',str(path),'--rows',str(count),'--out',str(output)],env=env,stdout=log,stderr=subprocess.STDOUT)
        try:
            proc=psutil.Process(p.pid)
        except psutil.NoSuchProcess:
            proc=None
        try:
            while p.poll() is None:
                total=0
                try:tree=[proc,*proc.children(recursive=True)] if proc is not None else []
                except psutil.Error:tree=[]
                for item in tree:
                    try:total+=item.memory_info().rss
                    except psutil.Error:pass
                peak=max(peak,total);samples+=1
                if time.monotonic()-begin>timeout:
                    expired=True
                    for item in reversed(tree):
                        try:item.kill()
                        except psutil.Error:pass
                    break
                time.sleep(.05)
        finally:
            if p.poll() is None:p.kill()
            p.wait(timeout=10)
    if expired:result={'status':'failed','reason':'stage time limit exceeded'}
    elif output.is_file():
        result=json.loads(output.read_text())
        if p.returncode!={'passed':0,'blocked':2,'failed':1}.get(result.get('status'),-999):result={'status':'failed','reason':'stage receipt and exit status disagree'}
    else:result={'status':'failed','reason':'stage exited without receipt'}
    return {**result,'exit_code':p.returncode,'wall_seconds':round(time.monotonic()-begin,6),'peak_sampled_process_tree_rss_bytes':peak,'rss_samples':samples,'rss_sample_interval_seconds':.05,'stage_timeout_seconds':timeout,'work_directory_bytes':sum(f.stat().st_size for f in path.rglob('*') if f.is_file())}


def run(out,sizes=SIZES,timeout=TIMEOUT):
    from target_runtime_preflight import collect
    import psutil
    result={'schema_version':'tp-industrial-scale-gate-v1','provenance':'synthetic deterministic formulas; no real business accuracy claim','host':{'platform':platform.platform(),'python':platform.python_version(),'cpu_logical':os.cpu_count(),'ram_bytes':psutil.virtual_memory().total},'runtime':collect(),'workloads':[],'complete_scale_coverage':set(sizes)==set(SIZES),'status':'in_progress','limitations':['RSS is sampled process-tree RSS, not a hard allocation bound','source and native gates are distinct','no full model training at million-row scale','no cross-platform certification from one host']}
    write_json(out,result)
    with tempfile.TemporaryDirectory(prefix='tp-scale-') as folder:
        for n in sizes:
            path=Path(folder)/str(n);path.mkdir();record={'rows':n,'stages':{}};result['workloads'].append(record)
            for stage in STAGES:
                if stage in ('semantic','taskview','physical') and record['stages']['fixture']['status']!='passed':
                    receipt={'status':'blocked','reason':'Fixture verification failed'}
                else:receipt=measure(stage,path,n,timeout)
                record['stages'][stage]=receipt;write_json(out,result)
                print(f'{n} {stage}: {receipt["status"]} ({receipt.get("wall_seconds",0):.2f}s)',flush=True)
    statuses=[s['status'] for w in result['workloads'] for s in w['stages'].values()]
    nested=[s['native_query']['status'] for w in result['workloads'] for s in w['stages'].values() if 'native_query' in s]
    result['status']='failed' if 'failed' in statuses+nested else 'blocked' if 'blocked' in statuses+nested or result['runtime']['status']!='passed' or not result['complete_scale_coverage'] else 'passed'
    write_json(out,result);return result


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--out',type=Path,required=True);parser.add_argument('--sizes',type=int,nargs='+',default=SIZES);parser.add_argument('--timeout',type=int,default=TIMEOUT);parser.add_argument('--child',choices=STAGES);parser.add_argument('--work',type=Path);parser.add_argument('--rows',type=int)
    args=parser.parse_args()
    if args.child:
        if args.work is None or args.rows is None or not 100<=args.rows<=1_000_000:parser.error('child requires --work and --rows 100..1M')
        return child_stage(args.child,args.work,args.rows,args.out)
    if not 5<=args.timeout<=600 or not args.sizes or len(set(args.sizes))!=len(args.sizes) or any(not 100<=n<=1000000 for n in args.sizes):parser.error('invalid sizes or stage timeout')
    result=run(args.out,args.sizes,args.timeout);return {'passed':0,'blocked':2,'failed':1}[result['status']]

if __name__=='__main__':raise SystemExit(main())
