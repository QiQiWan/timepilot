"""v0.41.5 source-only release gate: signed typed data -> real model training.

No external downloads, npm install, database reset, or model predictions simulated.
Legacy v0.40.6 regression gate is kept as a separate real-run stage.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=Path, default=Path('reports/v0415/source_receipt.json'))
    parser.add_argument('--skip-legacy', action='store_true',
                        help='Targeted development verification only; not a full release')
    args = parser.parse_args()
    target = args.out if args.out.is_absolute() else ROOT / args.out
    target.parent.mkdir(parents=True, exist_ok=True)
    result = {'version': '0.41.5', 'utc': datetime.now(timezone.utc).isoformat(),
              'scope': 'source-only', 'status': 'in_progress', 'stages': []}

    def save() -> None:
        staged = target.with_suffix(target.suffix + '.pending')
        staged.write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        os.replace(staged, target)

    def stage(name: str, args_: list[str], max_seconds: int) -> bool:
        started = time.monotonic()
        entry = {'name': name, 'status': 'in_progress'}
        result['stages'].append(entry)
        save()
        try:
            with tempfile.TemporaryFile(mode='w+b') as log:
                process = subprocess.Popen(args_, cwd=ROOT, stdout=log,
                    stderr=subprocess.STDOUT, start_new_session=os.name == 'posix',
                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == 'nt' else 0)
                expired = False
                try:
                    process.wait(timeout=max_seconds)
                except subprocess.TimeoutExpired:
                    expired = True
                    if os.name == 'posix':
                        try: os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError: pass
                    elif os.name == 'nt':
                        try:
                            subprocess.run(['taskkill','/PID',str(process.pid),'/T','/F'],
                                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                           timeout=8,check=False)
                        except (OSError, subprocess.TimeoutExpired): process.kill()
                    try: process.wait(timeout=8)
                    except subprocess.TimeoutExpired: pass
                log.flush()
                log.seek(0, os.SEEK_END)
                size = log.tell()
                log.seek(max(0,size-5000))
                entry.update({'exit_code': process.returncode,
                    'status': 'blocked' if expired else 'passed' if process.returncode == 0
                    else 'failed', 'output_tail':log.read().decode('utf-8','replace')})
                if expired: entry['reason'] = 'task_process_tree_timeout'
        except OSError as exc:
            entry.update({'status':'blocked','reason':type(exc).__name__ + ': ' + str(exc)})
        entry['seconds'] = round(time.monotonic()-started,2)
        save()
        print(f'[v0.41.5] {name}: {entry["status"]} ({entry["seconds"]}s)', flush=True)
        return entry['status'] == 'passed'

    passed = stage('signed_source_and_version',
        [sys.executable,'scripts/verify_installation.py','--source-only','--strict-extra'],75)
    if passed:
        passed = stage('data_semantics_pit_api_and_real_sklearn_training',
            [sys.executable,'-m','pytest','-q',
             'tests/test_data_foundation_v0410.py','tests/test_data_foundation_v0411.py',
             'tests/test_data_foundation_v0412.py','tests/test_data_foundation_v0413.py',
             'tests/test_data_foundation_v0414.py', 'tests/test_data_foundation_v0415.py',
             'tests/test_data_foundation_relation_quality_v0413.py',
             'tests/test_data_foundation_generator_v0413.py',
             'tests/test_featurelab322_docs.py','tests/test_data_governance_v020.py',
             'tests/test_generic_data_workflow_v016.py','tests/test_model_task_contract_v0390.py'],300)
    if passed:
        files = sorted(str(p.relative_to(ROOT)) for p in
                       (ROOT/'frontend/native-bi/tests').glob('*.test.mjs'))
        passed = stage('all_node_frontend_and_new_ux',
            ['node','--test','--test-concurrency=4',*files],125)
    if passed:
        passed = stage('deterministic_multi_shape_synthetic_sources',
            [sys.executable,'scripts/generate_data_foundation_cases_v0413.py',
             '--out',str(target.parent/'synthetic_data')],45)
    if passed and not args.skip_legacy:
        passed = stage('legacy_training_resources_and_synthetic_model_regression',
            [sys.executable,'scripts/release_gate_v0406.py','--mode','source',
             '--out',str(target.parent/'legacy_model_gate.json')],1500)
    if args.skip_legacy and passed:
        result['status'] = 'partial'
        result['scope_warning'] = 'Legacy real model training gate was explicitly skipped'
    else:
        result['status'] = 'passed' if passed else ('blocked' if any(
            s['status'] == 'blocked' for s in result['stages']) else 'failed')
    save()
    return 0 if result['status']=='passed' else 2 if result['status'] in ('partial','blocked') else 1


if __name__ == '__main__':
    raise SystemExit(main())
