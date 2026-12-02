from pathlib import Path

from scripts.release_integrity import check_tree

ROOT = Path(__file__).resolve().parents[1]


def test_v04244_release_manifest_is_complete_and_consistent():
    issues, manifest = check_tree(ROOT)
    assert manifest is not None
    assert tuple(int(part) for part in manifest['version'].split('.')) >= (0, 42, 44)
    assert not issues, '\n'.join(issues)
    required = {
        'src/timepilot/model_runtime/runner.py',
        'src/timepilot/model_runtime/providers.py',
        'src/timepilot_model_sdk/__init__.py',
        'src/timepilot/static/model-hub-ui.js',
        'src/timepilot/data_foundation/model_jobs.py',
        'src/timepilot/model_runtime/supervisor.py',
        'tests/test_model_hub_v04244.py',
        'examples/model_package_torch/artifacts/mlp_state.pt',
    }
    assert required.issubset(manifest['files'])
