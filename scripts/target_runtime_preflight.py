"""No-install, real-import preflight for Python 3.12.12, Node 24, DuckDB/Arrow/Perspective.

This checks only the current machine. It does not certify Windows/macOS from Linux,
and it does not claim JS/WASM functionality based only on package metadata.
"""
from __future__ import annotations

import argparse
import importlib
import importlib.metadata
import json
import platform
import os
import re
import shutil
import subprocess
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]


def installed_browser():
    # Prefer the existing cross-platform Chrome locator. A bad explicit
    # override must not silently fall back to a different browser.
    try:
        from system_chrome import chrome_executable, ChromeNotFoundError
    except ImportError:
        from scripts.system_chrome import chrome_executable, ChromeNotFoundError
    try:
        return str(chrome_executable())
    except ChromeNotFoundError:
        if os.environ.get('TIMEPILOT_CHROME_PATH','').strip():return None
        return shutil.which('chromium') or shutil.which('chromium-browser')


def collect() -> dict:
    checks={}
    def check(name, ready, evidence, reason=''):
        checks[name]={'status':'passed' if ready else 'blocked',
                      'evidence':str(evidence),'reason':'' if ready else str(reason)}
    py='.'.join(str(v) for v in sys.version_info[:3])
    check('python_3_12_12',sys.version_info[:3]==(3,12,12) and sys.implementation.name=='cpython',py+' '+sys.implementation.name,'Requires project CPython 3.12.12')
    try:
        node=subprocess.check_output(['node','--version'],text=True,timeout=10).strip()
    except (OSError,subprocess.TimeoutExpired,subprocess.CalledProcessError) as error:
        node='Unavailable: '+str(error)
    check('node_24',bool(re.fullmatch(r'v24\.\d+\.\d+',node)),node,'Select Node 24 in the active PATH before native BI build')
    try:
        try:from npm_runtime import npm_argv
        except ImportError:from scripts.npm_runtime import npm_argv
        npm=subprocess.check_output(npm_argv('--version'),text=True,timeout=10,stderr=subprocess.STDOUT).strip()
        check('npm_available',bool(re.fullmatch(r'\d+\.\d+\.\d+(?:[-+].*)?',npm)),npm,'npm must run from the active toolchain')
    except (OSError,subprocess.SubprocessError) as error:
        check('npm_available',False,'unavailable',str(error))
    # Direct project requirements are checked without installing or resolving.
    # This is not a transitive lock or an assertion that every optional engine runs.
    try:
        from packaging.requirements import Requirement
        requirements=tomllib.loads((ROOT/'pyproject.toml').read_text(encoding='utf-8'))['project']['dependencies']
        problems=[];versions={}
        for text in requirements:
            requirement=Requirement(text)
            if requirement.marker and not requirement.marker.evaluate():continue
            try:
                found=importlib.metadata.version(requirement.name)
                versions[requirement.name]=found
                if found not in requirement.specifier:problems.append(f'{requirement.name} {found} does not satisfy {requirement.specifier}')
            except importlib.metadata.PackageNotFoundError:problems.append(requirement.name+' missing')
        check('project_direct_dependencies',not problems,json.dumps(versions,sort_keys=True),'; '.join(problems))
    except Exception as error:
        check('project_direct_dependencies',False,'unavailable',type(error).__name__+': '+str(error))
    try:
        import playwright.sync_api
        check('playwright',True,importlib.metadata.version('playwright'))
    except Exception as error:
        check('playwright',False,'unavailable',str(error))
    for name,distribution in [('duckdb','duckdb'),('pyarrow','pyarrow'),('perspective','perspective-python')]:
        try:
            loaded=importlib.import_module(name)
            version=importlib.metadata.version(distribution)
            if name=='duckdb':
                with loaded.connect(':memory:') as db:
                    value=db.execute('select sum(x) from (values (2),(3)) t(x)').fetchone()[0]
                from packaging.specifiers import SpecifierSet
                ready=value==5 and version in SpecifierSet('>=1.3,<2')
            elif name=='pyarrow':
                from packaging.specifiers import SpecifierSet
                schema=loaded.schema([('x',loaded.int64())]);table=loaded.table({'x':[1,2]},schema=schema)
                sink=loaded.BufferOutputStream()
                with loaded.ipc.new_stream(sink,schema) as writer:writer.write_table(table)
                ready=loaded.ipc.open_stream(sink.getvalue()).read_all().to_pylist()==[{'x':1},{'x':2}] and version in SpecifierSet('>=17,<24')
            else:
                ready=version=='5.6.1'
                if ready:
                    server=loaded.Server();client=server.new_local_client()
                    table=client.table({'x':[2,3]});view=table.view()
                    try:ready=view.to_records()==[{'x':2},{'x':3}]
                    finally:
                        view.delete();table.delete()
            check(name,ready,version,'Native import/operation or required version failed')
        except Exception as error:
            check(name,False,'unavailable',type(error).__name__+': '+str(error))
    try:
        from perspective.handlers.starlette import PerspectiveStarletteHandler
        from perspective.virtual_servers.duckdb import DuckDBVirtualServer
        ok=callable(PerspectiveStarletteHandler) and callable(DuckDBVirtualServer)
        check('perspective_duckdb_server',ok,'starlette+duckdb virtual server', 'Perspective virtual server is unavailable')
    except Exception as error:
        check('perspective_duckdb_server',False,'unavailable',type(error).__name__+': '+str(error))
    try:
        sys.path.insert(0,str(ROOT/'src'))
        from timepilot.native_bi_bundle import bundle_status,frontend_matches_bundle
        path=ROOT/'src/timepilot/static/native-bi'
        status=bundle_status(path)
        ok=status['ready'] and frontend_matches_bundle(path,ROOT/'frontend/native-bi')
        check('signed_native_js_wasm',ok,str(status.get('file_count','unavailable'))+' bundle files',
              '; '.join(status.get('problems',[])[:4]) or 'Bundle missing or source differs')
    except Exception as error:
        check('signed_native_js_wasm',False,'unavailable',type(error).__name__+': '+str(error))
    try:
        try:
            from npm_lock_health import lock_issues
        except ImportError:
            from scripts.npm_lock_health import lock_issues
        problems=lock_issues(ROOT/'frontend/native-bi')
        check('native_npm_lock',not problems,'frontend/native-bi/package-lock.json', '; '.join(problems[:4]))
    except Exception as error:
        check('native_npm_lock',False,'unavailable',type(error).__name__+': '+str(error))
    chrome=installed_browser()
    check('system_chromium',bool(chrome),chrome or 'unavailable','Existing Chrome/Chromium is required for browser acceptance')
    return {'schema_version':'tp-target-preflight-1.0',
            'timestamp_utc':datetime.now(timezone.utc).isoformat(),
            'host_platform':platform.platform(),'scope':'current_machine_only',
            'checks':checks,'status':'passed' if all(x['status']=='passed' for x in checks.values()) else 'blocked',
            'windows_and_macos_approved':False}


def main() -> int:
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path)
    args=parser.parse_args()
    result=collect()
    payload=json.dumps(result,ensure_ascii=False,indent=2)+'\n'
    if args.out:
        destination=args.out if args.out.is_absolute() else ROOT/args.out
        destination.parent.mkdir(parents=True,exist_ok=True)
        destination.write_text(payload,encoding='utf-8')
    print(payload)
    return 0 if result['status']=='passed' else 2


if __name__=='__main__':
    raise SystemExit(main())
