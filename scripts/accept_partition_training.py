"""Actual signed partition + streamed Ridge acceptance with independent oracle."""
import argparse,json,tempfile,time,resource
from pathlib import Path
from datetime import timedelta
import numpy as np
from test_release_v04220 import build_scale
from generate_scale_data import stable_row,START
from timepilot.data_foundation.partitioned_views import create,PartitionedViewInput
from timepilot.data_foundation.partition_training import PartitionTraining,PartitionTrainRequest,PartitionTrainFinal

def run(n):
    with tempfile.TemporaryDirectory(prefix='tp-train-accept-') as folder:
        start=time.monotonic();f,spec=build_scale(Path(folder),n);prepared=time.monotonic()
        spec=spec.model_copy(update={'training_cutoff':stable_row(n-1)['label_mature_at']})
        asset=create(f,'factory',PartitionedViewInput(specification=spec,partition_rows=10000));compiled=time.monotonic()
        a=int(n*.6);b=int(n*.8);req=PartitionTrainRequest(manifest_sha256=asset['manifest_sha256'],features=['temperature_x','load_x'],train_before=(START+timedelta(minutes=a)).isoformat(),final_from=(START+timedelta(minutes=b)).isoformat(),confirm=True)
        queue=PartitionTraining(f);jid=queue.submit('factory',asset['partitioned_view_id'],req)['job_id'];assert queue.work_once();state=queue.get('factory',jid);assert state['status']=='development_ready',state
        dev=state['development'];developed=time.monotonic();assert 'result' not in state and not dev['final_labels_scored']
        queue.confirm_final('factory',jid,PartitionTrainFinal(development_sha256=state['development_sha256'],confirm=True));assert queue.work_once();state=queue.get('factory',jid);assert state['status']=='completed',state;end=time.monotonic()
        rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        from sklearn.linear_model import Ridge
        i=np.arange(n);x=np.column_stack((18+i%47*.25,5+i%31*.125));y=100+i%53+3*(i%8)
        train=i<=a-120;valid=(i>=a)&(i<=b-120);final=i>=b
        z=x[train];mean=z.mean(0);scale=z.std(0);model=Ridge(alpha=dev['winner']['model']['alpha']*len(z)).fit((z-mean)/scale,y[train]);pred=model.predict((x[final]-mean)/scale)
        assert dev['membership']=={'train':int(train.sum()),'validation':int(valid.sum()),'final':int(final.sum()),'embargo_train':119,'embargo_validation':119}
        for candidate in dev['candidates']:
            m=Ridge(alpha=candidate['model']['alpha']*len(z)).fit((z-mean)/scale,y[train]);v=m.predict((x[valid]-mean)/scale)
            assert np.isclose(candidate['validation']['mae'],np.abs(v-y[valid]).mean(),atol=1e-9)
        score=state['result']['final'];assert np.isclose(score['mae'],np.abs(pred-y[final]).mean(),atol=1e-9);assert np.isclose(score['rmse'],np.sqrt(np.mean((pred-y[final])**2)),atol=1e-9)
        return {'status':'passed','rows':n,'partition_count':len(asset['partitions']),'prepare_seconds':round(prepared-start,3),'compile_seconds':round(compiled-prepared,3),'development_seconds':round(developed-compiled,3),'final_seconds':round(end-developed,3),'peak_process_rss_kib_before_oracle':rss,'oracle_seconds':round(time.monotonic()-end,3),'development':dev,'final':state['result'],'scope':'signed synthetic source, full pipeline; independent sklearn batch fit and metrics; no business accuracy claim'}

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--rows',type=int,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args();d=run(a.rows);a.out.write_text(json.dumps(d,indent=2)+'\n');print(json.dumps(d),flush=True)
