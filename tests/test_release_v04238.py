"""Actual process interruption and scoped BI source contracts."""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
import pytest
from scripts import qa_release as qa
from scripts.qa_isolation import isolated_env

@pytest.mark.skipif(os.name != 'posix', reason='POSIX process group test; Windows requires target machine')
def test_qa_interrupt_kills_stage_and_descendant(tmp_path):
    pidfile = tmp_path / 'descendant.pid'
    marker = tmp_path / 'should_not_exist'
    stage = tmp_path / 'stage.py'
    payload = f'import time;from pathlib import Path;time.sleep(5);Path({str(marker)!r}).touch()'
    stage.write_text('import subprocess,sys,time\nfrom pathlib import Path\n'
                     f'child=subprocess.Popen([sys.executable,"-c",{payload!r}])\n'
                     'Path(sys.argv[1]).write_text(str(child.pid))\ntime.sleep(60)\n')
    runner = (
        'import sys,signal;from pathlib import Path;from scripts.qa_release import command_stage\n'
        'def interrupt(*_): raise KeyboardInterrupt\n'
        'signal.signal(signal.SIGTERM,interrupt)\n'
        'try:\n command_stage(name="interrupt_test",command=[sys.executable,sys.argv[1],sys.argv[2]],output=Path(sys.argv[3]),seconds=60)\n'
        'except KeyboardInterrupt: sys.exit(130)\n'
    )
    proc = subprocess.Popen([sys.executable, '-c', runner, str(stage), str(pidfile), str(tmp_path)],
                            cwd=qa.ROOT, env=isolated_env(qa.ROOT, tmp_path/'home'), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 10
        while not pidfile.exists() and time.monotonic() < deadline:
            if proc.poll() is not None: pytest.fail(proc.stderr.read().decode())
            time.sleep(.03)
        assert pidfile.exists()
        descendant=int(pidfile.read_text())
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=10) == 130
        # A terminated descendant can briefly be a zombie while awaiting reaping.
        import psutil
        end = time.monotonic()+4
        while time.monotonic()<end:
            if not psutil.pid_exists(descendant): break
            try:
                if psutil.Process(descendant).status()==psutil.STATUS_ZOMBIE: break
            except psutil.NoSuchProcess: break
            time.sleep(.05)
        else: pytest.fail('QA descendant still alive')
        assert not marker.exists()
    finally:
        if proc.poll() is None:
            proc.kill();proc.wait(timeout=10)
        if pidfile.exists():
            try: os.kill(int(pidfile.read_text()),signal.SIGKILL)
            except ProcessLookupError: pass


def test_scoped_bi_application_calls_and_bundle_contract():
    static=qa.ROOT/'src/timepilot/static'
    for name in ('native-bi','project-bi-ui','data-assets-ui','feature-perspective-bridge','modeling-ui','result-workbench-ui'):
        source=(static/(name+'.js')).read_text()
        assert 'TimePilotPerspectiveLoader.claim(' in source
        assert 'TimePilotPerspectiveLoader.load(' not in source
    loader=(static/'perspective-loader.js').read_text()
    assert 'active!==token' in loader and 'ownerCheck:check' in loader
    main=(qa.ROOT/'frontend/native-bi/src/main.js').read_text()
    assert 'options.ownerCheck?.()' in main and 'container.isConnected===false' in main
