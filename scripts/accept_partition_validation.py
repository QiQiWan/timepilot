"""Run signed multi-fold + independent entity holdout on synthetic data.

Independent sklearn oracle refits every chronological candidate and the
selected entity policy. All final published rows are compared to the oracle.
The experiment measures execution/selection correctness, not business accuracy.
"""
from __future__ import annotations
import argparse,csv,io,json,sys,tempfile,time
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
import numpy as np
from sklearn.linear_model import Ridge, SGDRegressor
from sklearn.tree import DecisionTreeRegressor
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'src'),str(ROOT/'tests'),str(ROOT/'scripts')]
import generate_scale_data as generator
from test_release_v04220 import build_scale
from timepilot.data_foundation import partitioned_views as pv,partition_training as pt,partition_model_results as pm


def response(i):
    # Strong nonlinear signal symmetric around temperature midpoint;
    # moderate linear load signal. Neither establishes real-world accuracy.
    return 100+100*(abs(i%47-23)>=12)+2*(i%31)+3*(i%8)


def oracle(candidate,x,y,train,valid,names):
    xt=x[train];yt=y[train];mean=xt.mean(0);scale=xt.std(0);scale=np.where(scale>0,scale,1.)
    ym=yt.mean();ys=yt.std() or 1.;z=(xt-mean)/scale;v=(x[valid]-mean)/scale
    key=candidate['id'];ix=[names.index(f) for f in candidate['features']]
    if key=='mean_baseline':return np.full(len(v),ym)
    if key.startswith('ridge_'):
        alpha=float(key.rsplit('_',1)[1]);return Ridge(alpha=alpha*len(yt)).fit(z[:,ix],yt).predict(v[:,ix])
    if key.startswith('tree_'):
        ranks=np.sort(np.random.default_rng(42).choice(len(yt),size=min(len(yt),50000),replace=False))
        model=DecisionTreeRegressor(max_depth=8,min_samples_leaf=20,random_state=42).fit(z[ranks][:,ix],(yt[ranks]-ym)/ys)
        return model.predict(v[:,ix])*ys+ym
    if key=='sgd_all':
        model=SGDRegressor(loss='squared_error',penalty='l2',alpha=.0001,learning_rate='invscaling',eta0=.01,power_t=.25,shuffle=False,random_state=42).partial_fit(z[:,ix],(yt-ym)/ys)
        return model.predict(v[:,ix])*ys+ym
    raise AssertionError(key)


