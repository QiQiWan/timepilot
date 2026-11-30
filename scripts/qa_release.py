"""Resume-safe, evidence-backed TimePilot regression and native release gate.

Runs the real repository's pytest files in bounded batches.  Each batch writes
JUnit XML, a full log, counts and a durable receipt before proceeding.  A
failure/timeout never becomes PASS, and a source-only result is always PARTIAL.
No runtime installation, downloading, database reset or browser installation.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed, CancelledError
from threading import Event
import hashlib
import importlib.metadata
import platform
import json
import os
import re
import signal
import subprocess
import tempfile
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

try:
    from qa_isolation import isolated_env, report_lock, ReportBusy
except ImportError:
    from scripts.qa_isolation import isolated_env, report_lock, ReportBusy

ROOT = Path(__file__).resolve().parents[1]


def sha_file(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b''):
            sha.update(chunk)
    return sha.hexdigest()


def save_json(target: Path, value: dict) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + '.pending')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    os.replace(tmp, target)


def junit_counts(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        root = ET.parse(path).getroot()
        suites = [root] if root.tag == 'testsuite' else root.findall('testsuite')
        return {key: sum(int(suite.get(key, 0)) for suite in suites)
                for key in ('tests', 'failures', 'errors', 'skipped')}
    except (ET.ParseError, ValueError, OSError):
        return {}


def case_evidence(command, output, name, counts):
    """Verify exact execution membership, not merely an exit code or a count."""
    option = '--tp-case-receipt='
    args = [arg[len(option):] for arg in command if arg.startswith(option)]
    if not args:
        return None
    path = output / (name + '.cases.json')
    try:
        if len(args) != 1 or Path(args[0]).resolve() != path.resolve() or path.is_symlink():
            raise ValueError('unexpected case evidence path')
        data = json.loads(path.read_text(encoding='utf-8'))
        members = data['collected']; reports = data['reports']; problems = data['collection_problems']
        if data['schema_version'] != 'tp-pytest-members-v1' or not isinstance(members,list) or not isinstance(reports,dict):
            raise ValueError('invalid case evidence')
        missing = [m for m in members if m not in reports or not any(r['phase']=='teardown' for r in reports[m])]
        skipped = sum(any(r['outcome']=='skipped' for r in reports.get(m,[])) for m in members)
        failed = sum(any(r['outcome']=='failed' for r in reports.get(m,[])) for m in members)
        collection_skips = sum(p['outcome']=='skipped' for p in problems)
        passed = sum(not any(r['outcome']!='passed' for r in reports.get(m,[])) and m not in missing for m in members)
        membership_complete = bool(members and len(members)==len(set(members)) and not data['deselected']
                        and not missing and set(reports)==set(members)
                        and not any(p['outcome']=='failed' for p in problems)
                        and counts.get('tests')==len(members)+collection_skips
                        and counts.get('skipped')==skipped+collection_skips)
        complete = bool(membership_complete and failed==0 and data['exit_code']==0 and not counts.get('failures') and not counts.get('errors'))
        return {'complete':complete,'membership_complete':membership_complete,'collected':len(members),'passed':passed,'skipped':skipped,
                'failed':failed,'collection_skipped':collection_skips,'missing':missing,
                'deselected':len(data['deselected']),'extra':sorted(set(reports)-set(members)),
                'file':path.name,'sha256':sha_file(path)}
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        return {'complete':False,'reason':'missing_or_invalid_case_evidence'}


def stop_stage_tree(child):
    """Stop this stage's process group. Never signal unrelated processes."""
    if os.name == 'posix':
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    elif os.name == 'nt' and child.poll() is None:
        try:
            subprocess.run(['taskkill', '/PID', str(child.pid), '/T', '/F'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=8, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass
    if child.poll() is None:
        try: child.wait(timeout=8)
        except subprocess.TimeoutExpired:
            child.kill(); child.wait(timeout=8)


def command_stage(*, name: str, command: list[str], output: Path,
                  seconds: int, blocked_when_unavailable: bool = False, env: dict | None = None,
                  cancel_event: Event | None = None) -> dict:
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError()
    log_path = output / (name + '.log')
    log_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    # Never accept JUnit from an earlier run of a failed/changed subprocess.
    xml = output / (name + '.xml')
    if xml.is_file(): xml.unlink()
    cases = output / (name + '.cases.json')
    if cases.is_file(): cases.unlink()
    with log_path.open('wb') as handle:
        try:
            child = subprocess.Popen(command, cwd=ROOT, stdout=handle, stderr=subprocess.STDOUT, env=env,
                start_new_session=(os.name == 'posix'),
                creationflags=(subprocess.CREATE_NEW_PROCESS_GROUP if os.name == 'nt' else 0))
        except OSError as error:
            handle.write(str(error).encode('utf-8', errors='replace'))
            return {'name':name, 'status':'blocked', 'reason':type(error).__name__,
                    'seconds':round(time.monotonic()-started,2), 'log':log_path.name}
        timed_out = False
        try:
            if cancel_event is None:
                child.wait(timeout=seconds)
            else:
                deadline = time.monotonic() + seconds
                while child.poll() is None:
                    if cancel_event.is_set():
                        raise CancelledError()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, seconds)
                    try:
                        child.wait(timeout=min(.25, remaining))
                    except subprocess.TimeoutExpired:
                        continue
        except subprocess.TimeoutExpired:
            timed_out = True
            stop_stage_tree(child)
        except BaseException:
            # Ctrl-C/SIGTERM must not leave a detached test process writing to
            # evidence files after the report lock has been released.
            stop_stage_tree(child)
            raise
    code = child.returncode
    status = ('blocked' if timed_out or (code and blocked_when_unavailable)
              else 'passed' if code == 0 else 'failed')
    if name in ('physical_prediction_result','physical_data_integrity') and not timed_out and code==1:
        status='failed'
    receipt = {'name':name,'command':command,'status':status,'exit_code':code,
               'seconds':round(time.monotonic()-started,2),'log':log_path.name,
               'log_sha256':sha_file(log_path)}
    if timed_out:
        receipt['reason'] = 'process_tree_timeout'
    try:
        with log_path.open('rb') as handle:
            handle.seek(max(0, log_path.stat().st_size-1800))
            receipt['output_tail'] = handle.read().decode('utf-8', errors='replace')
    except OSError:
        pass
    xml = output / (name + '.xml')
    if name.startswith('python_batch_') or name.startswith('focused_python_') or name=='physical_pit_parity':
        receipt['test_counts'] = junit_counts(xml)
        if xml.is_file():
            receipt['junit_sha256'] = sha_file(xml)
        if status == 'passed' and name == 'physical_pit_parity' and receipt['test_counts'].get('skipped', 0):
            receipt['status'] = 'blocked'
            receipt['reason'] = 'native_pit_test_skipped'
        # A missing XML cannot be treated as a successful full test batch.
        if status == 'passed' and (not receipt['test_counts'].get('tests') or receipt['test_counts'].get('failures') or receipt['test_counts'].get('errors')):
            receipt['status'] = 'failed'
            receipt['reason'] = 'junit_receipt_missing'
        evidence = case_evidence(command,output,name,receipt['test_counts'])
        if evidence is not None:
            receipt['case_evidence']=evidence
            if receipt['status']=='passed' and not evidence['complete']:
                receipt.update(status='failed',reason='case_membership_incomplete')
    return receipt


def all_python_files() -> list[str]:
    return [path.relative_to(ROOT).as_posix() for path in sorted((ROOT/'tests').glob('test*.py'))]


def focused_files() -> list[str]:
    return [path for path in all_python_files() if any(part in path for part in (
        'data_foundation_', 'model_task_contract_v0390', 'model_task_execution_v0391',
        'model_task_time_and_results_v0395', 'one_command_start_v0406',
        'release_integrity_v0511', 'startup_existing_env_v0513',
        'qa_release_v0416', 'featurelab322_docs', 'test_result_workbench', 'test_model_assets',
        'test_sequence_', 'test_feature_pipeline', 'test_feature_studies', 'test_model_adapters',
        'test_temporal_analysis', 'test_statistical_', 'test_distribution_profile',
        'test_forecast_calendar', 'test_release_v042', 'test_interaction_release_v04235', 'test_release_v04236'))]


def make_plan(scope: str, batch_size: int, output: Path, physical: bool, browser_smoke: bool = False) -> list[tuple[str, list[str], int, bool]]:
    steps = [('source_integrity', [sys.executable,'scripts/verify_installation.py',
              '--source-only','--strict-extra','--allow-local-npm-lock'], 80,False)]
    files = all_python_files() if scope == 'all' else focused_files()
    for i in range(0,len(files),batch_size):
        name = f'python_batch_{i//batch_size+1:03}' if scope=='all' else f'focused_python_{i//batch_size+1:03}'
        args = [sys.executable,'-m','pytest','-q','-rs','--tb=short','-o','addopts=','-p','no:cacheprovider','-p','scripts.qa_case_receipt',
                '--tp-case-receipt='+str(output/(name+'.cases.json')),
                '--junitxml='+str(output/(name+'.xml')),*files[i:i+batch_size]]
        steps.append((name,args,1250,False))
    frontend = sorted((ROOT/'frontend/native-bi/tests').glob('*.test.mjs'))
    steps.append(('node_frontend', ['node','--test','--test-concurrency=4',
        *(str(f.relative_to(ROOT)) for f in frontend)],180,False))
    steps.append(('synthetic_data', [sys.executable,'scripts/generate_data_foundation_cases_v0413.py',
        '--out',str(output/'synthetic_data')],90,False))
    if browser_smoke:
        steps.append(('chromium_dom_mock_api', [sys.executable,'scripts/browser_smoke_v0414.py'],90,True))
    if physical:
        steps.extend([
            ('physical_dependency_preflight', [sys.executable,'scripts/target_runtime_preflight.py',
                '--out',str(output/'native_preflight.json')],100,True),
            ('physical_perspective_preflight', [sys.executable,'scripts/verify_native_bi_release.py',
                '--require-python31212','--require-duckdb','--require-build',
                '--require-source-current','--require-virtual-server'],100,True),
            ('physical_pit_parity', [sys.executable,'-m','pytest','-q','-rs',
                '--junitxml='+str(output/'physical_pit_parity.xml'),
                'tests/test_data_foundation_v0412.py','tests/test_data_foundation_v0413.py'],180,False),
            ('physical_data_integrity', [sys.executable,'scripts/v0387_physical_integrity_acceptance.py',
                '--require-target','--out',str(output/'physical_data_integrity.json')],240,True),
            ('physical_prediction_result', [sys.executable,'scripts/accept_prediction_native.py',
                '--out',str(output/'prediction_native_gate.json')],1800,True),
        ])
    return steps


def environment_fingerprint() -> str:
    packages=sorted((d.metadata.get('Name',''),d.version) for d in importlib.metadata.distributions())
    def tool_version(command):
        try:return subprocess.check_output(command,text=True,stderr=subprocess.STDOUT,timeout=5).strip()
        except (OSError,subprocess.SubprocessError):return 'unavailable'
    files={}
    for name in ('frontend/native-bi/package-lock.json','src/timepilot/static/native-bi/perspective-build.json'):
        path=ROOT/name
        files[name]=sha_file(path) if path.is_file() else None
    data={'python':sys.version,'executable':str(Path(sys.executable).resolve()),'platform':platform.platform(),
          'node':tool_version(['node','--version']),'packages':packages,'local_assets':files,
          'host_node':platform.node(), 'machine':platform.machine(),
          'browser_override':os.environ.get('TIMEPILOT_CHROME_PATH',''),
          'headless':os.environ.get('TIMEPILOT_BROWSER_HEADLESS','1')}
    return hashlib.sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()



def reusable_stage(entry, name, command, output):
    """Resume never trusts a bare status string or an unsigned log/JUnit file."""
    if not isinstance(entry, dict) or entry.get('name') != name or entry.get('status') != 'passed' or entry.get('command') != command or entry.get('exit_code') != 0:
        return False
    if entry.get('log') != name + '.log' or not entry.get('log_sha256'):
        return False
    try:
        log = output / (name + '.log')
        if log.is_symlink() or not log.is_file() or sha_file(log) != entry['log_sha256']:
            return False
        if name.startswith(('python_batch_', 'focused_python_')):
            xml = output / (name + '.xml')
            if xml.is_symlink() or not entry.get('junit_sha256') or not xml.is_file() or sha_file(xml) != entry['junit_sha256']:
                return False
            counts = junit_counts(xml)
            if counts != entry.get('test_counts') or not counts.get('tests') or counts['failures'] or counts['errors']:
                return False
            evidence=case_evidence(command,output,name,counts)
            if evidence is not None and (not evidence['complete'] or evidence!=entry.get('case_evidence')):
                return False
        return True
    except OSError:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description='Durable, segmented real regression and release evidence')
    parser.add_argument('--scope', choices=['focused','all'], default='focused')
    parser.add_argument('--physical', action='store_true', help='Also require actual DuckDB, PyArrow, Perspective and Python 3.12')
    parser.add_argument('--browser-smoke', action='store_true', help='Run real Chromium DOM smoke with mocked API; blocked if no system Chromium')
    parser.add_argument('--resume', action='store_true', help='Reuse verified successful stages only on the identical host/source/plan')
    parser.add_argument('--batch-size', type=int, default=12)
    parser.add_argument('--workers', type=int, default=1, help='Independent Python batches in parallel (1..4); native/browser stages stay serial')
    parser.add_argument('--out', type=Path, default=Path('reports/qa_release/receipt.json'))
    args = parser.parse_args()
    if not 1 <= args.batch_size <= 100:
        parser.error('batch-size must be 1..100')
    if not 1 <= args.workers <= 4:
        parser.error('workers must be 1..4')
    target = (args.out if args.out.is_absolute() else ROOT/args.out).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    source_manifest = ROOT/'docs/RELEASE_MANIFEST.json'
    if not source_manifest.is_file():
        print('RELEASE BLOCKED: no source manifest',file=sys.stderr)
        return 2
    try:
        with report_lock(target):
            return run_locked(args,target,source_manifest)
    except ReportBusy as error:
        print(str(error),file=sys.stderr); return 2


