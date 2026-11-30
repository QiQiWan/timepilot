"""Reproducible synthetic industrial acceptance and honest release gate.

Runs real Python model/HTTP tests, all Node tests, an optional *mocked-API*
Chromium DOM smoke, and a separately recorded native runtime preflight.
Does not approve Windows/macOS or native BI on a Linux development container.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
PYTEST = [
    'tests/test_industrial_acceptance_v0419.py',
    'tests/test_taskview_direct_pit.py',
    'tests/test_scale_factory.py',
    'tests/test_scale_taskview.py',
    'tests/test_physical_data_gate.py',
    'tests/test_data_foundation_v0418.py',
    'tests/test_data_foundation_v0417.py',
    'tests/test_data_foundation_v0416.py',
    'tests/test_data_foundation_v0413.py',
    'tests/test_data_foundation_relation_quality_v0413.py',
    'tests/test_data_foundation_generator_v0413.py',
]


def execute(label: str, command: list[str], base: Path, env: dict) -> dict:
    output = base / f'{label}.txt'
    try:
        with output.open('w', encoding='utf-8') as stream:
            proc = subprocess.run(command, cwd=ROOT, env=env, stdout=stream,
                                  stderr=subprocess.STDOUT, timeout=360, check=False)
        status = 'passed' if proc.returncode == 0 else 'blocked' if proc.returncode == 2 and label in ('preflight', 'real_chromium', 'native_physical') else 'failed'
        code = proc.returncode
    except subprocess.TimeoutExpired:
        status, code = 'failed', 124
        with output.open('a', encoding='utf-8') as stream:
            stream.write('\nTIMEOUT (360s)\n')
    except OSError as error:
        status, code = 'blocked', 127
        output.write_text(f'{type(error).__name__}: {error}\n', encoding='utf-8')
    return {'status': status, 'returncode': code, 'command': command,
            'log_file': str(output.resolve())}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--fixtures-dir', type=Path)
    parser.add_argument('--skip-browser', action='store_true')
    parser.add_argument('--stress', action='store_true', help='Generate and independently verify 20k, 100k and 1m synthetic records')
    args = parser.parse_args()
    target = args.out.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    base = target.parent
    fixtures = args.fixtures_dir.resolve() if args.fixtures_dir else base / 'fixtures'
    env = os.environ.copy()
    env['PYTHONPATH'] = os.pathsep.join([str(ROOT / 'src'), str(ROOT / 'tests')])
    checks = {}
    checks['integrity'] = execute('integrity', [sys.executable, str(ROOT / 'scripts/verify_installation.py'), '--source-only', '--strict-extra'], base, env)
    checks['scale_factory'] = execute('scale_factory', [sys.executable,
        str(ROOT / 'scripts/generate_scale_data.py'), '--out', str(base / 'scale'),
        '--rows', *(['20000', '100000', '1000000'] if args.stress else ['20000'])], base, env)
    checks['scale_taskview'] = (execute('scale_taskview', [sys.executable,
        str(ROOT / 'scripts/accept_scale_taskview.py'), '--input', str(base / 'scale'),
        '--rows', '20000', '--out', str(base / 'scale_taskview.json')], base, env)
        if checks['scale_factory']['status'] == 'passed'
        else {'status':'blocked', 'reason':'Scale fixture missing'})
    checks['native_physical'] = (execute('native_physical', [sys.executable,
        str(ROOT / 'scripts/physical_data_gate.py'), '--csv', str(base / 'scale/device_panel_20000.csv'),
        '--column', 'produced_units', '--out', str(base / 'native_physical.json'),
        '--require-bundle'], base, env) if checks['scale_factory']['status'] == 'passed'
        else {'status':'blocked', 'reason':'Scale data generation failed'})
    checks['generator'] = execute('generator', [sys.executable, str(ROOT / 'scripts/generate_industrial_cases_v0419.py'), '--out', str(fixtures)], base, env)
    if checks['generator']['status'] == 'passed':
        tests = [sys.executable, '-m', 'pytest', '-q', '-rs', '--junitxml=' + str(base / 'python_junit.xml'), *PYTEST]
        checks['python'] = execute('python', tests, base, env)
        junit_file = base / 'python_junit.xml'
        if junit_file.exists():
            try:
                suite = ElementTree.parse(junit_file).getroot().find('testsuite')
                checks['python']['counts'] = {key: int(suite.attrib.get(key, 0)) for key in ('tests', 'failures', 'errors', 'skipped')}
            except (OSError, ValueError, AttributeError, ElementTree.ParseError) as error:
                checks['python']['junit_read_error'] = str(error)
    else:
        checks['python'] = {'status': 'blocked', 'reason': 'Generator failed'}
    node_tests = sorted((ROOT / 'frontend/native-bi/tests').glob('*.test.mjs'))
    checks['node'] = execute('node', ['node', '--test', '--test-concurrency=4', *[str(file) for file in node_tests]], base, env)
    node_text = (base / 'node.txt').read_text(encoding='utf-8', errors='replace')
    for label, pattern in [('tests', r'(?:^|\n)[^\n]*\btests\s+(\d+)'),
                           ('pass', r'(?:^|\n)[^\n]*\bpass\s+(\d+)'),
                           ('fail', r'(?:^|\n)[^\n]*\bfail\s+(\d+)')]:
        found = re.findall(pattern, node_text)
        if found:
            checks['node'][label] = int(found[-1])
    if args.skip_browser:
        checks['browser_mock'] = {'status': 'not_run', 'reason': 'Explicitly skipped optional mocked-API DOM smoke'}
    else:
        checks['browser_mock'] = execute('browser_mock', [sys.executable, str(ROOT / 'scripts/browser_smoke_v0414.py')], base, env)
    checks['preflight'] = execute('preflight', [sys.executable, str(ROOT / 'scripts/target_runtime_preflight.py'), '--out', str(base / 'native_preflight.json')], base, env)
    native = json.loads((base / 'native_preflight.json').read_text(encoding='utf-8')) if (base / 'native_preflight.json').exists() else {}
    primary = [checks['integrity']['status'],checks['generator']['status'],
               checks['scale_factory']['status'], checks['scale_taskview']['status'],
               checks['python']['status'], checks['node']['status']]
    if (checks['python'].get('status') == 'passed' and
            (checks['python'].get('counts', {}).get('tests', 0) == 0 or
             checks['python'].get('counts', {}).get('failures', 0) or
             checks['python'].get('counts', {}).get('errors', 0))):
        checks['python']['status'] = 'failed'
        checks['python']['reason'] = 'JUnit receipt empty or reports failures despite process exit status'
    if (checks['node'].get('status') == 'passed' and
            (checks['node'].get('tests', 0) == 0 or
             checks['node'].get('fail', 0) or
             checks['node'].get('tests') != checks['node'].get('pass'))):
        checks['node']['status'] = 'failed'
        checks['node']['reason'] = 'Node test counters absent or inconsistent'
    primary = [checks['integrity']['status'],checks['generator']['status'],
               checks['scale_factory']['status'], checks['scale_taskview']['status'],
               checks['python']['status'], checks['node']['status']]
    if ('failed' in primary or checks['native_physical']['status'] == 'failed' or
            checks['browser_mock']['status'] == 'failed' or checks['preflight']['status'] == 'failed'):
        status = 'failed'
    elif all(x == 'passed' for x in primary):
        status = 'partial'
        # Even a passing Linux mock browser/native preflight does not certify Windows/macOS.
    else:
        status = 'blocked'
    signature = ROOT / 'docs/RELEASE_MANIFEST.json'
    signed = signature.is_file()
    report = {
        'schema_version': 'tp-release-gate-1.1',
        'version': tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))['project']['version'],
        'status': status,
        'created_utc': datetime.now(timezone.utc).isoformat(),
        'source_manifest_sha256': hashlib.sha256(signature.read_bytes()).hexdigest() if signed else None,
        'synthetic_manifest_sha256': hashlib.sha256((fixtures / 'MANIFEST.json').read_bytes()).hexdigest() if (fixtures / 'MANIFEST.json').exists() else None,
        'checks': checks,
        'native_checks': native.get('checks', {}),
        'native_physical_parquet_duckdb': checks['native_physical']['status'],
        'synthetic_compiler_20k': checks['scale_taskview']['status'],
        'scale_sizes_requested': [20000, 100000, 1000000] if args.stress else [20000],
        'production_release_approved': False,
        'native_bi_e2e': 'not_run',
        'real_browser_http_e2e': 'not_executed_by_this_gate',
        'explanation': 'Real model/HTTP, fixed synthetic oracles and source checks can pass; native BI JS/WASM and Windows/macOS offline E2E are independent gates.',
    }
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'status': status, 'checks': {k: v['status'] for k, v in checks.items()},
                      'python': checks['python'].get('counts'),
                      'node': {k: checks['node'].get(k) for k in ('tests','pass','fail')}}, ensure_ascii=False))
    return 1 if status == 'failed' else 2 if status == 'blocked' else 0


if __name__ == '__main__':
    sys.exit(main())
