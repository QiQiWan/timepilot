"""Train-only preprocessing, signed experiment and causal history regressions."""
import csv
import copy
from datetime import datetime,timedelta,timezone
import numpy as np
import pytest
from sklearn.preprocessing import RobustScaler,StandardScaler,PowerTransformer
from sklearn.decomposition import PCA
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from timepilot.model_adapters.preprocessing import RECIPES,receipt
from timepilot.model_adapters.tabular import fit_predict_tabular
from timepilot.data_foundation.feature_studies import (StudyRequest,StudySubmission,FinalConfirmation,FoundationError,
    _source,_membership,recommend_preprocessing,evaluate_final)
from timepilot.data_foundation.contracts import AssetSemantic,FieldRule,FeatureRule,TaskViewInput
from timepilot.data_foundation.task_views import compile_task_view
from timepilot.statistical_features import evaluate_window
from test_feature_studies import build,request


@pytest.mark.parametrize('recipe',list(RECIPES))
def test_training_only_preprocessing_oracle(recipe):
    rng=np.random.default_rng(4);x=rng.lognormal(size=(80,4));x[:,1]=2*x[:,0]+rng.normal(0,.03,80);x[0,0]=np.nan
    y=x[:,2]*2+rng.normal(0,.1,80);v=rng.normal(4,2,(12,4))
    p,model=fit_predict_tabular(x,y,v,'regression',preprocessing=recipe,return_model=True)
    _,other=fit_predict_tabular(x,y,v*10000,'regression',preprocessing=recipe,return_model=True)
    names=['a','b','c','d'];proof=receipt(model,recipe,x,names)
    assert proof==receipt(other,recipe,x,names)
    extra={'robust':[RobustScaler()], 'yeo_johnson':[StandardScaler(),PowerTransformer()], 'pca95':[StandardScaler(),PCA(n_components=.95,svd_solver='full')]}[recipe]
    expected=make_pipeline(SimpleImputer(strategy='median',keep_empty_features=True),*extra,Ridge(alpha=10)).fit(x,y).predict(v)
    np.testing.assert_allclose(p,expected,rtol=1e-10,atol=1e-10)
    assert proof['fit_scope']=='training_fold_only'
    if recipe=='pca95':assert proof['output_features']<4


def test_preprocessing_rejects_invalid():
    x=np.ones((30,2));y=np.arange(30.)
    with pytest.raises(ValueError,match='distinct training'):fit_predict_tabular(x,y,x,'regression',preprocessing='yeo_johnson')
    with pytest.raises(ValueError,match='nonconstant'):fit_predict_tabular(x,y,x,'regression',preprocessing='pca95')
    with pytest.raises(ValueError,match='linear-only'):fit_predict_tabular(x,y,x,'regression',family='forest',preprocessing='robust')
    x[:,0]=np.nan
    with pytest.raises(ValueError,match='finite training'):fit_predict_tabular(x,y,x,'regression',preprocessing='robust')
    with pytest.raises(ValueError,match='distinct'):StudyRequest(baseline=['x'],candidates=['y'],preprocessing_candidates=['robust','robust'])


def test_real_study_preprocessing_and_final(tmp_path,monkeypatch):
    f,cat,vid,q=build(tmp_path);r=StudyRequest(baseline=['x_now'],candidates=['median_y','range_y'],preprocessing_candidates=list(RECIPES),policy={'rank_method':'spearman','max_selected':1})
    view,rows,ids=_source(f,'a',vid);_,dev,test,folds=_membership(view,rows,ids,r)
    from timepilot.data_foundation import feature_studies as mod
    original=mod._source
    advice=q.recommend('a',vid,r)
    # Recommendation is independent of validation and final values AND all Y.
    changed=copy.deepcopy(rows);tr=set(folds[0][0]);
    for i,row in enumerate(changed):
        row['target']='invalid'
        if i not in tr:
            for name in r.baseline+r.candidates:row[name]='INVALID'
    monkeypatch.setattr(mod,'_source',lambda *a:(view,changed,ids))
    assert recommend_preprocessing(f,'a',vid,r)==advice
    monkeypatch.setattr(mod,'_source',original)
    p=q.preview('a',vid,r);assert len(p['plan']['variants'])==6
    q.submit('a',vid,StudySubmission(request=r,plan_sha256=p['plan_sha256'],confirm=True,confirm_test_not_used=True))
    assert q.work_once();state=q.get('a',vid);assert state['status']=='development_ready',state
    for variant in state['development']['variants'][3:]:
        for j,fold in enumerate(variant['folds']):
            proof=fold['cost']['preprocessing'];assert proof['recipe']==variant['id'].removeprefix('preprocess_')
            assert proof['training_rows']==len(folds[j][0]) and proof['fitted_parameters']
    # An altered frozen method is rejected before final X is read.
    with cat._db() as db:
        import json
        full=json.loads(db.execute('SELECT development FROM df_feature_studies').fetchone()[0])
    bad=copy.deepcopy(full);bad['frozen_preprocessing']='not_a_recipe'
    with pytest.raises(FoundationError,match='Frozen preprocessing'):evaluate_final(f,'a',vid,p['plan'],bad)
    bad=copy.deepcopy(full);bad['variants'][3]['folds'][0]['cost']['preprocessing']['train_x_sha256']='0'*64
    with pytest.raises(FoundationError,match='preprocessing evidence'):evaluate_final(f,'a',vid,p['plan'],bad)
    q.confirm_final('a',vid,FinalConfirmation(development_sha256=state['development_sha256'],confirm=True));assert q.work_once()
    state=q.get('a',vid);assert state['status']=='completed',state
    assert state['final']['preprocessing']==state['development']['frozen_preprocessing']
    assert len(state['final']['predictions'])==26


