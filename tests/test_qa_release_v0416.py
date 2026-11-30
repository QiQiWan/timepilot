"""Release gate itself is tested so PASS cannot be emitted on missing evidence."""
from __future__ import annotations

import sys
from pathlib import Path

from scripts.qa_release import all_python_files, command_stage, junit_counts, make_plan


def test_all_python_files_covered_once_in_bounded_full_plan(tmp_path):
    files=all_python_files()
    assert len(files)>=180 and len(files)==len(set(files))
    plan=make_plan('all',13,tmp_path,False)
    collected=[]
    for name,command,_,_ in plan:
        if name.startswith('python_batch_'):
            collected += [part for part in command if part.startswith('tests/test') and part.endswith('.py')]
            assert '--junitxml='+str(tmp_path/(name+'.xml')) in command
    assert collected==files
    assert len(plan)==(len(files)+12)//13+3
    assert not any('physical' in name for name,*_ in plan)


def test_physical_and_browser_gate_do_not_silently_disappear(tmp_path):
    plan=make_plan('focused',12,tmp_path,True,browser_smoke=True)
    steps={name for name,*_ in plan}
    assert {'physical_dependency_preflight','physical_perspective_preflight',
            'physical_data_integrity','physical_pit_parity','physical_prediction_result','chromium_dom_mock_api'} <= steps
    assert next(command for name,command,_,_ in plan if name=='physical_dependency_preflight')[1]=='scripts/target_runtime_preflight.py'


def test_failed_and_blocked_commands_preserve_honest_exit_and_logs(tmp_path):
    failed=command_stage(name='bad',command=[sys.executable,'-c','print("failure");raise SystemExit(4)'],
                         output=tmp_path,seconds=8)
    assert failed['status']=='failed' and failed['exit_code']==4
    assert (tmp_path/'bad.log').read_text().strip()=='failure'
    blocked=command_stage(name='native_missing',command=[sys.executable,'-c','raise SystemExit(3)'],
                          output=tmp_path,seconds=8,blocked_when_unavailable=True)
    assert blocked['status']=='blocked' and blocked['exit_code']==3


def test_missing_junit_receipt_is_not_accepted_as_test_pass(tmp_path):
    checked=command_stage(name='python_batch_001',
                          command=[sys.executable,'-c','print("not a pytest run")'],
                          output=tmp_path,seconds=8)
    assert checked['status']=='failed'
    assert checked['reason']=='junit_receipt_missing'
    assert checked['test_counts']=={}
    assert junit_counts(tmp_path/'no.xml')=={}


def test_hidden_file_recovery_pair_required_even_when_both_files_signed(tmp_path):
    """An individually signed stale hidden-file copy must block a release."""
    from scripts import release_integrity as integrity
    primary = tmp_path / '.env.example'
    backup = tmp_path / 'bootstrap/visible_hidden_config_backup/env_example.txt'
    backup.parent.mkdir(parents=True)
    primary.write_bytes(b'CURRENT=1\n')
    backup.write_bytes(primary.read_bytes())
    # Other pairs absent; isolate the env example from their expected failures.
    assert not any('OUT OF SYNC: .env.example' in x for x in integrity.recovery_pair_issues(tmp_path))
    backup.write_bytes(b'OLD=1\n')
    assert any('HIDDEN RECOVERY OUT OF SYNC: .env.example' in x
               for x in integrity.recovery_pair_issues(tmp_path))
