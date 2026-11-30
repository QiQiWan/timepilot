"""Run real local foundation model weights against identical synthetic forecast rows.

No network/download/fallback. Receipt covers this checkpoint/runtime smoke only.
"""
from __future__ import annotations
import argparse,json,sys,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
import numpy as np
from timepilot.model_adapters import predict_context
from timepilot.model_adapters.foundation import LocalFoundationAdapter
from timepilot.data_foundation.contracts import content_sha


def run(args):
    adapter=LocalFoundationAdapter(args.model,args.checkpoint,args.revision,json.loads(args.hashes.read_text()),args.package_version,args.license_approved,args.device)
    t=np.arange(100);rng=np.random.default_rng(413)
    series=[30+e*10+.2*t+4*np.sin(t*2*np.pi/7)+rng.normal(0,.4,len(t)) for e in range(2)]
    hs=[1,3,7];rows=[];start=time.monotonic()
    if args.device=='cuda':adapter.torch.cuda.reset_peak_memory_stats()
    for origin in (64,76):
        for entity,values in enumerate(series):
            context=values[origin-35:origin+1].copy()
            # Evaluation labels are read only after inference.
            q=adapter.predict(context,hs)
            baseline=predict_context('seasonal_naive',context,hs,7)
            for h,quantile,b in zip(hs,q,baseline):
                rows.append(dict(entity=entity,origin=origin,horizon=h,target_index=origin+h,actual=float(values[origin+h]),prediction=float(quantile[1]),q10=float(quantile[0]),q50=float(quantile[1]),q90=float(quantile[2]),seasonal_naive=float(b)))
    actual=np.array([r['actual'] for r in rows]);point=np.array([r['prediction'] for r in rows]);base=np.array([r['seasonal_naive'] for r in rows]);lo=np.array([r['q10'] for r in rows]);hi=np.array([r['q90'] for r in rows])
    return dict(status='passed',scope='real_local_weights_synthetic_smoke_only_not_project_integration_or_final_validation',identity=adapter.identity,rows=rows,mae=float(np.abs(actual-point).mean()),baseline_mae=float(np.abs(actual-base).mean()),interval_empirical_coverage=float(((actual>=lo)&(actual<=hi)).mean()),seconds=time.monotonic()-start,cuda_peak_allocated_bytes=adapter.torch.cuda.max_memory_allocated() if args.device=='cuda' else None)


def main():
    p=argparse.ArgumentParser();p.add_argument('--model',choices=['chronos2','tirex2'],required=True);p.add_argument('--checkpoint',type=Path,required=True);p.add_argument('--revision',required=True);p.add_argument('--hashes',type=Path,required=True,help='Trusted JSON filename to SHA256 mapping, including every file');p.add_argument('--package-version',required=True);p.add_argument('--license-approved',action='store_true');p.add_argument('--device',choices=['cpu','cuda'],default='cpu');p.add_argument('--out',type=Path,required=True);args=p.parse_args()
    try:r=run(args)
    except (ImportError,FileNotFoundError) as e:r=dict(status='blocked',model=args.model,reason=f'{type(e).__name__}: {e}')
    except Exception as e:r=dict(status='failed',model=args.model,reason=f'{type(e).__name__}: {e}')
    r['receipt_sha256']=content_sha(r);args.out.parent.mkdir(parents=True,exist_ok=True);args.out.write_text(json.dumps(r,ensure_ascii=False,indent=2)+'\n');print(r['status'],r.get('reason',''));return 0 if r['status']=='passed' else 2 if r['status']=='blocked' else 1

if __name__=='__main__':raise SystemExit(main())
