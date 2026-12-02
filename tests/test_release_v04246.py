import json
from pathlib import Path

from scripts.release_integrity import ROOT, check_tree


def test_v04246_cpu_first_model_hub_release_contract():
    manifest = json.loads((ROOT / 'docs/RELEASE_MANIFEST.json').read_text(encoding='utf-8'))
    assert manifest['version'] == '0.42.46'
    required = {
        'src/timepilot/data_foundation/model_bindings.py',
        'tests/test_model_bindings_v04245.py',
        'tests/test_model_hub_v04246.py',
        'scripts/benchmark_model_cpu.py',
        'src/timepilot/model_runtime/benchmark.py',
        'examples/model_package_torch/benchmark-request.json',
        'tests/test_model_runtime_cpu_budget_v04245.py',
        'contracts/data_foundation/model_data_binding.schema.json',
        'contracts/data_foundation/model_binding_job.schema.json',
        'docs/MODEL_HUB_CPU_FIRST.md',
        'src/timepilot/static/model-hub-ui.js',
        'src/timepilot/static/result-workbench-ui.js',
    }
    assert required.issubset(set(manifest['files']))
    issues, checked = check_tree(ROOT, detect_extra=True)
    assert not issues, '\n'.join(issues)
    assert checked['version'] == '0.42.46'
