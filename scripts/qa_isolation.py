"""Disposable QA environment and an OS-released exclusive report lock."""
from __future__ import annotations
import os
import sys
from contextlib import contextmanager
from pathlib import Path


class ReportBusy(RuntimeError):
    pass


def isolated_env(root, home, *, environment=None):
    """Never inherit the production DB, service settings or pytest filters."""
    original = os.environ if environment is None else environment
    allowed = {'TIMEPILOT_CHROME_PATH', 'TIMEPILOT_BROWSER_HEADLESS'}
    env = {k: v for k, v in original.items()
           if (not k.upper().startswith('TIMEPILOT_') or k.upper() in allowed)
           and k.upper() not in {'DATABASE_URL', 'PYTEST_ADDOPTS', 'PYTEST_PLUGINS',
                                'PYTEST_XDIST_WORKER', 'PYTEST_XDIST_WORKER_COUNT'}}
    env.update(TIMEPILOT_HOME=str(Path(home).resolve()), TIMEPILOT_OFFLINE='1',
               TIMEPILOT_HOST='127.0.0.1', TIMEPILOT_ENTERPRISE_MODE='0',
               TIMEPILOT_LOCAL_MODE='1', TIMEPILOT_AUTO_BUILD_BI='0',
               PYTHONPATH=os.pathsep.join(str(Path(root)/p) for p in ('src','tests','scripts')),
               PYTHONUNBUFFERED='1', PYTEST_DISABLE_PLUGIN_AUTOLOAD='1')
    return env


@contextmanager
def report_lock(path):
    """Persistent lock file; OS releases ownership even after process death."""
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(path.name + '.lock').open('a+b') as handle:
        if os.name == 'nt':
            import msvcrt
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b'0'); handle.flush()
            handle.seek(0)
            try: msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc: raise ReportBusy('Report already in use: ' + str(path)) from exc
        else:
            import fcntl
            try: fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc: raise ReportBusy('Report already in use: ' + str(path)) from exc
        try:
            yield
        finally:
            if os.name == 'nt':
                handle.seek(0); msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
