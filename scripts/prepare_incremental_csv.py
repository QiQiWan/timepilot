"""Prepare a new immutable CSV snapshot from an append-only update.
Use the existing project import/semantic review to publish the result.
This utility never changes existing data, model, or project records.
"""
from __future__ import annotations
import argparse,csv,hashlib,json,os,sqlite3,tempfile
from pathlib import Path
from contextlib import closing
MAX_ROWS=1_000_000
MAX_BYTES=1024**3

def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
    return h.hexdigest()

def encode(values):return json.dumps(values,ensure_ascii=False,separators=(',',':'))

def prepare(base,delta,output,keys,base_sha256,delta_sha256):
    base,delta,output=map(Path,(base,delta,output))
    if output.exists():raise ValueError('Output directory already exists; choose a new snapshot directory')
    if not keys or len(keys)!=len(set(keys)):raise ValueError('Provide distinct primary-key columns')
    if any(p.stat().st_size>MAX_BYTES for p in (base,delta)):raise ValueError('Input exceeds 1 GiB file budget')
    if digest(base)!=base_sha256 or digest(delta)!=delta_sha256:raise ValueError('Input SHA256 mismatch')
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.incremental-',dir=output.parent) as work:
        work=Path(work);stage=work/'snapshot';stage.mkdir();out=stage/'data.csv'
        with closing(sqlite3.connect(work/'keys.sqlite')) as db,base.open(encoding='utf-8-sig',newline='') as f,delta.open(encoding='utf-8-sig',newline='') as g,out.open('w',encoding='utf-8',newline='') as o:
            db.execute('CREATE TABLE keys(k TEXT PRIMARY KEY,sha TEXT NOT NULL) WITHOUT ROWID')
            a,b=csv.DictReader(f),csv.DictReader(g);fields=a.fieldnames
            if not fields or len(set(fields))!=len(fields) or any(not c for c in fields) or b.fieldnames!=fields or not set(keys)<=set(fields):raise ValueError('Exact matching headers and primary-key columns required')
            w=csv.DictWriter(o,fieldnames=fields);w.writeheader();counts={'base_rows':0,'delta_rows':0,'inserted_rows':0,'identical_replays':0};written=0
            for phase,reader in [('base',a),('delta',b)]:
                for row in reader:
                    counts[phase+'_rows']+=1
                    if counts[phase+'_rows']>MAX_ROWS:raise ValueError('Input row budget exceeded')
                    if None in row or any(v is None for v in row.values()) or any(not row[k].strip() for k in keys):raise ValueError('Invalid row width or blank primary key')
                    key=encode([row[k] for k in keys]);sig=hashlib.sha256(encode([row[k] for k in fields]).encode()).hexdigest()
                    old=db.execute('SELECT sha FROM keys WHERE k=?',(key,)).fetchone()
                    if old:
                        if phase=='base' or old[0]!=sig:raise ValueError(f'Duplicate or conflicting primary key in {phase} row {counts[phase+"_rows"]}')
                        counts['identical_replays']+=1;continue
                    db.execute('INSERT INTO keys VALUES(?,?)',(key,sig));w.writerow(row);written+=1
                    if phase=='delta':counts['inserted_rows']+=1
                    if written>MAX_ROWS:raise ValueError('Combined row budget exceeded')
                    if written%10000==0:
                        o.flush();db.commit()
                        if out.stat().st_size>MAX_BYTES:raise ValueError('Output exceeds 1 GiB file budget')
            o.flush();os.fsync(o.fileno());db.commit()
        if out.stat().st_size>MAX_BYTES or digest(base)!=base_sha256 or digest(delta)!=delta_sha256:raise ValueError('Input changed or output exceeds budget')
        receipt={'format':'timepilot-append-snapshot-v1','primary_key':keys,'columns':fields,'base_sha256':base_sha256,'delta_sha256':delta_sha256,'output_sha256':digest(out),'output_rows':written,**counts,'scope':'append-only CSV preparation; import, semantic review and publication required'}
        with (stage/'receipt.json').open('w',encoding='utf-8') as r:json.dump(receipt,r,ensure_ascii=False,indent=2);r.flush();os.fsync(r.fileno())
        if output.exists():raise ValueError('Output directory already exists')
        os.rename(stage,output)
    return receipt

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--base',required=True);p.add_argument('--delta',required=True);p.add_argument('--output',required=True);p.add_argument('--key',action='append',required=True);p.add_argument('--base-sha256',required=True);p.add_argument('--delta-sha256',required=True);a=p.parse_args()
    print(json.dumps(prepare(a.base,a.delta,a.output,a.key,a.base_sha256,a.delta_sha256),ensure_ascii=False,indent=2))
if __name__=='__main__':main()
