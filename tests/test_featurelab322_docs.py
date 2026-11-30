"""Current functional documents, local links and exact registry parity."""
from pathlib import Path
import re,json,sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from export_feature_catalog import catalog
CURRENT={'DOCUMENT_INDEX.md','CURRENT_USER_GUIDE.md','ARCHITECTURE.md','DATA_CONTRACT.md',
         'FEATURE_ENGINEERING.md','API.md','BI_USER_GUIDE_CN.md','DEPLOYMENT.md','ACCEPTANCE.md',
         'FILE_TREE.md','THIRD_PARTY_COMPONENTS.md','BUSINESS_PREDICTION_CASES.md','CONTINUOUS_FORECASTS.md'}


def test_current_docs_are_discoverable_and_consolidated():
    assert {p.relative_to(ROOT/'docs').as_posix() for p in (ROOT/'docs').rglob('*.md')}==CURRENT
    index=(ROOT/'docs/DOCUMENT_INDEX.md').read_text(encoding='utf-8')
    for name in CURRENT-{'DOCUMENT_INDEX.md'}:
        assert name in index
        assert len((ROOT/'docs'/name).read_text(encoding='utf-8'))>250
    assert 'docs/FEATURE_ENGINEERING.md' in (ROOT/'README.md').read_text(encoding='utf-8')


def test_docs_have_no_missing_relative_links():
    broken=[]
    for p in [ROOT/'README.md',*(ROOT/'docs').rglob('*.md')]:
        for match in re.finditer(r'(?<!!)\[[^]\n]+\]\(([^)\n]+)\)',p.read_text(encoding='utf-8')):
            target=match.group(1).strip().split(' ')[0].split('#')[0].split('?')[0]
            if not target or re.match(r'^(?:https?://|mailto:|/|#|data:)',target):continue
            if not (p.parent/target).resolve().exists():broken.append(f'{p.relative_to(ROOT)}: {target}')
    assert not broken,'\n'.join(broken)


def test_current_feature_catalog_and_acceptance():
    actual=catalog();stored=json.loads((ROOT/'docs/FEATURE_METHODS.json').read_text(encoding='utf-8'))
    assert stored==actual
    text=(ROOT/'docs/FEATURE_ENGINEERING.md').read_text(encoding='utf-8')
    for name in actual['taskview_operations']+ [o['operator_id'] for o in actual['featurelab_operators']]:
        assert f'`{name}`' in text,name
    assert all(f'`{fn}`' in text for fn in actual['safe_formula_functions'])
    assert all(f"`{method['id']}`" in text for method in actual['statistical_tests'])
    from typing import get_args
    from timepilot.feature_contracts import QualitySelectionPolicy
    assert {r['id'] for r in actual['training_fold_rank_methods']}==set(get_args(QualitySelectionPolicy.model_fields['rank_method'].annotation))
    for method in actual['temporal_diagnostics']+actual['training_fold_rank_methods']+actual['sequence_models']+actual['sequence_spectral_features']:
        assert f"`{method['id']}`" in text,method['id']
    assert set(x['id'] for x in actual['causal_window_statistics'])<=set(actual['taskview_operations'])
    assert '生产发行状态保持阻断' in (ROOT/'README.md').read_text(encoding='utf-8')
