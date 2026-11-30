"""Independent current-machine interaction gates; no installs or policy bypass.

Run on the target machine after the existing bi-setup command. A dependency
block does not conceal an independent HTTP/JavaScript test failure. Every
child report and log is bound to this run. No cross-platform approval.
"""
from __future__ import annotations
import argparse,json,os,sys,tempfile
from datetime import datetime,timezone
from pathlib import Path
try:
    from qa_release import command_stage,save_json,sha_file,environment_fingerprint
    from release_integrity import check_target_source
    from qa_isolation import isolated_env,report_lock,ReportBusy
except ImportError:
    from scripts.qa_release import command_stage,save_json,sha_file,environment_fingerprint
    from scripts.release_integrity import check_target_source
    from scripts.qa_isolation import isolated_env,report_lock,ReportBusy
ROOT=Path(__file__).resolve().parents[1]

def checked_source():
    issues,manifest,local_lock=check_target_source(ROOT)
    if not isinstance(manifest,dict) or not isinstance(manifest.get('files'),dict):return {'status':'failed','issues':issues}
    return {'status':'failed' if issues else 'passed','issues':issues,'version':manifest['version'],'source_manifest_sha256':sha_file(ROOT/'docs/RELEASE_MANIFEST.json'),'local_unsigned_npm_lock_sha256':local_lock}

def read_child(stage,report_path):
    """Only explicit report+exit agreement passes; report corruption is failure."""
    if not report_path.is_file():return {**stage,'status':'failed','reason':'No fresh child report'}
    try:report=json.loads(report_path.read_text(encoding='utf-8'))
    except (OSError,ValueError):return {**stage,'status':'failed','reason':'Invalid child report'}
    if not isinstance(report,dict):return {**stage,'status':'failed','reason':'Invalid child report object'}
    status=report.get('status');code=stage.get('exit_code')
    if status=='passed' and code==0 and stage['status']=='passed':final='passed'
    elif status in ('blocked','partial') and code==2:final='blocked'
    else:final='failed'
    return {**stage,'status':final,'child_report':report,'child_report_sha256':sha_file(report_path)}

def plan(output):
    p=sys.executable
    return [
      ('runtime',[p,'scripts/target_runtime_preflight.py','--out',str(output/'runtime.json')],90,'runtime.json',False),
      ('service_lifecycle',[p,'scripts/accept_service_lifecycle.py','--out',str(output/'service_lifecycle.json')],240,'service_lifecycle.json',False),
      ('business_http',[p,'scripts/accept_business_cases.py','--out',str(output/'business_http.json'),'--fixtures',str(output/'business-fixtures')],180,'business_http.json',False),
      ('model_maintenance_http',[p,'scripts/accept_model_deployment.py','--out',str(output/'model_maintenance_http.json')],180,'model_maintenance_http.json',False),
      ('real_app_browser',[p,'scripts/browser_real_backend_v0419.py','--out',str(output/'real_app_browser.json')],100,'real_app_browser.json',False),
      ('smart_import_browser',[p,'scripts/accept_smart_import_browser.py','--out',str(output/'smart_import_browser.json')],180,'smart_import_browser.json',False),
      ('partition_browser',[p,'scripts/accept_partition_browser.py','--out',str(output/'partition_browser.json')],120,'partition_browser.json',False),
      ('advanced_model_browser',[p,'scripts/accept_partition_validation_browser.py','--out',str(output/'advanced_model_browser.json')],300,'advanced_model_browser.json',False),
      ('forecast_browser',[p,'scripts/accept_forecast_workbench_browser.py','--out',str(output/'forecast_browser.json')],180,'forecast_browser.json',False),
      ('prediction_native',[p,'scripts/accept_prediction_native.py','--out',str(output/'prediction_native.json'),'--switches','30'],1800,'prediction_native.json',False),
      ('trend_native',[p,'scripts/accept_trend_native.py','--out',str(output/'trend_native.json')],120,'trend_native.json',False),
      ('native_live',[p,'scripts/accept_native_bi_live.py','--worker','--report',str(output/'native_live.json')],600,'native_live.json',True),
    ]

def run(target):
    target=target.resolve();target.parent.mkdir(parents=True,exist_ok=True)
    try:
        with report_lock(target):return run_locked(target)
    except ReportBusy as error:return {'status':'blocked','reason':str(error)}

def run_locked(target):
    # Unique run directory prevents stale child reports/logs from another run.
    output=Path(tempfile.mkdtemp(prefix='interaction-',dir=target.parent))
    source=checked_source();result={'schema_version':'tp-interaction-release-v1','status':'running','source':source,'environment_sha256':environment_fingerprint(),'utc':datetime.now(timezone.utc).isoformat(),'scope':'current host only; synthetic fixtures, no installation','production_approved':False,'windows_and_macos_approved':False,'stages':[],'evidence_directory':str(output)}
    save_json(target,result)
    if source['status']!='passed':result['status']='failed';save_json(target,result);return result
    runtime_ok=False
    for name,command,seconds,filename,needs_runtime in plan(output):
        if needs_runtime and not runtime_ok:
            entry={'name':name,'status':'blocked','executed':False,'reason':'Target runtime did not pass; native live gate not run'}
        else:
            if name=='forecast_browser' and runtime_ok:command=[*command,'--native']
            with tempfile.TemporaryDirectory(prefix='tp-interaction-home-') as home:
                isolated=isolated_env(ROOT,home)
                stage=command_stage(name=name,command=command,output=output,seconds=seconds,env=isolated)
            entry=read_child(stage,output/filename);entry['executed']=True
            if name=='runtime':runtime_ok=entry['status']=='passed'
        result['stages'].append(entry);save_json(target,result);print('[INTERACTION] '+name+': '+entry['status'],flush=True)
    statuses=[r['status'] for r in result['stages']];result['status']='failed' if 'failed' in statuses else 'blocked' if 'blocked' in statuses else 'passed'
    save_json(target,result);return result

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--out',type=Path,default=ROOT/'reports/interaction/receipt.json');a=p.parse_args();r=run(a.out);return {'passed':0,'blocked':2,'failed':1}[r['status']]
if __name__=='__main__':raise SystemExit(main())
