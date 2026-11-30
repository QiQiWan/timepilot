"""Real partition folds, feature evidence, entity isolation and compatibility."""
from datetime import timedelta
import numpy as np
import pytest
from pydantic import ValidationError
from timepilot.data_foundation import partition_training as pt,partition_auto_training as auto
from timepilot.data_foundation.partition_statistics import evidence
from test_release_v04224 import fixture
from generate_scale_data import START


def test_nominal_statistics_and_nonlinear_selection():
    rng=np.random.default_rng(42);n=2400
    x=rng.normal(size=(n,4));x[:,2]=1;x[:,3]=np.nan
    y=10*x[:,0]**2+0.05*x[:,1]+rng.normal(0,.05,n)
    x[::13,1]=np.nan;mean=np.array([np.nanmean(x[:,0]),np.nanmean(x[:,1]),1.,0.]);scale=np.ones(4)
    d,mi,perm=evidence(x,y,['quadratic','noise','constant','missing'],[0,1],mean,scale)
    assert mi[0]>mi[1] and perm[0]>perm[1]
    assert {t['test'] for t in d['features'][0]['tests']}=={'pearson','spearman','welch_t','ks_2sample','chi_square'}
    assert not d['features'][2]['tests'] and not d['features'][3]['tests']
    assert d['features'][1]['observed_pairs']==n-len(x[::13,1]);assert d['permutation_fit_rows']+d['permutation_probe_rows']==n
    from scipy.stats import pearsonr
    p=next(t for t in d['features'][0]['tests'] if t['test']=='pearson');ref=pearsonr(x[:,0],y)
    assert p['effect']==pytest.approx(ref.statistic) and p['p_nominal']==pytest.approx(ref.pvalue)
    family=sorted([t for f in d['features'] for t in f['tests']],key=lambda t:t['p_nominal']);assert len(family)==d['test_family_size']
    expected=np.maximum.accumulate(np.minimum(1.,np.array([t['p_nominal'] for t in family])*np.arange(len(family),0,-1)))
    np.testing.assert_allclose([t['p_holm_nominal'] for t in family],expected)
    assert 'nominal iid' in d['scope']


def test_advanced_request_constraints_and_old_defaults():
    base=dict(manifest_sha256='a'*64,features=['x'],train_before='2025-01-03T00:00:00Z',final_from='2025-01-04T00:00:00Z')
    old=pt.PartitionTrainRequest(**base);assert old.feature_strategy=='pearson' and not old.rolling_starts and not old.holdout_entities
    for opts in [dict(feature_strategy='multi_strategy'),dict(mode='auto',rolling_starts=['2025-01-03T00:00:00Z']),dict(mode='auto',rolling_starts=['2025-01-02T00:00:00Z','2025-01-01T00:00:00Z']),dict(mode='auto',holdout_entities=['A','A']),dict(mode='auto',holdout_entities=[' '])]:
        with pytest.raises(ValidationError):pt.PartitionTrainRequest(**base,**opts)


def test_advanced_diagnostics_independent_of_validation(monkeypatch):
    rng=np.random.default_rng(7);n=600
    x=rng.normal(size=(n,4));x[:,2]=1.;x[:,3]=np.nan;y=x[:,0]**2*30+x[:,1];counts={'train':n,'validation':60,'final':60,'embargo_train':0,'embargo_validation':0}
    req=pt.PartitionTrainRequest(manifest_sha256='b'*64,features=['a','b','c','d'],train_before='2025-01-02T00:00:00Z',final_from='2025-01-03T00:00:00Z',mode='auto',feature_strategy='multi_strategy')
    def run(shift):
        def stream(service,pid,aid,request,phase,progress):
            assert phase!='final'
            xx,yy=(x,y) if phase=='train' else (np.full((60,4),shift),np.full(60,shift))
            yield xx,yy,None;yield None,None,{'counts':counts,'membership_sha256':phase,'rows_scanned':720,'partition_count':1}
        monkeypatch.setattr(auto,'batches',stream)
        return auto.develop_auto(None,'p','a',req,lambda *a:None)
    a,b=run(0),run(1e6)
    for key in ['diagnostics','statistical_evidence','rankings_by_strategy','train_mean_x','train_scale_x']:
        assert a[key]==b[key]
    assert [c['model'] for c in a['candidates']]==[c['model'] for c in b['candidates']]
    assert a['rankings_by_strategy']['mi'][0]=='a' and len(a['candidates'])<=22