def run(n):
    with tempfile.TemporaryDirectory(prefix='tp_validation_') as tmp:
        begin=time.monotonic()
        with patch.object(generator,'expected_target',response):f,spec=build_scale(Path(tmp),n)
        spec=spec.model_copy(update={'training_cutoff':generator.stable_row(n-1)['label_mature_at']});t0=time.monotonic()
        asset=pv.create(f,'factory',pv.PartitionedViewInput(specification=spec,partition_rows=10000));t1=time.monotonic()
        a,b,c,d=[int(n*v) for v in (.2,.4,.6,.8)];clock=lambda k:(generator.START+timedelta(minutes=k)).isoformat()
        names=['temperature_x','load_x'];entities=[f'M{j:02}' for j in range(8)]
        req=pt.PartitionTrainRequest(manifest_sha256=asset['manifest_sha256'],features=names,train_before=clock(c),final_from=clock(d),mode='auto',feature_strategy='multi_strategy',rolling_starts=[clock(a),clock(b)],holdout_entities=entities,confirm=True)
        q=pt.PartitionTraining(f);jid=q.submit('factory',asset['partitioned_view_id'],req)['job_id'];assert q.work_once();state=q.get('factory',jid);assert state['status']=='development_ready',state;dev=state['development'];t2=time.monotonic()
        assert 'result' not in state and not dev['final_labels_scored'];roll=dev['rolling_validation'];group=dev['entity_validation']
        i=np.arange(n);x=np.column_stack((18+i%47*.25,5+i%31*.125));y=response(i).astype(float);held=i%64<8;errors=[]
        for fold,start,end in zip(roll['folds'],[a,b,c],[b,c,d]):
            tr=i<=start-120;va=(i>=start)&(i<=end-120)
            assert fold['membership']['train']==int(tr.sum()) and fold['membership']['validation']==int(va.sum())
            np.testing.assert_allclose(fold['train_mean_x'],x[tr].mean(0));np.testing.assert_allclose(fold['train_scale_x'],x[tr].std(0))
            for cand in fold['candidates']:
                pred=oracle(cand,x,y,tr,va,names);mae=float(np.abs(pred-y[va]).mean());err=abs(mae-cand['validation']['mae']);errors.append(err)
                assert np.isclose(mae,cand['validation']['mae'],atol=1e-6,rtol=1e-7),(cand['id'],mae,cand['validation'])
                assert np.isclose(np.sqrt(np.mean((pred-y[va])**2)),cand['validation']['rmse'],atol=1e-6,rtol=1e-7)
        for item in roll['comparison']:
            v=[next(k['validation'] for k in fold['candidates'] if k['id']==item['id']) for fold in roll['folds']]
            assert np.isclose(item['pooled_mae'],sum(k['rows']*k['mae'] for k in v)/sum(k['rows'] for k in v))
        assert roll['selected_id']==dev['winner']['model']['id'];assert not group['used_for_selection']
        tr=(i<=c-120)&~held;seen=(i>=c)&(i<=d-120)&~held;va=(i>=c)&(i<=d-120)&held
        assert group['membership']['train']==int(tr.sum()) and group['validation']['rows']==int(va.sum()) and group['selection_validation']['rows']==int(seen.sum())
        np.testing.assert_allclose(group['train_mean_x'],x[tr].mean(0))
        selected={'id':group['selected_policy'],'features':group['features']}
        for mask,result in [(seen,group['selection_validation']),(va,group['validation'])]:
            pred=oracle(selected,x,y,tr,mask,names);err=abs(float(np.abs(pred-y[mask]).mean())-result['mae']);errors.append(err);assert err<1e-6
        t3=time.monotonic();q.confirm_final('factory',jid,pt.PartitionTrainFinal(development_sha256=state['development_sha256'],confirm=True));assert q.work_once();state=q.get('factory',jid);assert state['status']=='completed',state;t4=time.monotonic()
        tr=i<=c-120;fin=i>=d;final_c={'id':dev['winner']['model']['id'],'features':dev['winner']['features']};pred=oracle(final_c,x,y,tr,fin,names)
        assert np.isclose(np.abs(pred-y[fin]).mean(),state['result']['final']['mae'],atol=1e-6)
        manifest=pm.manifest(f,'factory',jid);pos=0;max_abs=0.
        for part in manifest['parts']:
            raw=pm.download(f,'factory',jid,'data',part['partition'])
            for row in csv.DictReader(io.StringIO(raw.decode())):
                assert int(row['source_row'])==d+pos+1 and float(row['actual'])==float(y[d+pos]);max_abs=max(max_abs,abs(float(row['prediction'])-float(pred[pos])));pos+=1
        assert pos==int(fin.sum()) and max_abs<1e-6
        return {'status':'passed','rows':n,'partitions':len(asset['partitions']),'folds':roll['folds'],'comparison':roll['comparison'],'winner':roll['selected_id'],'entity_validation':group,'main_rankings':dev['rankings_by_strategy'],'strategy_comparison':dev['strategy_comparison'],'main_statistical_evidence':dev['statistical_evidence'],'final':state['result'],'oracle_validation_comparisons':len(errors),'max_validation_mae_error':max(errors),'final_rows_checked':pos,'max_final_prediction_error':max_abs,'seconds':{'prepare':round(t0-begin,3),'compile':round(t1-t0,3),'development':round(t2-t1,3),'development_oracle':round(t3-t2,3),'final':round(t4-t3,3),'final_oracle':round(time.monotonic()-t4,3)},'scope':'synthetic nonlinear panel; separate sklearn oracle; seen-entity selection; no production accuracy claim'}


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--rows',type=int,default=100000);p.add_argument('--out',type=Path,required=True);a=p.parse_args();r=run(a.rows);a.out.write_text(json.dumps(r,indent=2,allow_nan=False)+'\n');print(json.dumps({k:r[k] for k in ('rows','partitions','winner','oracle_validation_comparisons','max_validation_mae_error','final_rows_checked','max_final_prediction_error','seconds')},indent=2),flush=True)
