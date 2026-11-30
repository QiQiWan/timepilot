"""Coverage receipts, isolation and repeat interruption regression."""
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from scripts import qa_release as qa
from scripts.qa_isolation import isolated_env, report_lock, ReportBusy


def test_isolated_environment_drops_business_db_and_test_filters(tmp_path):
    env = isolated_env(tmp_path, tmp_path/'home', environment={
        'PATH':'test-path','TIMEPILOT_DB_URL':'postgresql://example.invalid/business',
        'TIMEPILOT_HOME':'production', 'TIMEPILOT_LOCAL_MODE':'0', 'TIMEPILOT_API_KEY':'secret',
        'DATABASE_URL':'remote', 'TIMEPILOT_CHROME_PATH':'local-chrome',
        'PYTEST_ADDOPTS':'-k other -x', 'PYTEST_PLUGINS':'other_plugin'})
    assert not {'TIMEPILOT_DB_URL','TIMEPILOT_API_KEY','DATABASE_URL','PYTEST_ADDOPTS','PYTEST_PLUGINS'} & env.keys()
    assert env['TIMEPILOT_HOME']==str((tmp_path/'home').resolve())
    assert env['TIMEPILOT_LOCAL_MODE']=='1' and env['TIMEPILOT_CHROME_PATH']=='local-chrome'
    assert env['PYTEST_DISABLE_PLUGIN_AUTOLOAD']=='1'


def test_real_pytest_membership_pass_skip_and_tamper(tmp_path):
    f=tmp_path/'test_example.py';f.write_text('import pytest\ndef test_ok(): pass\n@pytest.mark.skip(reason="fixture")\ndef test_skip(): pass\n')
    name='python_batch_001'; cases=tmp_path/(name+'.cases.json');xml=tmp_path/(name+'.xml')
    cmd=[sys.executable,'-m','pytest','-q','-p','scripts.qa_case_receipt','--tp-case-receipt='+str(cases),'--junitxml='+str(xml),str(f)]
    result=qa.command_stage(name=name,command=cmd,output=tmp_path,seconds=30,env=isolated_env(qa.ROOT,tmp_path/'home'))
    assert result['status']=='passed',result
    assert result['case_evidence']['collected']==2 and result['case_evidence']['passed']==1 and result['case_evidence']['skipped']==1
    assert qa.reusable_stage(result,name,cmd,tmp_path)
    data=json.loads(cases.read_text());data['reports'].pop(data['collected'][0]);cases.write_text(json.dumps(data))
    assert not qa.reusable_stage(result,name,cmd,tmp_path)
    assert not qa.case_evidence(cmd,tmp_path,name,qa.junit_counts(xml))['complete']


def test_real_early_exit_and_deselection_detected(tmp_path):
    f=tmp_path/'test_example.py';f.write_text('def test_fail(): assert False\ndef test_ok(): pass\n')
    name='python_batch_001';cases=tmp_path/(name+'.cases.json');xml=tmp_path/(name+'.xml')
    cmd=[sys.executable,'-m','pytest','-q','-p','scripts.qa_case_receipt','--tp-case-receipt='+str(cases),'--junitxml='+str(xml),str(f)]
    env=isolated_env(qa.ROOT,tmp_path/'home')
    r=qa.command_stage(name=name,command=cmd+['-x'],output=tmp_path,seconds=30,env=env)
    assert r['status']=='failed' and len(r['case_evidence']['missing'])==1
    r=qa.command_stage(name=name,command=cmd+['-k','test_ok'],output=tmp_path,seconds=30,env=env)
    assert r['status']=='failed' and r['reason']=='case_membership_incomplete' and r['case_evidence']['deselected']==1


def test_report_lock_is_process_exclusive_and_released(tmp_path):
    target=tmp_path/'receipt.json'
    script='from scripts.qa_isolation import report_lock,ReportBusy;import sys\ntry:\n with report_lock(sys.argv[1]): pass\nexcept ReportBusy: sys.exit(7)'
    with report_lock(target):
        assert subprocess.run([sys.executable,'-c',script,str(target)],cwd=qa.ROOT,timeout=10).returncode==7
    assert subprocess.run([sys.executable,'-c',script,str(target)],cwd=qa.ROOT,timeout=10).returncode==0


def test_second_interrupt_preserves_later_verified_batches(tmp_path,monkeypatch):
    root=tmp_path/'source';(root/'docs').mkdir(parents=True);manifest=root/'docs/RELEASE_MANIFEST.json';manifest.write_text('{"version":"test"}')
    output=tmp_path/'qa-run-test';output.mkdir();target=tmp_path/'receipt.json'
    monkeypatch.setattr(qa,'ROOT',root);monkeypatch.setattr(qa,'environment_fingerprint',lambda:'same')
    plan=[('source_integrity',['a'],1,False),('python_batch_001',['b'],1,False),('node_frontend',['c'],1,False)]
    monkeypatch.setattr(qa,'make_plan',lambda *args:plan)
    original_mkdtemp=qa.tempfile.mkdtemp
    monkeypatch.setattr(qa.tempfile,'mkdtemp',lambda *a,**kw:str(output) if kw.get('prefix')=='qa-run-' else original_mkdtemp(*a,**kw))
    args=SimpleNamespace(scope='all',batch_size=12,physical=False,browser_smoke=False,resume=False)
    def execute(name,command,output,**kw):
        log=output/(name+'.log');log.write_text('ok')
        return {'name':name,'command':command,'status':'failed' if name=='python_batch_001' else 'passed','exit_code':1 if name=='python_batch_001' else 0,'log':log.name,'log_sha256':qa.sha_file(log)}
    monkeypatch.setattr(qa,'command_stage',execute)
    assert qa.run_locked(args,target,manifest)==1
    args.resume=True
    def interrupt(name,**kw):
        if name=='python_batch_001': raise KeyboardInterrupt
        assert name!='node_frontend'
        return execute(name,**kw)
    monkeypatch.setattr(qa,'command_stage',interrupt)
    with pytest.raises(KeyboardInterrupt):qa.run_locked(args,target,manifest)
    report=json.loads(target.read_text());assert report['status']=='in_progress'
    assert any(r['name']=='node_frontend' and r['reused'] for r in report['stages'])


def test_full_plan_does_not_stop_after_six_failures(tmp_path):
    batches=[cmd for name,cmd,*_ in qa.make_plan('all',12,tmp_path,False) if name.startswith('python_batch_')]
    assert batches and all('--maxfail=6' not in c and '-x' not in c and any(arg.startswith('--tp-case-receipt=') for arg in c) for c in batches)
