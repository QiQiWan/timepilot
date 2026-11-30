"""Release-gate evidence regressions; no substitute for native execution."""
import json,sys
from pathlib import Path
from scripts.qa_release import command_stage,focused_files
import scripts.accept_interaction_release as gate


def test_focused_release_includes_latest_reliability_and_interaction():
    assert 'tests/test_release_v04234.py' in focused_files()
    assert 'tests/test_interaction_release_v04235.py' in focused_files()


def test_stale_junit_is_not_accepted(tmp_path):
    path=tmp_path/'python_batch_001.xml';path.write_text('<testsuite tests="3" failures="0" errors="0" skipped="0"/>')
    result=command_stage(name='python_batch_001',command=[sys.executable,'-c','pass'],output=tmp_path,seconds=10)
    assert result['status']=='failed' and not path.exists()


def test_child_report_and_exit_must_agree(tmp_path):
    path=tmp_path/'result.json'
    stage={'name':'sample','status':'passed','exit_code':0}
    assert gate.read_child(stage,path)['status']=='failed'
    path.write_text('{"status":"passed"}');assert gate.read_child(stage,path)['status']=='passed'
    assert gate.read_child({**stage,'status':'failed','exit_code':1},path)['status']=='failed'
    path.write_text('{"status":"blocked"}');assert gate.read_child({**stage,'status':'failed','exit_code':2},path)['status']=='blocked'
    assert gate.read_child(stage,path)['status']=='failed'
    path.write_text('[]');assert gate.read_child(stage,path)['status']=='failed'


def test_gate_keeps_independent_failure_after_dependency_block(tmp_path,monkeypatch):
    monkeypatch.setattr(gate,'checked_source',lambda:{'status':'passed','version':'test'})
    monkeypatch.setattr(gate,'environment_fingerprint',lambda:'test')
    monkeypatch.setattr(gate,'plan',lambda out:[('runtime',[],1,'a.json',False),('browser',[],1,'b.json',False),('native',[],1,'c.json',True)])
    def execute(name,output,**kwargs):
        status,code,file=('blocked',2,'a.json') if name=='runtime' else ('failed',1,'b.json')
        (output/file).write_text(json.dumps({'status':status}));return {'name':name,'status':'failed','exit_code':code}
    monkeypatch.setattr(gate,'command_stage',execute)
    result=gate.run(tmp_path/'receipt.json');assert result['status']=='failed';assert [r['status'] for r in result['stages']]==['blocked','failed','blocked'];assert not result['stages'][2]['executed'];assert not result['production_approved']
