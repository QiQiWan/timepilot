"""Statistical scores are fitted only within actual training folds."""
import json
import numpy as np
import pytest
from scipy import stats
from timepilot.feature_contracts import QualitySelectionPolicy
from timepilot.feature_selection import select_training_features,RANK_METHODS
from timepilot.feature_evaluation import _evaluate_matrix
from test_featurelab29_selection_and_search import fixture,protocol,contract


def test_nonlinear_mi_and_scope():
    rng=np.random.default_rng(11);x=np.linspace(-3,3,801);y=x*x+rng.normal(0,.03,len(x));base=rng.normal(size=len(x));noise=rng.normal(size=len(x))
    a=np.column_stack([base,x,noise]);names=['nonlinear','noise'];policy=QualitySelectionPolicy(rank_method='mutual_information',max_selected=1)
    r=select_training_features(a,y,['raw'],names,policy,task_type='regression')
    assert r['selected_features']==['nonlinear'];assert r['ranks'][0]['association_evidence']['score']>1
    assert abs(np.corrcoef(x,y)[0,1])<.01
    assert r['scope']=='outer_training_fold_only';assert r['ranks'][0]['train_target_abs_corr'] is None
    assert r==select_training_features(a,y,['raw'],names,policy,task_type='regression')
    json.dumps(r,allow_nan=False)


def test_rank_and_f_oracles():
    rng=np.random.default_rng(5);x=rng.normal(size=200);y=x**3+rng.normal(size=200);base=rng.normal(size=200)
    a=np.column_stack([base,x])
    for method,expected in [('spearman',abs(stats.spearmanr(x,y).statistic)),('f_score',(np.corrcoef(x,y)[0,1]**2)*198/(1-np.corrcoef(x,y)[0,1]**2))]:
        result=select_training_features(a,y,['base'],['x'],QualitySelectionPolicy(rank_method=method),task_type='regression')
        evidence=result['ranks'][0]['association_evidence'];assert evidence['score']==pytest.approx(expected);assert evidence['n']==200


def test_chi_square_only_exact_binary_and_expected_counts():
    y=np.r_[np.zeros(50),np.ones(50)];x=np.r_[np.zeros(40),np.ones(10),np.zeros(15),np.ones(35)];rng=np.random.default_rng(4)
    a=np.column_stack([rng.normal(size=100),x,rng.normal(size=100),np.r_[1.,np.zeros(99)]])
    r=select_training_features(a,y,['base'],['flag','measurement','rare'],QualitySelectionPolicy(rank_method='chi_square_binary'),task_type='binary_classification')
    assert r['selected_features']==['flag']
    assert r['ranks'][0]['association_evidence']['score']==pytest.approx(stats.chi2_contingency([[40,15],[10,35]],correction=False).statistic)
    assert {q['reason'] for q in r['rejected']}=={'requires_exact_binary_feature_and_label','sparse_expected_cells'}
    with pytest.raises(ValueError,match='二分类'):select_training_features(a,y,['base'],['flag','measurement','rare'],QualitySelectionPolicy(rank_method='chi_square_binary'),task_type='regression')


def test_real_outer_training_folds_and_validation_mutation():
    frame=fixture(240);p=protocol();p=p.model_copy(update={'selection':QualitySelectionPolicy(rank_method='mutual_information',max_selected=2,min_pair_observations=12)})
    cols=['derived_signal','duplicate_pressure','constant_candidate']
    def run(data):return _evaluate_matrix(data,['pressure','temperature'],cols,p.task,p,contract(data),source_sha256='f'*64,spec_sha256='a'*64)
    r=run(frame);assert len(r['folds'])==2
    for fold in r['folds']:
        assert fold['training_feature_selection']['scope']=='outer_training_fold_only'
        assert 'derived_signal' in fold['training_feature_selection']['selected_features']
        assert fold['metrics']['selected_features']['average_precision'] is not None
    changed=frame.copy();changed.loc[200:,cols[0]]*=1e5;changed.loc[200:,'label']=1-changed.loc[200:,'label']
    again=run(changed)
    assert r['folds'][0]['training_feature_selection']==again['folds'][0]['training_feature_selection']
    assert all(not m['p_values'] for m in RANK_METHODS.values())


def test_rare_discrete_mi_is_not_silently_scored_on_subset():
    rng=np.random.default_rng(13);n=100;rare=np.r_[1.,np.zeros(n-1)];base=rng.normal(size=n);y=rng.normal(size=n)
    r=select_training_features(np.column_stack([base,rare]),y,['base'],['rare'],QualitySelectionPolicy(rank_method='mutual_information'),task_type='regression')
    assert r['selected_features']==[] and r['rejected'][0]['reason']=='rare_binary_support'
