"""Run real local service start/stop/restart against a disposable project.

A successful source-level CLI probe never certifies the target launcher. On a
ready target host the real launcher is used with offline builds disabled.
No packages/browser downloads, shared runtime, or existing projects are used.
"""
from __future__ import annotations
import argparse
import json
import os
import platform
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        return sock.getsockname()[1]


def stop(child, *, force=False):
    if child.poll() is not None:
        return {'exit_code':child.returncode,'method':'already_exited'}
    method='force' if force else 'graceful_signal'
    try:
        if os.name=='posix':
            os.killpg(child.pid,signal.SIGKILL if force else signal.SIGTERM)
        elif force:
            subprocess.run(['taskkill','/PID',str(child.pid),'/T','/F'],check=False,timeout=8,
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        else:
            child.send_signal(signal.CTRL_BREAK_EVENT)
        child.wait(timeout=15)
    except (OSError,subprocess.TimeoutExpired):
        method='forced_fallback'
        if os.name=='posix':
            try:os.killpg(child.pid,signal.SIGKILL)
            except ProcessLookupError:pass
        elif os.name=='nt':
            subprocess.run(['taskkill','/PID',str(child.pid),'/T','/F'],check=False,timeout=8,
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        if child.poll() is None:child.kill()
        child.wait(timeout=8)
    return {'exit_code':child.returncode,'method':method}


def service_command(port, target):
    # Invoke the shared entry point with the active Python, including the
    # production native-BI checks, rather than selecting another interpreter.
    return ([sys.executable,'scripts/launcher.py','start','--port',str(port),'--external-workers']
            if target else [sys.executable,'-m','timepilot','serve','--host','127.0.0.1','--port',str(port),'--no-worker'])


def run(out, *, require_target=False):
    from target_runtime_preflight import collect
    from qa_release import save_json,sha_file
    from qa_isolation import isolated_env
    import httpx
    runtime=collect();target=runtime['status']=='passed'
    receipt={'schema_version':'tp-service-lifecycle-1','status':'running','host':platform.platform(),
             'target_runtime':runtime,'mode':'target_launcher' if target else 'source_cli_only',
             'scope':'current host; disposable project; not cross-platform approval',
             'stages':[],'target_launcher_passed':False}
    out=out.resolve();out.parent.mkdir(parents=True,exist_ok=True)
    evidence=Path(tempfile.mkdtemp(prefix='service-run-',dir=out.parent));receipt['evidence_directory']=str(evidence)
    save_json(out,receipt)
    if require_target and not target:
        receipt.update(status='blocked',reason='Target runtime preflight did not pass; launcher not executed')
        save_json(out,receipt);return receipt
    # Temporary home is distinct from all existing user data. Logs remain in
    # evidence, never the SQLite files. Explicit env overrides avoid a user
    # configuration accidentally binding to a network interface or enabling auth.
    with tempfile.TemporaryDirectory(prefix='tp-lifecycle-') as tmp:
        home=Path(tmp)/'isolated home';port=free_port();origin=f'http://127.0.0.1:{port}'
        env=isolated_env(ROOT,home);env['TIMEPILOT_PORT']=str(port)
        from timepilot import __version__
        project=None
        try:
            with httpx.Client(base_url=origin,timeout=5,trust_env=False) as client:
                for attempt in range(3):
                    log=evidence/f'service-{attempt+1}.log';child=None;shutdown=None
                    start=time.monotonic();stage={'stage':f'start_{attempt+1}','status':'failed'}
                    try:
                        with log.open('wb') as handle:
                            child=subprocess.Popen(service_command(port,target),cwd=ROOT,env=env,stdout=handle,stderr=subprocess.STDOUT,
                                                   start_new_session=os.name=='posix',
                                                   creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name=='nt' else 0)
                            for _ in range(400):
                                if child.poll() is not None:raise RuntimeError(f'Service exited {child.returncode} before readiness')
                                try:
                                    response=client.get('/api/v1/health',timeout=.5)
                                    if response.status_code==200:
                                        payload=response.json()
                                        if payload.get('version')!=__version__ or payload.get('ui_version')!=__version__ or payload.get('mode')!='local' or payload.get('embedded_worker') is not False:
                                            raise RuntimeError('Wrong service or runtime version on reserved port')
                                        break
                                except httpx.HTTPError:pass
                                time.sleep(.1)
                            else:raise RuntimeError('Local service did not become healthy')
                            if target:
                                readiness=client.get('/api/v1/ready')
                                if readiness.status_code!=200:raise RuntimeError('Target service readiness failed: '+readiness.text[:400])
                            if attempt==0:
                                created=client.post('/api/v1/projects',json={'name':'TimePilot lifecycle fixture'})
                                if created.status_code!=201:raise RuntimeError('Project creation failed: '+created.text[:400])
                                project=created.json()['id']
                            else:
                                existing=client.get('/api/v1/projects/'+project)
                                if existing.status_code!=200 or existing.json().get('project',{}).get('id')!=project or existing.json().get('project',{}).get('name')!='TimePilot lifecycle fixture':
                                    raise RuntimeError('Persisted project could not be read after restart')
                            stage.update(status='passed',health=payload,project_id=project,startup_seconds=round(time.monotonic()-start,3))
                    finally:
                        if child is not None:shutdown=stop(child,force=attempt==1)
                        stage.update(shutdown=shutdown,log=log.name,log_sha256=sha_file(log) if log.is_file() else None)
                        receipt['stages'].append(stage);save_json(out,receipt)
                    if shutdown is None or shutdown['method'] in ('forced_fallback','already_exited'):
                        raise RuntimeError('Requested process stop did not complete: '+str(shutdown))
                    # The listener must be gone before reusing the same port.
                    try:
                        client.get('/api/v1/health',timeout=.4)
                    except httpx.HTTPError:pass
                    else:raise RuntimeError('Service still responds after stop')
            receipt['source_cli_lifecycle_passed']=not target
            receipt['target_launcher_passed']=target
            receipt['status']='passed' if target else 'blocked'
            if not target:receipt['reason']='Source CLI lifecycle passed; target launcher remains blocked by preflight'
        except Exception as exc:
            receipt.update(status='failed',reason=f'{type(exc).__name__}: {exc}')
    save_json(out,receipt);return receipt


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--out',type=Path,required=True);p.add_argument('--require-target',action='store_true');args=p.parse_args()
    result=run(args.out,require_target=args.require_target)
    print(json.dumps({'status':result['status'],'mode':result['mode'],'reason':result.get('reason'),'stages':len(result['stages'])},ensure_ascii=False))
    return {'passed':0,'blocked':2,'failed':1}[result['status']]
if __name__=='__main__':raise SystemExit(main())
