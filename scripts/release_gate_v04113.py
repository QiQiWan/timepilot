#!/usr/bin/env python3
"""Auditable SCDC toolchain v1.3/TimePilot v0.41.13 source-level gate.

Never treat missing native dependency or unexecuted end-to-end target test as PASS.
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


def execute(command, cwd, *, env=None, timeout=180):
    try:
        r=subprocess.run(command,cwd=cwd,env=env,stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT,timeout=timeout,text=True)
        return {'status':'passed' if r.returncode==0 else 'failed',
                'exit_code':r.returncode,'command':command,
                'stdout_tail':r.stdout[-6000:]}
    except (OSError,subprocess.TimeoutExpired) as exc:
        return {'status':'blocked','command':command,'reason':str(exc)[:500]}


def main():
    cli=argparse.ArgumentParser()
    cli.add_argument('--protocol',default=None,help='Optional SCDC v1.3-tooling sibling directory')
    cli.add_argument('--out',default='reports/v04113_release/receipt.json')
    a=cli.parse_args()
    issues,manifest=check_tree(ROOT,detect_extra=True)
    checks={'source_integrity':{'status':'passed' if not issues else 'failed',
        'issues':issues,'signed_files':len(manifest.get('files',{})) if manifest else 0}}
    env=os.environ.copy();env['PYTHONPATH']=os.pathsep.join((str(ROOT/'src'),str(ROOT/'tests')))
    tests=['tests/test_enterprise_visibility_v04113.py',
           'tests/test_enterprise_contract_v04111.py',
           'tests/test_enterprise_contract_v04112.py',
           'tests/test_data_foundation_v0410.py',
           'tests/test_data_foundation_v0411.py',
           'tests/test_data_foundation_v0412.py',
           'tests/test_data_foundation_v0413.py',
           'tests/test_data_foundation_relation_quality_v0413.py',
           'tests/test_taskview_direct_pit.py']
    checks['python']=execute([sys.executable,'-m','pytest','-q',*tests],ROOT,env=env,timeout=220)
    frontend=sorted((ROOT/'frontend/native-bi/tests').glob('*.test.mjs'))
    checks['node']=execute(['node','--test','--test-concurrency=4',*[str(x) for x in frontend]],ROOT,timeout=150)
    if a.protocol:
        protocol=Path(a.protocol).resolve()
        pyenv=os.environ.copy();pyenv['PYTHONPATH']=str(protocol/'tools')
        checks['protocol']=execute([sys.executable,'-m','unittest','discover','-s',str(protocol/'tools'),'-p','test_*.py','-q'],protocol,env=pyenv,timeout=90)
        checks['schema']=execute([sys.executable,'tools/validate.py'],protocol,timeout=90)
        checks['registry']=execute([sys.executable,'tools/registry_review.py'],protocol,timeout=90)
        checks['semantic_lint']=execute([sys.executable,'tools/semantic_lint.py'],protocol,timeout=90)
    receipt={'release':'0.41.13','protocol':'scdc-1.2 + toolchain-1.3','scope':'source_level_and_contract_tests',
        'checks':checks,'native_physical_validation':'NOT_EXECUTED',
        'windows_macos_target_validation':'NOT_EXECUTED',
        'business_approval':'NOT_GRANTED',
        'official_ODCS_3_2_validation':'NOT_EXECUTED',
        'full_legacy_python_regression':'NOT_EXECUTED'}
    receipt['status']='partial_native_pending' if all(x['status']=='passed' for x in checks.values()) else 'blocked'
    dest=Path(a.out)
    if not dest.is_absolute():dest=ROOT/dest
    dest.parent.mkdir(parents=True,exist_ok=True)
    dest.write_text(json.dumps(receipt,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    print(json.dumps({'receipt':str(dest),'status':receipt['status'],
                     'checks':{k:v['status'] for k,v in checks.items()}},ensure_ascii=False,indent=2))
    return 0 if receipt['status']=='partial_native_pending' else 2


if __name__=='__main__':raise SystemExit(main())