def test_rolling_entity_http_and_final(tmp_path,monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from timepilot.data_foundation.api import create_data_foundation_router
    f,d,aid,old=fixture(tmp_path);req=old.model_copy(update={'feature_strategy':'multi_strategy','rolling_starts':[(START+timedelta(minutes=i)).isoformat() for i in (4200,8400)],'holdout_entities':['M00','M01','M02','M03']})
    app=FastAPI();app.include_router(create_data_foundation_router(f));c=TestClient(app);q=pt.PartitionTraining(f)
    root='/api/v1/projects/factory/data-foundation';u=root+'/partitioned-task-views/'+aid
    plan=c.post(u+'/training-plan',json={'request':req.model_dump(mode='json'),'use_llm':True}).json()['plan']
    assert plan['fallback_reason']=='advanced_options_require_auto' and plan['max_development_runs']==4 and plan['max_candidates']==22
    assert plan['membership_preview']['numeric_values_parsed']==0 and plan['membership_preview']['rows_scanned']==21000
    assert plan['max_candidate_evaluations']==88 and plan['membership_preview']['folds'][0]['train']==4081
    assert q.list('factory')['items']==[]
    invalid=c.post(u+'/training',json={**req.model_dump(mode='json'),'holdout_entities':['unknown']})
    assert invalid.status_code==422 and q.list('factory')['items']==[]
    actual=auto.batches;calls=[]
    def traced(*a,**kw):calls.append((a[4],a[3].train_before,a[3].final_from,kw.get('entity_holdout')));return actual(*a,**kw)
    monkeypatch.setattr(auto,'batches',traced)
    r=c.post(u+'/training',json=req.model_dump(mode='json'));assert r.status_code==202,r.text;jid=r.json()['job_id'];url=root+'/partition-training/'+jid
    assert q.work_once();state=c.get(url).json();assert state['status']=='development_ready',state;dev=state['development'];assert len(calls)==16 and all(x[0]!='final' for x in calls)
    i=np.arange(21000);x=np.column_stack((18+i%47*.25,5+i%31*.125));held=i%64<4;folds=dev['rolling_validation']['folds'];assert len(folds)==3
    for fold,a,b in zip(folds,[4200,8400,12600],[8400,12600,16800]):
        tr=i<=a-120;va=(i>=a)&(i<=b-120)
        assert fold['membership']['train']==tr.sum() and fold['membership']['validation']==va.sum()
        np.testing.assert_allclose(fold['train_mean_x'],x[tr].mean(0));np.testing.assert_allclose(fold['train_scale_x'],x[tr].std(0))
        assert all(z['validation']['rows']==va.sum() for z in fold['candidates'])
    for z in dev['rolling_validation']['comparison']:
        values=[next(k['validation'] for k in fold['candidates'] if k['id']==z['id']) for fold in folds]
        assert z['pooled_mae']==pytest.approx(sum(k['rows']*k['mae'] for k in values)/sum(k['rows'] for k in values))
    assert dev['winner']['model']['id']==dev['rolling_validation']['selected_id']
    g=dev['entity_validation'];tr=(i<=12600-120)&~held;va=(i>=12600)&(i<=16800-120)&held
    assert g['membership']['train']==tr.sum() and g['validation']['rows']==va.sum() and not g['used_for_selection']
    np.testing.assert_allclose(g['train_mean_x'],x[tr].mean(0));assert g['main_model_unchanged'] and g['selection_validation']['rows']==int(((i>=12600)&(i<=16800-120)&~held).sum())
    assert 'result' not in state;assert c.post(u+'/training',json={**req.model_dump(mode='json'),'holdout_entities':[]}).status_code==422
    assert c.post(url+'/final',json={'development_sha256':state['development_sha256'],'confirm':True}).status_code==202
    assert q.work_once();state=c.get(url).json();assert state['status']=='completed',state
    assert calls[-1][0]=='final' and len(calls)==17 and state['result']['final']['rows']==4200
    assert c.get(url+'/prediction-asset').status_code==200
    report=c.get(url+'/prediction-asset/report').text
    assert 'Rolling development validation' in report and 'Independent entity diagnostic' in report and 'Statistical evidence' in report


def test_unknown_entity_rejected(tmp_path):
    from timepilot.data_foundation.contracts import FoundationError
    f,d,aid,req=fixture(tmp_path)
    with pytest.raises(FoundationError,match='held-out entity'):
        list(pt.batches(f,'factory',aid,req,'validation',entity_holdout=frozenset(['not_present'])))


def test_entity_membership_exact_ids_and_no_numeric_preflight(tmp_path):
    import hashlib,csv,io
    from timepilot.data_foundation import partitioned_views as pv
    from timepilot.data_foundation.contracts import FoundationError
    f,d,aid,req=fixture(tmp_path)
    req=req.model_copy(update={'holdout_entities':['M00','M01'],'rolling_starts':[(START+timedelta(minutes=4200)).isoformat()]})
    held=frozenset(req.holdout_entities);phase_by_id={}
    for p in d['partitions']:
        for row in csv.DictReader(io.StringIO(pv.part(f,'factory',aid,p['partition'],'data').decode())):
            i=int(row['source_row'])-1;key=row['sample_id'];phase_by_id[key]=(i,row['entity_id'])
    for phase,mode in [('train','seen'),('validation','seen'),('validation','heldout')]:
        captured=[];meta=None
        for x,y,m in pt.batches(f,'factory',aid,req,phase,entity_holdout=held,entity_validation_mode=mode,row_callback=lambda _,rows:captured.extend(rows)):
            if m:meta=m
        actual=[r['sample_id'] for r in captured]
        expected=[key for key,(i,e) in phase_by_id.items() if (i<=12480 and e not in held if phase=='train' else 12600<=i<=16680 and ((e in held)==(mode=='heldout')))]
        assert actual==expected
        assert meta['membership_sha256']==hashlib.sha256(''.join(s+'\n' for s in expected).encode()).hexdigest()
    with pytest.raises(FoundationError,match='Fold 1'):
        pt.preview_split_membership(f,'factory',aid,req.model_copy(update={'rolling_starts':[(START+timedelta(minutes=10)).isoformat()]}))
