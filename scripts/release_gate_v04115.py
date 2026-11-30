#!/usr/bin/env python3
"""TimePilot 0.41.15 / SCDC toolchain 1.5 source gate.

This gate proves the enumerated tests and source integrity only. It cannot
approve a corporate contract, validate ODCS compliance, or certify a target
machine without actually exercising its native BI and offline chain.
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


def execute(command, cwd, *, env=None, timeout=240):
    try:
        proc=subprocess.run(command,cwd=cwd,env=env,stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT,text=True,timeout=timeout)
        return {'status':'passed' if proc.returncode==0 else 'failed',
                'exit_code':proc.returncode,'command':command,'stdout_tail':proc.stdout[-7000:]}
    except (OSError,subprocess.TimeoutExpired) as exc:
        return {'status':'blocked','command':command,'reason':str(exc)[:600]}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--protocol',help='Path to independent SCDC protocol checkout')
    parser.add_argument('--out',default='reports/v04115_release/receipt.json')
    args=parser.parse_args()
    issues,manifest=check_tree(ROOT,detect_extra=True)
    checks={'source_integrity':{'status':'passed' if not issues else 'failed',
        'issues':issues,'signed_files':len(manifest.get('files',{})) if manifest else 0}}
    pyenv=os.environ.copy();pyenv['PYTHONPATH']=os.pathsep.join([str(ROOT/'src'),str(ROOT/'tests')])
    tests=[
        'tests/test_enterprise_standard_v04115.py',
        'tests/test_enterprise_pit_taskview_v04114.py',
        'tests/test_enterprise_crosswalk_v04114.py',
        'tests/test_enterprise_visibility_v04113.py',
        'tests/test_enterprise_contract_v04111.py',
        'tests/test_enterprise_contract_v04112.py',
        'tests/test_taskview_direct_pit.py',
        'tests/test_data_foundation_v0410.py',
        'tests/test_data_foundation_v0411.py',
        'tests/test_data_foundation_v0412.py',
        'tests/test_data_foundation_v0413.py',
        'tests/test_data_foundation_relation_quality_v0413.py',
    ]
    checks['python']=execute([sys.executable,'-m','pytest','-q',*tests],ROOT,env=pyenv,timeout=280)
    js=sorted((ROOT/'frontend/native-bi/tests').glob('*.test.mjs'))
    checks['node']=execute(['node','--test','--test-concurrency=4',*[str(x) for x in js]],ROOT,timeout=150)
    if args.protocol:
        protocol=Path(args.protocol).resolve()
        checks['protocol_pytest']=execute([sys.executable,'-m','pytest','-q',
            *[str(x) for x in sorted((protocol/'tools').glob('test_*.py'))]],protocol,
            env={**os.environ,'PYTHONPATH':str(protocol/'tools')},timeout=120)
        checks['protocol_schema']=execute([sys.executable,'tools/validate.py'],protocol,timeout=100)
        # Registry and semantic linters are advisory: draft contracts and time
        # field ambiguities require corporate review and must not be auto-fixed.
        checks['protocol_registry']=execute([sys.executable,'tools/registry_review.py'],protocol,timeout=100)
        checks['protocol_semantic']=execute([sys.executable,'tools/semantic_lint.py'],protocol,timeout=100)
        checks['protocol_integrity']=execute([sys.executable,'tools/verify_package.py'],protocol,timeout=100)
    receipt={'release':'0.41.15','protocol':'scdc-1.2 contracts + toolchain-1.5',
        'scope':'enumerated_source_and_contract_tests','checks':checks,
        'full_legacy_python_regression':'NOT_EXECUTED',
        'real_BI_DuckDB_PyArrow_Perspective':'NOT_EXECUTED',
        'windows_macos_native_offline':'NOT_EXECUTED',
        'corporate_contract_approval':'NOT_GRANTED',
        'official_ODCS_3_2_conformance':'NOT_EXECUTED',
        'note':'Source-integrity hashes are not independent code signatures or business approval'}
    receipt['status']='partial_native_pending' if all(x['status']=='passed' for x in checks.values()) else 'blocked'
    output=Path(args.out)
    if not output.is_absolute():output=ROOT/output
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_text(json.dumps(receipt,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    print(json.dumps({'receipt':str(output),'status':receipt['status'],
        'checks':{k:v['status'] for k,v in checks.items()}},ensure_ascii=False,indent=2))
    return 0 if receipt['status']=='partial_native_pending' else 2


if __name__=='__main__':raise SystemExit(main())
