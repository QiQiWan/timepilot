"""Parallel QA dispatch, real subprocess isolation and evidence semantics."""
import json
import sys
import subprocess
import time
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace

import pytest
from scripts import qa_release as qa


def test_parallel_batches_real_execution_failure_and_resume(tmp_path, monkeypatch):
    root=qa.ROOT
    manifest=tmp_path/'manifest.json';manifest.write_text('{"version":"test"}')
    target=tmp_path/'receipt.json'
    flag=tmp_path/'allow-third'; markers=tmp_path/'markers';markers.mkdir()
    files=[]
    for i in (1,2,3):
        f=tmp_path/f'test_parallel_{i}.py';files.append(f)
        f.write_text('import os,time\nfrom pathlib import Path\n'
            f'def test_worker(tmp_path):\n folder=Path({str(markers)!r})\n'
            ' assert not tmp_path.is_relative_to(Path(os.environ["TIMEPILOT_HOME"]))\n'
            f' (folder/"{i}").write_text(os.environ["TIMEPILOT_HOME"])\n'
            ' assert os.environ["OMP_NUM_THREADS"]=="1"\n'
            + (f' end=time.monotonic()+20\n while not (folder/"{3-i}").exists() and time.monotonic()<end: time.sleep(.05)\n assert (folder/"{3-i}").exists()\n' if i<3 else f' assert Path({str(flag)!r}).exists()\n'))
    def plan(scope,batch_size,output,physical,browser):
        rows=[('source_integrity',[sys.executable,'-c','pass'],10,False)]
        for i,f in enumerate(files,1):
            n=f'python_batch_{i:03}'
            rows.append((n,[sys.executable,'-m','pytest','-q','-p','no:cacheprovider','-p','scripts.qa_case_receipt',
                 '--tp-case-receipt='+str(output/(n+'.cases.json')),'--junitxml='+str(output/(n+'.xml')),str(f)],45,False))
        return rows
    monkeypatch.setattr(qa,'make_plan',plan);monkeypatch.setattr(qa,'environment_fingerprint',lambda:'test')
    args=SimpleNamespace(scope='all',batch_size=1,workers=2,physical=False,browser_smoke=False,resume=False)
    assert qa.run_locked(args,target,manifest)==1
    r=json.loads(target.read_text());stages={s['name']:s for s in r['stages']}
    assert stages['python_batch_001']['status']==stages['python_batch_002']['status']=='passed'
    third=stages['python_batch_003'];assert third['status']=='failed'
    assert third['case_evidence']['membership_complete'] and not third['case_evidence']['complete']
    assert r['progress']['terminal_members']==3 and r['summary']['python_failed']==1
    assert len({p.read_text() for p in markers.iterdir()})==3
    flag.touch();args.resume=True
    assert qa.run_locked(args,target,manifest)==0
    r=json.loads(target.read_text());stages={s['name']:s for s in r['stages']}
    assert stages['python_batch_001']['reused'] and stages['python_batch_002']['reused']
    assert stages['python_batch_003']['status']=='passed' and not r['target_release_approved']


def test_parallel_cancel_stops_actual_child(tmp_path):
    event=Event();marker=tmp_path/'started';late=tmp_path/'late';errors=[]
    payload=f'import time;from pathlib import Path;Path({str(marker)!r}).touch();time.sleep(30);Path({str(late)!r}).touch()'
    def run():
        try:qa.command_stage(name='cancel',command=[sys.executable,'-c',payload],output=tmp_path,seconds=60,cancel_event=event)
        except BaseException as exc:errors.append(type(exc).__name__)
    worker=Thread(target=run);worker.start()
    try:
        deadline=time.monotonic()+10
        while not marker.exists() and time.monotonic()<deadline:time.sleep(.03)
        assert marker.exists()
    finally:
        event.set();worker.join(10)
    assert not worker.is_alive() and errors==['CancelledError'] and not late.exists()