def test_causal_difference_cv_and_units():
    at=lambda i:(datetime(2026,1,1,tzinfo=timezone.utc)+timedelta(days=i)).isoformat()
    cols=['id','entity','event','known','mature','y','x'];rows=[]
    for i in range(8):
        for e in ('a','b'):
            rows.append({'id':f'{e}-{i}','entity':e,'event':at(i),'known':at(10 if e=='a' and i==4 else i),'mature':at(10 if e=='a' and i==4 else i+1),'y':str(i*i if e=='a' else 1000),'x':str(i+1)})
    sem=AssetSemantic(asset_id='data',version_id='v1',shapes=['panel'],grain='device day',primary_key=['id'],entity_key='entity',entity_namespace='equipment',event_time='event',known_at='known',label_mature_at='mature',time_zone='UTC',availability='known_time',confirmed=True,review_note='synthetic reviewed input',fields=[FieldRule(source_column=c,status='confirmed',semantic_type='label' if c=='y' else 'measurement' if c=='x' else 'identifier',physical_type='number' if c in ('x','y') else 'text',unit='1' if c=='y' else 'Cel' if c=='x' else None) for c in cols])
    rules=[FeatureRule(name=k,source_alias='a',operation=k,column='y',lookback_seconds=7*86400) for k in ('history_diff','history_cv')]
    spec=TaskViewInput(bundle_id='a'*24,anchor_alias='a',anchor_id='id',decision_at='event',target_column='y',training_cutoff=at(12),features=rules,confirm=True)
    def run(s=spec,data=rows):return compile_task_view(specification=s,bundle={'bundle_id':'a'*24,'relations':[]},assets={'a':{'semantic':sem,'data_sha256':'b'*64}},rows={'a':list(enumerate(data,1))})
    out=run();r=next(r for r in out['rows'] if r['source_row']==13)
    vals=np.array([0,1,4,9,25]);assert r['history_diff']==16;assert r['history_cv']==pytest.approx(vals.std()/vals.mean())
    assert out['field_visibility_contract']['history_cv']['unit']=='1';assert evaluate_window('history_cv',[0,0]) is None;assert evaluate_window('history_cv',[-1,2]) is None
    bad=spec.model_copy(update={'features':[rules[1].model_copy(update={'column':'x'})]})
    with pytest.raises(FoundationError,match='dimensionless'):run(bad)
    dup=[*rows,{**rows[2],'id':'dup'}]
    with pytest.raises(FoundationError,match='unique visible observation times|Duplicate'):run(data=dup)


