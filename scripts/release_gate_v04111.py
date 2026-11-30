#!/usr/bin/env python3
"""Reproducible, honest SOURCE-LEVEL enterprise-contract release gate.

External protocol repository is optional; full native/OS gates remain blocked.
"""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from release_integrity import check_tree


def run(argv, cwd, env=None, timeout=180):
    try:
        done=subprocess.run(argv,cwd=cwd,env=env,stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT,timeout=timeout,text=True)
        return {'status':'passed' if done.returncode==0 else 'failed',
                'returncode':done.returncode,'tail':done.stdout[-2500:]}
    except (OSError,subprocess.TimeoutExpired) as exc:
        return {'status':'blocked','reason':str(exc)[:500]}


def main():
    cli=argparse.ArgumentParser()
    cli.add_argument('--out',default='reports/enterprise_release/receipt.json')
    cli.add_argument('--protocol',default=None,help='Optional independent SCDC v1.1 source directory')
    args=cli.parse_args()
    problems,manifest=check_tree(ROOT,detect_extra=True)
    source={'status':'passed' if not problems else 'failed','issues':problems,
            'version':manifest.get('version') if manifest else None,
            'signed_files':len(manifest.get('files',{})) if manifest else 0}
    pyenv=os.environ.copy();pyenv['PYTHONPATH']=str(ROOT/'src')
    python=run([sys.executable,'-m','pytest','-q',
                'tests/test_enterprise_contract_v04111.py',
                'tests/test_data_foundation_v0410.py',
                'tests/test_data_foundation_v0411.py',
                'tests/test_data_foundation_v0412.py',
                'tests/test_data_foundation_v0413.py',
                'tests/test_data_foundation_relation_quality_v0413.py',
                'tests/test_taskview_direct_pit.py'],ROOT,pyenv)
    node_files=sorted((ROOT/'frontend/native-bi/tests').glob('*.test.mjs'))
    node=run(['node','--test','--test-concurrency=4',*[str(x) for x in node_files]],ROOT,timeout=100)
    receipt={'release':'0.41.11','scope':'source-level-only',
             'source_integrity':source,'python':python,'frontend':node,
             'native_runtime':'not_executed','windows_macos_offline':'not_executed',
             'official_odcs':'not_executed'}
    if args.protocol:
        protocol=Path(args.protocol).resolve()
        env=os.environ.copy();env['PYTHONPATH']=str(protocol/'tools')
        receipt['protocol']=run([sys.executable,'-m','unittest','discover','-s',str(protocol/'tools'),
                          '-p','test_*.py','-q'],protocol,env,timeout=100)
    statuses=[v['status'] for v in receipt.values() if isinstance(v,dict) and 'status' in v]
    receipt['status']='source_passed_native_pending' if all(s=='passed' for s in statuses) else 'blocked'
    target=Path(args.out)
    if not target.is_absolute():target=ROOT/target
    target.parent.mkdir(parents=True,exist_ok=True)
    target.write_text(json.dumps(receipt,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'receipt':str(target),'status':receipt['status'],
                      'source_files':source['signed_files'],'checks':statuses},indent=2))
    return 0 if receipt['status']=='source_passed_native_pending' else 2

if __name__=='__main__':raise SystemExit(main())
