"""Offline research replay of an exported numeric model on a signed prepared CSV.
No labels are accepted. Feature engineering and source provenance remain the
caller's responsibility; this does not approve or deploy a model in production.
"""
from __future__ import annotations
import csv
import hashlib
import json
import math
import os
import sqlite3
import tempfile
from pathlib import Path
from .contracts import FoundationError,content_sha
from .service import hash_file
from .temporal import parse_time
from .partition_model_results import predict,_write

INPUT_META=('sample_id','entity_id','decision_at','target_at','feature_available_at')
OUTPUT=(*INPUT_META,'prediction')
MAX_ROWS=1_000_000
MAX_BYTES=1024**3


def run(model_path,input_path,output_dir,*,model_sha256,input_sha256,partition_rows=10000,progress=lambda *a:None):
    model_path,input_path,output_dir=map(Path,(model_path,input_path,output_dir))
    if not 100<=partition_rows<=20000:raise FoundationError('Inference partition size must be 100–20,000')
    if output_dir.exists():raise FoundationError('Output directory must not exist')
    if model_path.stat().st_size>2*1024*1024 or input_path.stat().st_size>MAX_BYTES:raise FoundationError('Inference input exceeds byte budget')
    raw=model_path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=model_sha256 or hash_file(input_path)!=input_sha256:raise FoundationError('Frozen model or prepared input digest mismatch')
    try:model=json.loads(raw);features=model['features'];mode=model['mode']
    except (KeyError,ValueError,TypeError) as exc:raise FoundationError('Invalid frozen model document') from exc
    if model.get('format')!='partition-frozen-regression-v1' or not isinstance(features,list) or not 1<=len(features)<=32 or any(not isinstance(v,str) or not v or v in INPUT_META or v in ('target','actual','prediction','source_row','label_mature_at') for v in features) or len(set(features))!=len(features) or mode not in ('auto','ridge'):raise FoundationError('Invalid prepared inference feature contract')
    cutoff=parse_time(model['final_from'],None,name='frozen final boundary')
    output_dir.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.prepared-inference-',dir=output_dir.parent) as tmp:
        root=Path(tmp);stage=root/'output';stage.mkdir();parts=[];rows=0;size=0;batch=[];values=[]
        db=sqlite3.connect(root/'membership.sqlite');db.execute('CREATE TABLE ids (sample_id TEXT PRIMARY KEY) WITHOUT ROWID')
        try:
            def flush():
                nonlocal size
                if not batch:return
                try:db.executemany('INSERT INTO ids VALUES (?)',[(r[0],) for r in batch]);db.commit()
                except sqlite3.IntegrityError as exc:raise FoundationError('Duplicate inference sample_id') from exc
                estimates=predict(model,values);number=len(parts)+1;path=stage/f'{number:05}.csv'
                with path.open('w',encoding='utf-8',newline='') as f:
                    writer=csv.writer(f);writer.writerow(OUTPUT);writer.writerows((*r,float(p)) for r,p in zip(batch,estimates));f.flush();os.fsync(f.fileno())
                size+=path.stat().st_size
                if size>MAX_BYTES:raise FoundationError('Inference output exceeds 1 GiB budget')
                parts.append({'partition':number,'rows':len(batch),'sha256':hash_file(path),'bytes':path.stat().st_size});batch.clear();values.clear();progress(rows)
            with input_path.open(encoding='utf-8-sig',newline='') as stream:
                reader=csv.DictReader(stream)
                if reader.fieldnames!=[*INPUT_META,*features]:raise FoundationError('Prepared inference CSV must contain exact identity/time and ordered feature columns; no labels')
                for row in reader:
                    rows+=1
                    if rows>MAX_ROWS or None in row or any(v is None for v in row.values()) or not row['sample_id'] or not row['entity_id'] or len(row['sample_id'])>1024 or len(row['entity_id'])>1024:raise FoundationError('Invalid inference row or row budget exceeded')
                    decision=parse_time(row['decision_at'],None,name='decision_at');target=parse_time(row['target_at'],None,name='target_at');known=parse_time(row['feature_available_at'],None,name='feature_available_at')
                    if not known<=decision<=target or decision<cutoff:raise FoundationError('Prepared inference clock violation or before frozen final boundary')
                    try:x=[float('nan') if mode=='auto' and not row[k].strip() else float(row[k]) for k in features]
                    except (TypeError,ValueError) as exc:raise FoundationError('Invalid prepared predictor') from exc
                    if any((not math.isfinite(v) or abs(v)>1e100) and not (mode=='auto' and not row[k].strip()) for k,v in zip(features,x)):raise FoundationError('Non-finite or out-of-range prepared predictor')
                    batch.append(tuple(row[k] for k in INPUT_META));values.append(x)
                    if len(batch)>=partition_rows:flush()
                flush()
            if rows<1 or hash_file(input_path)!=input_sha256 or hash_file(model_path)!=model_sha256:raise FoundationError('Empty or changed inference input')
            doc={'format':'prepared-partition-inference-v1','model_sha256':model_sha256,'input_sha256':input_sha256,'development_sha256':model['development_sha256'],'rows':rows,'columns':list(OUTPUT),'parts':parts,'production_eligible':False,'scope':'offline prepared-feature research replay; upstream feature provenance not certified'}
            doc['manifest_sha256']=content_sha(doc);_write(stage/'manifest.json',doc)
            if output_dir.exists():raise FoundationError('Output directory already exists')
            os.rename(stage,output_dir);return doc
        finally:db.close()
