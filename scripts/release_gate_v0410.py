"""Signed v0.41.0 Data Foundation source gate. No network or dependency installation.

Previous source release gate remains authoritative for legacy model tasks.
This gate adds real project/CSV/SQLite/PIT/API tests and deterministic fixtures.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime,timezone
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--out',default='reports/v0410/source_receipt.json')
    ap.add_argument('--skip-legacy',action='store_true',help='Only for focused development; not full source release')
    args=ap.parse_args()
    out=Path(args.out)
    if not out.is_absolute():out=ROOT/out
    out.parent.mkdir(parents=True,exist_ok=True)
    result={'version':'0.41.0','timestamp_utc':datetime.now(timezone.utc).isoformat(),
            'source_only':True,'stages':[], 'status':'in_progress'}
    def save():
        path=out.with_suffix(out.suffix+'.partial')
        path.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        os.replace(path,out)
    def run(name,cmd,timeout=90):
        began=time.monotonic()
        try:
            completed=subprocess.run(cmd,cwd=ROOT,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                                     timeout=timeout,check=False)
            tail=completed.stdout[-6000:].decode('utf-8','replace')
            status='passed' if completed.returncode==0 else 'failed'
            result['stages'].append({'name':name,'status':status,'exit_code':completed.returncode,
                                     'seconds':round(time.monotonic()-began,3),'tail':tail})
        except subprocess.TimeoutExpired as e:
            result['stages'].append({'name':name,'status':'blocked','reason':'timeout',
                 'seconds':round(time.monotonic()-began,3)})
            status='blocked'
        save()
        print(f'[v0.41.0] {name}: {status}',flush=True)
        return status=='passed'
    save()
    okay=run('strict_source_integrity',[sys.executable,'scripts/verify_installation.py','--source-only','--strict-extra'],60)
    if okay:
        okay=run('data_foundation_pit_sqlite_real_import_api_and_negative_cases',
            [sys.executable,'-m','pytest','-q','tests/test_data_foundation_v0410.py',
             'tests/test_generic_data_workflow_v016.py','tests/test_model_task_contract_v0390.py'],180)
    if okay:
        okay=run('deterministic_multi_shape_synthetic_data',
            [sys.executable,'scripts/generate_data_foundation_cases_v0410.py',
             '--out',str(out.parent/'synthetic')],30)
    if okay and not args.skip_legacy:
        okay=run('historical_model_and_frontend_source_regression',
            [sys.executable,'scripts/release_gate_v0406.py','--mode','source',
             '--out',str(out.parent/'legacy_source.json')],1500)
    elif args.skip_legacy:
        result['scope_warning']='Legacy model/frontend suite not run; no full-source PASS claim'
    result['status']='passed' if okay and not args.skip_legacy else 'partial' if okay else 'blocked' if any(
        stage['status']=='blocked' for stage in result['stages']) else 'failed'
    save()
    return 0 if result['status']=='passed' else 2 if result['status']=='partial' else 1

if __name__=='__main__':
    raise SystemExit(main())
