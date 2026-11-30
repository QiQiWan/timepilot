"""Replay downloaded TimePilot numeric model on explicitly prepared unlabeled features."""
import argparse
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from timepilot.data_foundation.prepared_partition_inference import run

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--model',type=Path,required=True);p.add_argument('--model-sha256',required=True)
    p.add_argument('--input',type=Path,required=True);p.add_argument('--input-sha256',required=True)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--partition-rows',type=int,default=10000)
    a=p.parse_args();d=run(a.model,a.input,a.output,model_sha256=a.model_sha256,input_sha256=a.input_sha256,partition_rows=a.partition_rows,progress=lambda n:print('Predicted',n,file=sys.stderr,flush=True));print(json.dumps(d,ensure_ascii=False,indent=2))
