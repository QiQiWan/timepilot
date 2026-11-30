"""Build the offline Perspective browser component without touching the Python env.

The build is staged and checked before replacing the previously released assets.
The old working bundle remains available if npm or Vite fails.
"""
from __future__ import annotations

import json
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# Direct importlib loading of this script (build QA) does not add scripts/ to sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from npm_runtime import npm_argv

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / 'frontend' / 'native-bi'
OUTPUT = ROOT / 'src' / 'timepilot' / 'static' / 'native-bi'


def main() -> int:
    if not shutil.which('npm'):
        print('ERROR: npm unavailable; install Node.js 24 on the build machine.', file=sys.stderr)
        return 2
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    lock = FRONTEND / 'package-lock.json'
    package = json.loads((FRONTEND / 'package.json').read_text(encoding='utf-8'))
    wanted = {**package.get('dependencies', {}), **package.get('devDependencies', {})}

    def node_modules_current() -> bool:
        if not (FRONTEND / 'node_modules').is_dir():
            return False
        try:
            check = subprocess.run(npm_argv('ls', '--depth=0', '--json'), cwd=FRONTEND,
                                   text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   timeout=35)
            if check.returncode != 0:
                return False
            actual = json.loads(check.stdout).get('dependencies', {})
            return all(actual.get(name, {}).get('version') == version
                       for name, version in wanted.items())
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return False

    from npm_lock_health import lock_issues
    problems = lock_issues(FRONTEND)
    if problems:
        print('ERROR: Native Perspective build requires a valid package-lock.json: '+ '; '.join(problems[:4]),file=sys.stderr)
        return 2
    lock_digest = hashlib.sha256(lock.read_bytes()).hexdigest()
    # Matching top-level versions is insufficient: stale transitive packages
    # could produce a bundle that claims the wrong lock digest. Every NEW
    # build must run a real clean npm ci. Existing verified bundles are reused
    # by setup_native_bi, not rebuilt.
    if os.environ.get('TIMEPILOT_SKIP_NPM_INSTALL') == '1':
        print('ERROR: New build requires clean npm ci; reuse a verified bundle or permit offline cache installation.',file=sys.stderr)
        return 2
    offline = os.environ.get('TIMEPILOT_OFFLINE','').strip().lower() in ('1','true','yes')
    command = npm_argv('ci', '--no-audit', '--no-fund', *(['--offline'] if offline else []))
    print('Installing/verifying pinned Perspective frontend packages...', flush=True)
    try:
        completed = subprocess.run(command, cwd=FRONTEND, check=False, timeout=600,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f'ERROR: npm dependency install failed: {exc}.', file=sys.stderr)
        return 2
    output = completed.stdout or ''
    if output:
        print(output[-12000:], flush=True)
    if completed.returncode:
        # Separate a broken lock from DNS, permissions and network errors.
        # setup_native_bi will regenerate only for this *specific* case.
        if ('EUSAGE' in output and ('from lock file' in output or
                                    'can only install packages when' in output)):
            print('[BI LOCK INVALID] npm ci rejected the current lock; '
                  'use the isolated clean-lock bootstrap.', file=sys.stderr)
            return 3
        print('ERROR: npm dependency install failed (exit=' +
              str(completed.returncode) + ').', file=sys.stderr)
        return 2
    if not lock.is_file() or hashlib.sha256(lock.read_bytes()).hexdigest() != lock_digest:
        print('ERROR: npm lock changed during clean install; build not published.',file=sys.stderr)
        return 2
    if not node_modules_current():
        print('ERROR: npm completed but top-level installed versions still mismatch package.json.',
              file=sys.stderr)
        return 2

    staging = Path(tempfile.mkdtemp(prefix='.native-bi-staging-', dir=ROOT))
    backup = OUTPUT.parent / '.native-bi-previous'
    swapped = False
    try:
        env = os.environ.copy()
        env['TIMEPILOT_NATIVE_BI_OUTDIR'] = str(staging)
        subprocess.run(npm_argv('run', 'build'), cwd=FRONTEND, env=env, check=True)
        sys.path.insert(0, str(ROOT / 'src'))
        if not lock.is_file() or hashlib.sha256(lock.read_bytes()).hexdigest() != lock_digest:
            raise RuntimeError('npm lock changed during build')
        from timepilot.native_bi_bundle import generate_manifest, bundle_status, frontend_source_hash
        result = generate_manifest(staging, frontend_sha256=frontend_source_hash(FRONTEND))
        status = bundle_status(staging)
        if not status['ready']:
            raise RuntimeError('Native BI bundle validation failed: ' + '; '.join(status['problems']))
        if not (staging / 'perspective-contract.json').is_file():
            raise RuntimeError('Compiled entry module has no verified public export contract')
        if not (staging / 'README.txt').is_file():
            raise RuntimeError('Vite public assets missing: README.txt')

        if backup.exists():
            shutil.rmtree(backup)
        if OUTPUT.exists():
            os.replace(OUTPUT, backup)
        try:
            os.replace(staging, OUTPUT)
            swapped = True
        except Exception:
            if backup.exists():
                os.replace(backup, OUTPUT)
            raise
        if backup.exists():
            shutil.rmtree(backup, ignore_errors=True)
        print(json.dumps({'bundle_ready': True,
                          'file_count': len(result['files']),
                          'output': str(OUTPUT),
                          'status': bundle_status(OUTPUT)}, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f'ERROR: Native BI build not published: {exc}', file=sys.stderr)
        print('The previous bundle was retained. Check Vite output and WASM assets.', file=sys.stderr)
        return 1
    finally:
        if not swapped and staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


if __name__ == '__main__':
    raise SystemExit(main())