def run_locked(args,target,source_manifest):
    prior = {}
    if args.resume and target.is_file():
        try:
            prior = json.loads(target.read_text(encoding='utf-8'))
            if not isinstance(prior, dict): raise ValueError('not an object')
            output = Path(prior['evidence_directory']).resolve(strict=True)
            if output.parent != target.parent or not output.name.startswith('qa-run-') or not output.is_dir():
                raise ValueError('unexpected evidence directory')
        except (KeyError, ValueError, OSError, TypeError):
            print('Resume blocked: invalid or missing evidence directory',file=sys.stderr)
            return 2
    else:
        output = Path(tempfile.mkdtemp(prefix='qa-run-',dir=target.parent))
    workers = getattr(args, 'workers', 1)
    plan = make_plan(args.scope, args.batch_size, output, args.physical, args.browser_smoke)
    environment = environment_fingerprint()
    signature = hashlib.sha256(json.dumps({
        'manifest_sha256':sha_file(source_manifest),
        'scope':args.scope,'physical':args.physical,'browser_smoke':args.browser_smoke,'batch_size':args.batch_size,
        'workers':workers,'python_thread_policy':'one-per-library-v1',
        'commands':[(name,command,seconds,prereq) for name,command,seconds,prereq in plan],
        'environment_sha256':environment,
    },ensure_ascii=False,sort_keys=True).encode('utf-8')).hexdigest()
    if prior and prior.get('plan_sha256') != signature:
        print('Resume blocked: source, host environment or test plan changed',file=sys.stderr)
        return 2
    stages = {s['name']:s for s in prior.get('stages',[]) if isinstance(s,dict) and 'name' in s and s.get('status')=='passed'}
    result = {'schema_version':'tp-qa-receipt-2.0',
              'source_version':json.loads(source_manifest.read_text(encoding='utf-8'))['version'],
              'source_manifest_sha256':sha_file(source_manifest),'plan_sha256':signature,
              'environment_sha256':environment,'host_platform':platform.platform(),
              'evidence_directory':str(output),'utc':datetime.now(timezone.utc).isoformat(),
              'scope':args.scope,'physical_requested':args.physical,'browser_smoke_requested':args.browser_smoke,
              'batch_size':args.batch_size,'workers':workers,
              'status':'in_progress', 'python':sys.version.split()[0],
              'node_expected':'24.x','stages':[],
              'limitations':['source tests do not certify native runtime or browser',
                             'Chromium smoke uses mocked API; not end-to-end network acceptance',
                             'Independent Windows/macOS and business evidence required']}
    # Preserve reusable later checkpoints before processing the first stage.
    # A second interruption must not discard successful later batches.
    checkpoints={name:{**stages[name],'reused':True} for name,command,_,_ in plan
                 if name!='source_integrity' and not name.startswith(('physical_','chromium_'))
                 and reusable_stage(stages.get(name),name,command,output)}
    result['stages']=[checkpoints[name] for name,*_ in plan if name in checkpoints]
    save_json(target,result)
    def execute(item, cancel_event=None):
        name,command,seconds,is_prerequisite = item
        with tempfile.TemporaryDirectory(prefix='tp-qa-home-') as home:
            # Fixtures deliberately refuse to generate inside TIMEPILOT_HOME.
            # The disposable application home and pytest workspace are siblings.
            env=isolated_env(ROOT,Path(home)/'runtime')
            if name.startswith(('python_batch_','focused_python_')):
                # Bound nested numerical parallelism and keep pytest temporary
                # files isolated across simultaneous batches.
                for key in ('OMP_NUM_THREADS','OPENBLAS_NUM_THREADS','MKL_NUM_THREADS',
                            'NUMEXPR_NUM_THREADS','VECLIB_MAXIMUM_THREADS','BLIS_NUM_THREADS'):
                    env[key]='1'
                temp=Path(home)/'tmp';temp.mkdir()
                env['PYTEST_DEBUG_TEMPROOT']=str(temp)
            kw={'cancel_event':cancel_event} if cancel_event is not None else {}
            entry=command_stage(name=name,command=command,output=output,seconds=seconds,
                                blocked_when_unavailable=is_prerequisite,env=env,**kw)
        entry['executed']=True
        return entry

    def record(entry):
        name=entry['name'];checkpoints[name]=entry
        result['stages']=[checkpoints[n] for n,*_ in plan if n in checkpoints]
        # Checkpoint useful progress even before the last batch completes.
        batches=[x for x in result['stages'] if x['name'].startswith(('python_batch_','focused_python_'))]
        result['progress']={'planned_python_batches':sum(n.startswith(('python_batch_','focused_python_')) for n,*_ in plan),
                            'recorded_python_batches':len(batches),
                            'terminal_members':sum(x.get('case_evidence',{}).get('collected',0)-len(x.get('case_evidence',{}).get('missing',[])) for x in batches),
                            'membership_complete_batches':sum(bool(x.get('case_evidence',{}).get('membership_complete')) for x in batches)}
        save_json(target,result)
        print(f'[QA] {name}: {entry["status"]} ({entry.get("seconds",0)} s)',flush=True)

    # Source integrity always precedes all test dispatch. Only Python batches
    # are parallelized; the main thread alone commits completed receipts.
    first=execute(plan[0]);record(first)
    if first['status']!='passed':
        for name,command,_,_ in plan[1:]:
            record({'name':name,'command':command,'status':'blocked','executed':False,'reason':'source integrity did not pass'})
    else:
        python_items=[item for item in plan[1:] if item[0].startswith(('python_batch_','focused_python_'))]
        other_items=[item for item in plan[1:] if not item[0].startswith(('python_batch_','focused_python_'))]
        pending=[]
        for item in python_items:
            if item[0] in checkpoints:record(checkpoints[item[0]])
            else:pending.append(item)
        if workers==1:
            for item in pending:record(execute(item))
        elif pending:
            cancel_event=Event()
            pool=ThreadPoolExecutor(max_workers=workers,thread_name_prefix='tp-qa-batch')
            try:
                futures=[pool.submit(execute,item,cancel_event) for item in pending]
                for future in as_completed(futures):record(future.result())
            except BaseException:
                # Signal each running stage to terminate its own process group.
                # Do not release the report lock before all stage writers stop.
                cancel_event.set()
                pool.shutdown(wait=True,cancel_futures=True)
                raise
            else:pool.shutdown(wait=True)
        for item in other_items:
            name=item[0]
            record(checkpoints[name] if name in checkpoints and not name.startswith(('physical_','chromium_')) else execute(item))
    statuses=[s['status'] for s in result['stages']]
    python_stages=[s for s in result['stages'] if s['name'].startswith(('python_batch_','focused_python_'))]
    skipped=sum(s.get('test_counts',{}).get('skipped',0) for s in python_stages)
    summary = {'planned_stages':len(plan),'recorded_stages':len(result['stages']),
               'completed_stages':sum(s.get('executed',False) or s.get('reused',False) for s in result['stages']),
               'python_files_planned':len(all_python_files() if args.scope=='all' else focused_files()),
               'python_tests':sum(s.get('test_counts',{}).get('tests',0) for s in python_stages),
               'python_skipped':skipped,
               'python_failed':sum(s.get('test_counts',{}).get('failures',0)+s.get('test_counts',{}).get('errors',0) for s in python_stages),
               'python_collected':sum(s.get('case_evidence',{}).get('collected',0) for s in python_stages),
               'python_cases_missing':sum(len(s.get('case_evidence',{}).get('missing',[])) for s in python_stages),
               'python_membership_complete_batches':sum(s.get('case_evidence',{}).get('membership_complete',False) for s in python_stages)}
    node_entry=next((s for s in result['stages'] if s['name']=='node_frontend'),{})
    node_log=output/'node_frontend.log'
    if reusable_stage(node_entry,'node_frontend',node_entry.get('command'),output):
        match=re.search(r'^# tests (\d+)',node_log.read_text(encoding='utf-8',errors='replace'),re.M)
        if match:summary['frontend_tests']=int(match.group(1))
    result['summary']=summary
    source_stages=[s for s in result['stages'] if not s['name'].startswith(('physical_','chromium_'))]
    result['source_suite_completed']=bool(source_stages and all(s['status']=='passed' for s in source_stages))
    result['all_source_tests_executed']=bool(result['source_suite_completed'] and args.scope=='all' and skipped==0 and python_stages and all(s.get('case_evidence',{}).get('complete') for s in python_stages))
    result['status']=('failed' if 'failed' in statuses else 'blocked' if 'blocked' in statuses else 'partial')
    result['target_release_approved']=False
    result['current_host_physical_suite_completed']=bool(result['all_source_tests_executed'] and args.physical and all(s=='passed' for s in statuses))
    result['linux_native_suite_completed']=bool(sys.platform.startswith('linux') and result['current_host_physical_suite_completed'])
    save_json(target,result)
    print(json.dumps({'status':result['status'],'summary':summary,'source_suite_completed':result['source_suite_completed'],'target_release_approved':False},ensure_ascii=False),flush=True)
    return 1 if result['status']=='failed' else 2 if result['status']=='blocked' else 0


if __name__ == '__main__':
    def interrupted(_signum, _frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupted)
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print('QA interrupted; completed checkpoints retained.', file=sys.stderr)
        raise SystemExit(130)
