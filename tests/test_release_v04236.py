"""Release evidence and installed-target source rules."""
import json
from pathlib import Path
import sys
from scripts import release_integrity as integrity
from scripts import qa_release as qa


def valid_local_lock(root):
    f=root/'frontend/native-bi';f.mkdir(parents=True)
    (f/'package.json').write_text(json.dumps({'name':'sample','version':'1.0.0','dependencies':{}}))
    path=f/'package-lock.json';path.write_text(json.dumps({'name':'sample','lockfileVersion':3,'packages':{'':{'version':'1.0.0'}}}))
    return path


def test_target_source_exempts_only_valid_local_lock(tmp_path,monkeypatch):
    lock=valid_local_lock(tmp_path)
    manifest={'files':{'frontend/native-bi/package.json':{}},'version':'test'}
    monkeypatch.setattr(integrity,'check_tree',lambda *args,**kw:([],manifest))
    issues,_,digest=integrity.check_target_source(tmp_path)
    assert not issues and digest==integrity.file_sha256(lock)
    (tmp_path/'unexpected.py').write_text('x=1')
    issues,_,digest=integrity.check_target_source(tmp_path)
    assert any('unexpected.py' in x for x in issues)
    lock.write_text('{}')
    issues,_,digest=integrity.check_target_source(tmp_path)
    assert digest is None and issues


def test_target_source_never_exempts_damaged_signed_lock(tmp_path,monkeypatch):
    lock=valid_local_lock(tmp_path);name='frontend/native-bi/package-lock.json'
    manifest={'files':{'frontend/native-bi/package.json':{},name:{}},'version':'test'}
    monkeypatch.setattr(integrity,'check_tree',lambda *args,**kw:(['CHANGED OR DAMAGED FILE: '+name],manifest))
    issues,_,digest=integrity.check_target_source(tmp_path)
    assert digest is None and issues==['CHANGED OR DAMAGED FILE: '+name]


def test_resume_requires_both_hashed_evidence_and_exact_counts(tmp_path):
    name='python_batch_001';cmd=[sys.executable,'-m','pytest'];log=tmp_path/(name+'.log');log.write_text('pass')
    xml=tmp_path/(name+'.xml');xml.write_text('<testsuite tests="3" failures="0" errors="0" skipped="0"/>')
    entry={'name':name,'command':cmd,'status':'passed','exit_code':0,'log':log.name,
           'log_sha256':qa.sha_file(log),'junit_sha256':qa.sha_file(xml),'test_counts':qa.junit_counts(xml)}
    assert qa.reusable_stage(entry,name,cmd,tmp_path)
    for key in ['log_sha256','junit_sha256','test_counts']:
        assert not qa.reusable_stage({k:v for k,v in entry.items() if k!=key},name,cmd,tmp_path)
    xml.write_text('<testsuite tests="4" failures="0" errors="0" skipped="0"/>')
    assert not qa.reusable_stage(entry,name,cmd,tmp_path)


def test_native_failure_is_not_masked_as_missing_dependency(tmp_path):
    r=qa.command_stage(name='physical_data_integrity',command=[sys.executable,'-c','raise SystemExit(1)'],output=tmp_path,seconds=10,blocked_when_unavailable=True)
    assert r['status']=='failed'


def test_qa_independent_stages_continue_and_no_stale_frontend_summary(tmp_path,monkeypatch):
    root=tmp_path/'source';(root/'docs').mkdir(parents=True);(root/'docs/RELEASE_MANIFEST.json').write_text('{"version":"test"}')
    report=tmp_path/'receipt.json';(tmp_path/'node_frontend.log').write_text('# tests 9999\n')
    monkeypatch.setattr(qa,'ROOT',root);monkeypatch.setattr(qa,'environment_fingerprint',lambda:'test')
    monkeypatch.setattr(qa,'make_plan',lambda *a:[('source_integrity',['a'],1,False),('python_batch_001',['b'],1,False),('node_frontend',['c'],1,False)])
    calls=[]
    def stage(name,command,output,**kw):
        calls.append(name);return {'name':name,'command':command,'status':'passed' if name=='source_integrity' else 'failed','exit_code':0 if name=='source_integrity' else 1}
    monkeypatch.setattr(qa,'command_stage',stage);monkeypatch.setattr(sys,'argv',['qa_release.py','--scope','all','--out',str(report)])
    assert qa.main()==1;assert calls==['source_integrity','python_batch_001','node_frontend']
    r=json.loads(report.read_text());assert 'frontend_tests' not in r['summary'];assert r['status']=='failed';assert not r['target_release_approved'];assert Path(r['evidence_directory']).parent==tmp_path


def test_service_command_preserves_target_launcher_boundary():
    from scripts.accept_service_lifecycle import service_command
    assert 'scripts/launcher.py' in service_command(8123,True)
    assert 'scripts/launcher.py' not in service_command(8123,False)
    assert '--no-worker' in service_command(8123,False)
