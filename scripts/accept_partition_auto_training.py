"""Signed full-pipeline nonlinear synthetic acceptance with independent sklearn oracle."""
import argparse,json,sys,tempfile,time
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
import numpy as np
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'src'),str(ROOT/'tests'),str(ROOT/'scripts')]
import generate_scale_data as generator
from test_release_v04220 import build_scale
from timepilot.data_foundation import partitioned_views as pv,partition_training as pt

def response(i):return 100+100*(i%47>=23)+50*(i%31>=15)+3*(i%8)

def run(n,verify_assets=False,prepared_rows=0):
    from sklearn.linear_model import Ridge,SGDRegressor
    from sklearn.tree import DecisionTreeRegressor
    with tempfile.TemporaryDirectory(prefix='tp_auto_accept_') as tmp:
        start=time.monotonic()
        with patch.object(generator,'expected_target',response):f,spec=build_scale(Path(tmp),n)
        spec=spec.model_copy(update={'training_cutoff':generator.stable_row(n-1)['label_mature_at']});prepared=time.monotonic()
        asset=pv.create(f,'factory',pv.PartitionedViewInput(specification=spec,partition_rows=10000));compiled=time.monotonic()
        a,b=int(n*.6),int(n*.8)
        req=pt.PartitionTrainRequest(manifest_sha256=asset['manifest_sha256'],features=['temperature_x','load_x'],train_before=(generator.START+timedelta(minutes=a)).isoformat(),final_from=(generator.START+timedelta(minutes=b)).isoformat(),mode='auto',confirm=True)
        queue=pt.PartitionTraining(f);jid=queue.submit('factory',asset['partitioned_view_id'],req)['job_id'];assert queue.work_once();state=queue.get('factory',jid);assert state['status']=='development_ready',state
        dev=state['development'];developed=time.monotonic();assert 'result' not in state and not dev['final_labels_scored']
        queue.confirm_final('factory',jid,pt.PartitionTrainFinal(development_sha256=state['development_sha256'],confirm=True));assert queue.work_once();state=queue.get('factory',jid);assert state['status']=='completed',state;end=time.monotonic()
        try:
            import resource
            rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        except ImportError:rss=None
        i=np.arange(n);x=np.column_stack((18+i%47*.25,5+i%31*.125));y=response(i).astype(float)
        train=i<=a-120;valid=(i>=a)&(i<=b-120);final=i>=b
        xt=x[train];yt=y[train];mean=xt.mean(0);scale=xt.std(0);ym=yt.mean();ys=yt.std();z=(xt-mean)/scale;v=(x[valid]-mean)/scale;test=(x[final]-mean)/scale
        assert dev['membership']=={'train':int(train.sum()),'validation':int(valid.sum()),'final':int(final.sum()),'embargo_train':119,'embargo_validation':119}
        np.testing.assert_allclose(dev['train_mean_x'],mean,rtol=1e-10);np.testing.assert_allclose(dev['train_scale_x'],scale,rtol=1e-10)
        ranks=np.sort(np.random.default_rng(42).choice(len(yt),size=min(len(yt),50000),replace=False))
        for j,diag in enumerate(dev['diagnostics']):
            assert diag['missing_rows']==0 and diag['observed_rows']==len(yt)
            np.testing.assert_allclose(diag['imputed_pearson_with_target'],np.corrcoef(xt[:,j],yt)[0,1],atol=1e-10)
            np.testing.assert_allclose([diag['sample_quantiles'][k] for k in ('p01','q25','median','q75','p99')],np.quantile(xt[ranks,j],[.01,.25,.5,.75,.99]))
        validation_errors={};pred_final=None
        for c in dev['candidates']:
            m=c['model'];ix=m['indices'];kind=m['kind']
            if kind=='mean':pred=np.full(len(v),ym);pred_test=np.full(len(test),ym)
            elif kind=='ridge':
                model=Ridge(alpha=m['alpha']*len(yt)).fit(z[:,ix],yt);pred=model.predict(v[:,ix]);pred_test=model.predict(test[:,ix])
            elif kind=='tree':
                model=DecisionTreeRegressor(max_depth=8,min_samples_leaf=20,random_state=42).fit(z[ranks][:,ix],(yt[ranks]-ym)/ys);pred=model.predict(v[:,ix])*ys+ym;pred_test=model.predict(test[:,ix])*ys+ym
            elif kind=='sgd':
                model=SGDRegressor(loss='squared_error',penalty='l2',alpha=.0001,learning_rate='invscaling',eta0=.01,power_t=.25,shuffle=False,random_state=42).partial_fit(z[:,ix],(yt-ym)/ys);pred=model.predict(v[:,ix])*ys+ym;pred_test=model.predict(test[:,ix])*ys+ym
            else:raise AssertionError(kind)
            mae=float(np.abs(pred-y[valid]).mean());validation_errors[m['id']]=abs(mae-c['validation']['mae']);assert np.isclose(mae,c['validation']['mae'],rtol=1e-7,atol=1e-7),(m['id'],mae,c['validation'])
            if m['id']==dev['winner']['model']['id']:pred_final=pred_test
        assert dev['winner']['model']['kind']=='tree',dev['winner']['model']['kind']
        assert len(dev['candidates'])==9 and len(dev['feature_comparison'])==3
        score=state['result']['final'];assert np.isclose(score['mae'],np.abs(pred_final-y[final]).mean(),atol=1e-7);assert np.isclose(score['rmse'],np.sqrt(np.mean((pred_final-y[final])**2)),atol=1e-7)
        assert score['mae']<.25*state['result']['mean_baseline']['mae']
        evidence={}
        if verify_assets:
            import csv,io,hashlib
            from timepilot.data_foundation import partition_model_results as pm, prepared_partition_inference as pi
            from timepilot.data_foundation.service import hash_file
            stamp=time.monotonic();manifest=pm.manifest(f,'factory',jid);assert manifest['rows']==int(final.sum());model_doc=json.loads(pm.download(f,'factory',jid,'model'));pos=0;maxerr=0.
            for part in manifest['parts']:
                raw=pm.download(f,'factory',jid,'data',part['partition']);assert hashlib.sha256(raw).hexdigest()==part['sha256']
                for r in csv.DictReader(io.StringIO(raw.decode())):
                    ix0=b+pos;expected=float(pred_final[pos]);assert int(r['source_row'])==ix0+1 and r['entity_id']==f'M{ix0%64:02d}' and float(r['actual'])==float(y[ix0]);maxerr=max(maxerr,abs(float(r['prediction'])-expected));assert abs(float(r['residual'])-(expected-y[ix0]))<1e-7;pos+=1
            assert pos==manifest['rows'] and maxerr<1e-7
            q=pm.query(f,'factory',jid);assert q['summary']['rows']==pos and np.isclose(q['summary']['mae'],score['mae']) and sum(h['rows'] for h in q['histogram'])==pos
            filtered=pm.query(f,'factory',jid,entity='M00');mask=i[final]%64==0;assert filtered['summary']['rows']==int(mask.sum()) and np.isclose(filtered['summary']['mae'],np.abs(pred_final[mask]-y[final][mask]).mean())
            evidence={'final_rows_checked':pos,'final_prediction_max_abs_error':maxerr,'result_partition_count':len(manifest['parts']),'result_verification_seconds':round(time.monotonic()-stamp,3),'entity_filter_rows':int(mask.sum()),'result_csv_bytes':sum(p['bytes'] for p in manifest['parts']),'result_index_bytes':(pm._root(f,'factory')/jid/'index.sqlite').stat().st_size}
            if prepared_rows:
                # Separate future, unlabeled prepared-feature data; independent
                # sklearn oracle refitted on the ORIGINAL train-only tree sample.
                path=Path(tmp)/'future.csv';clock=(generator.START+timedelta(minutes=n+1)).isoformat();stamp=time.monotonic()
                with path.open('w',newline='') as out:
                    w=csv.writer(out);w.writerow([*pi.INPUT_META,*req.features]);w.writerows((f'F{k}',f'M{k%64:02d}',clock,clock,clock,18+(k+17)%47*.25,5+(k+7)%31*.125) for k in range(prepared_rows))
                prep_time=time.monotonic();model_path=pm._root(f,'factory')/jid/'model.json';destination=Path(tmp)/'future_predictions'
                m=pi.run(model_path,path,destination,model_sha256=manifest['model_sha256'],input_sha256=hash_file(path));predict_time=time.monotonic()
                k=np.arange(prepared_rows);future_x=np.column_stack((18+(k+17)%47*.25,5+(k+7)%31*.125));ix=dev['winner']['model']['indices'];oracle=DecisionTreeRegressor(max_depth=8,min_samples_leaf=20,random_state=42).fit(z[ranks][:,ix],(yt[ranks]-ym)/ys);expected=oracle.predict(((future_x-mean)/scale)[:,ix])*ys+ym
                pos=0;maxerr=0.
                for part in m['parts']:
                    file=destination/f"{part['partition']:05}.csv";assert hash_file(file)==part['sha256']
                    with file.open(newline='') as stream:
                        for r in csv.DictReader(stream):
                            assert r['sample_id']==f'F{pos}' and r['entity_id']==f'M{pos%64:02d}';maxerr=max(maxerr,abs(float(r['prediction'])-expected[pos]));pos+=1
                assert pos==prepared_rows and maxerr<1e-7
                evidence.update(prepared_rows_checked=pos,prepared_partitions=len(m['parts']),prepared_prediction_max_abs_error=maxerr,prepared_input_seconds=round(prep_time-stamp,3),prepared_inference_seconds=round(predict_time-prep_time,3),prepared_verification_seconds=round(time.monotonic()-predict_time,3),prepared_output_bytes=sum(p['bytes'] for p in m['parts']))
        return {'result_asset_evidence':evidence,'status':'passed','rows':n,'partition_count':len(asset['partitions']),'prepare_seconds':round(prepared-start,3),'compile_seconds':round(compiled-prepared,3),'development_seconds':round(developed-compiled,3),'final_seconds':round(end-developed,3),'oracle_seconds':round(time.monotonic()-end,3),'peak_process_rss_before_oracle_platform_units':rss,'validation_mae_absolute_oracle_errors':validation_errors,'development':dev,'final':state['result'],'scope':'signed synthetic nonlinear target, batch sklearn oracle; not business accuracy; sampled tree explicitly 50000 or fewer train rows'}

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--rows',type=int,required=True);p.add_argument('--out',type=Path,required=True);p.add_argument('--verify-assets',action='store_true');p.add_argument('--prepared-rows',type=int,default=0);a=p.parse_args();d=run(a.rows,a.verify_assets,a.prepared_rows);a.out.write_text(json.dumps(d,indent=2,allow_nan=False)+'\n');print(json.dumps({k:v for k,v in d.items() if k!='development'},indent=2),flush=True)
