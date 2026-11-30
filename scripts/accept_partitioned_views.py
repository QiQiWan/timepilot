"""Synthetic full-source partition scale check. PYTHONPATH=src:scripts:tests."""
import argparse
import csv
import json
import tempfile
import time
from pathlib import Path
from test_release_v04220 import build_scale
from generate_scale_data import stable_row
from timepilot.data_foundation.contracts import FeatureRule
from timepilot.data_foundation.partitioned_views import PartitionedViewInput, create, _root


def run(n,history,partition_rows):
    with tempfile.TemporaryDirectory(prefix='tp-partition-accept-') as folder:
        start=time.monotonic();service,spec=build_scale(Path(folder),n);prepared=time.monotonic()
        # Million minute observations span almost two years; use the actual last
        # maturity clock, not the 20k fixture's fixed 2026-01-01 cutoff.
        spec=spec.model_copy(update={'training_cutoff':stable_row(n-1)['label_mature_at']})
        if history:
            spec=spec.model_copy(update={'features':spec.features+[FeatureRule(name='past_temperature',source_alias='source',operation='history_mean',column='temperature_c',lookback_seconds=128*60,min_history_points=1),FeatureRule(name='past_y',source_alias='source',operation='history_last',column='produced_units',lookback_seconds=192*60,min_history_points=1)]})
        d=create(service,'factory',PartitionedViewInput(specification=spec,partition_rows=partition_rows));compiled=time.monotonic()
        root=_root(service,'factory')/d['partitioned_view_id'];seen=0;cross=0
        for p in d['partitions']:
            number=p['partition'];links=json.loads((root/f'{number:05}.json').read_text())
            with (root/f'{number:05}.csv').open(newline='') as stream:
                for i,r in enumerate(csv.DictReader(stream)):
                    assert i<len(links);link=links[i];pos=int(r['source_row']);assert pos==seen+1 and r['sample_id']==link['sample_id'];expected=stable_row(seen)
                    assert float(r['temperature_x'])==float(expected['temperature_c']) and float(r['load_x'])==float(expected['load_kw']) and float(r['target'])==float(expected['produced_units'])
                    if history:
                        predecessors=[seen-k for k in (64,128) if seen>=k];values=[float(stable_row(k)['temperature_c']) for k in predecessors]
                        assert (not r['past_temperature']) if not values else abs(float(r['past_temperature'])-sum(values)/len(values))<1e-10
                        assert (not r['past_y']) if seen<128 else float(r['past_y'])==float(stable_row(seen-128)['produced_units'])
                        prior=[x['source_row'] for x in link['source_rows'] if x.get('relation')=='past_temperature'];assert prior==[k+1 for k in predecessors]
                        cross+=sum(k<p['first_source_row'] for k in prior)
                    seen+=1
                assert i+1==len(links)==p['row_count']
        assert seen==n==d['rows'] and (not history or cross>0)
        return {'status':'passed','scope':'synthetic signed CSV; all rows and lineage checked','rows':n,'history':history,'partitions':len(d['partitions']),'partition_rows':partition_rows,'cross_partition_history_links':cross,'prepare_seconds':round(prepared-start,3),'compile_and_full_hash_verify_seconds':round(compiled-prepared,3),'oracle_seconds':round(time.monotonic()-compiled,3),'manifest_sha256':d['manifest_sha256']}

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--rows',type=int,required=True);parser.add_argument('--history',action='store_true');parser.add_argument('--partition-rows',type=int,default=10000);parser.add_argument('--out',type=Path,required=True);args=parser.parse_args();result=run(args.rows,args.history,args.partition_rows);args.out.write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result),flush=True)