def test_project_task_index_and_method_contract(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from timepilot.data_foundation.api import create_data_foundation_router
    from timepilot.data_foundation.task_index import list_tasks
    from timepilot.data_foundation.method_contracts import catalog
    from typing import get_args
    f,cat,vid,q=build(tmp_path);r=request();p=q.preview('a',vid,r)
    submitted=q.submit('a',vid,StudySubmission(request=r,plan_sha256=p['plan_sha256'],confirm=True,confirm_test_not_used=True))
    index=list_tasks(f,'a');assert index['total']==1 and index['items'][0]['task_id']==submitted['study_id']
    assert index['items'][0]['state']=='queued' and list_tasks(f,'b')['total']==0
    assert list_tasks(f,'a',offset=1)['items']==[]
    with pytest.raises(FoundationError):list_tasks(f,'a',limit=101)
    app=FastAPI();app.include_router(create_data_foundation_router(f));client=TestClient(app)
    assert client.get('/api/v1/projects/a/data-foundation/task-index').json()==index
    assert client.get('/api/v1/projects/nonexistent/data-foundation/task-index').status_code==404
    c=client.get('/api/v1/projects/a/data-foundation/feature-methods').json();assert c==catalog()
    assert {m['id'] for m in c['formal']}==set(get_args(FeatureRule.model_fields['operation'].annotation))
    assert all(not m['auto_convert'] for m in c['legacy'])
    assert next(m for m in c['legacy'] if m['id']=='rolling.cv')['formal_related_method']=='history_cv'
    # Task metadata owner restriction, separate from project viewer policy.
    with cat._db() as db:db.execute("UPDATE df_feature_studies SET owner_id='other'")
    assert list_tasks(f,'a')['total']==0


def test_selected_nonlinear_preprocessing_really_executes_final(tmp_path):
    # Deliberately skewed synthetic positive predictor and logarithmic target;
    # choose the winner using actual development fits, never assign metrics.
    from test_data_foundation_v0411 import Project,Sources
    from timepilot.data_foundation.service import DataFoundationService
    from timepilot.data_foundation.contracts import AssetBinding,DatasetBundleInput
    from timepilot.data_foundation.feature_studies import FeatureStudies
    rng=np.random.default_rng(113);x=np.exp(rng.uniform(-2,7,200));n=rng.normal(size=200);y=8*np.log1p(x)+rng.normal(0,.05,200)
    data=[{'id':str(i),'x':str(x[i]),'noise':str(n[i]),'y':str(y[i])} for i in range(200)]
    cat=Project(tmp_path);src=Sources(tmp_path);src.add('skewed',data);f=DataFoundationService(cat,src)
    sem=AssetSemantic(asset_id='skewed',version_id='v1',shapes=['table'],grain='one independently sampled synthetic row',fields=[FieldRule(source_column=k,status='confirmed',semantic_type='identifier' if k=='id' else 'label' if k=='y' else 'measurement',physical_type='text' if k=='id' else 'number',unit='1' if k!='id' else None) for k in data[0]],primary_key=['id'],availability='reviewed_static',review_note='Synthetic independent measurements available before outcome',confirmed=True)
    sha=f.register_semantic('a',sem)['semantic_sha256'];b=f.create_bundle('a',DatasetBundleInput(name='Skewed fixture',confirm=True,assets=[AssetBinding(alias='a',asset_id='skewed',version_id='v1',semantic_sha256=sha)]))
    spec=TaskViewInput(bundle_id=b['bundle_id'],anchor_alias='a',anchor_kind='row_independent',target_column='y',availability_review='Independent synthetic measurements known before the target is evaluated.',features=[FeatureRule(name=k,source_alias='a',operation='direct',column=k) for k in ('x','noise')],confirm=True)
    vid=f.publish_view('a',spec)['view_id'];q=FeatureStudies(f);r=StudyRequest(baseline=['x'],candidates=['noise'],preprocessing_candidates=['yeo_johnson'])
    p=q.preview('a',vid,r);assert 'yeo_johnson' in p['plan']['preprocessing_contract']['recipes']
    q.submit('a',vid,StudySubmission(request=r,plan_sha256=p['plan_sha256'],confirm=True,confirm_test_not_used=True));assert q.work_once()
    d=q.get('a',vid);assert d['status']=='development_ready',d
    assert d['development']['winner']=='preprocess_yeo_johnson',d['development']['winner']
    q.confirm_final('a',vid,FinalConfirmation(development_sha256=d['development_sha256'],confirm=True));assert q.work_once()
    end=q.get('a',vid);assert end['status']=='completed',end
    assert end['final']['preprocessing']=='yeo_johnson' and end['final']['cost']['preprocessing']['training_rows']==160
    assert len(end['final']['predictions'])==40
    from timepilot.data_foundation.frozen_study import metadata,infer,FrozenStudyInput
    from timepilot.data_foundation.feature_studies import _arrays
    v,rr,ids=_source(f,'a',vid);byid={sid:i for i,sid in enumerate(ids)}
    cols=end['final']['features'];xs,_=_arrays(rr,[byid[z['sample_id']] for z in end['final']['predictions']],cols,r)
    info=metadata(f,'a',vid);assert info['recipe']=='yeo_johnson'
    result=infer(f,'a',vid,FrozenStudyInput(expected_state_sha256=info['state_sha256'],features=cols,rows=xs.tolist(),confirm_precomputed_features=True))
    np.testing.assert_allclose(result['predictions'],[z['prediction'] for z in end['final']['predictions']],atol=1e-9,rtol=1e-9)



def test_feature_schema_matches_executable_contract():
    import json
    from pathlib import Path
    from timepilot.data_foundation.contracts import WorkflowDraftInput
    from timepilot.data_foundation.feature_studies import StudySubmission
    root=Path(__file__).resolve().parents[1]/'contracts/data_foundation'
    for name,model in [('task_view',TaskViewInput),('workflow_draft',WorkflowDraftInput),('feature_study_request',StudyRequest),('feature_study_submission',StudySubmission)]:
        assert json.loads((root/(name+'.schema.json')).read_text())==model.model_json_schema()
