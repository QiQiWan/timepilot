"""Prepare a corrected immutable CSV version with explicit row-level revision clocks.

JSON Lines patch records: {"key": {"id": "0001"}, "expected_row_sha256": "...",
"changes": {"price": "12.3"}, "known_at": "2026-01-03T00:00:00+00:00",
"reason": "Corrected source invoice"}. All CSV values remain strings. This tool
never modifies an existing snapshot or publishes a semantic approval.
"""
from __future__ import annotations
import argparse, csv, hashlib, json, os, sqlite3, tempfile
from datetime import datetime, timezone
from pathlib import Path
from contextlib import closing
from prepare_incremental_csv import digest, encode, MAX_ROWS, MAX_BYTES

MAX_PATCHES=10_000
MAX_PATCH_BYTES=32*1024**2


def clock(value):
    if not isinstance(value,str):raise ValueError('Explicit timestamp string required')
    dt=datetime.fromisoformat(value.replace('Z','+00:00'))
    if dt.tzinfo is None:raise ValueError('Timestamp requires UTC offset')
    return dt.astimezone(timezone.utc)


def row_sha(row,fields):
    return hashlib.sha256(encode([row[k] for k in fields]).encode()).hexdigest()


def prepare(base,patch,output,keys,revision_clock,event_clock,base_sha256,patch_sha256,mutable_columns):
    base,patch,output=map(Path,(base,patch,output))
    if output.exists():raise ValueError('Output directory already exists')
    if not keys or len(keys)!=len(set(keys)) or revision_clock in keys or event_clock==revision_clock:
        raise ValueError('Distinct primary key and revision/event clocks required')
    if not mutable_columns or len(mutable_columns)!=len(set(mutable_columns)) or set(mutable_columns)&set([*keys,revision_clock,event_clock]):
        raise ValueError('Explicit mutable columns must exclude business key and clocks')
    if base.stat().st_size>MAX_BYTES or patch.stat().st_size>MAX_PATCH_BYTES:raise ValueError('Input file budget exceeded')
    if digest(base)!=base_sha256 or digest(patch)!=patch_sha256:raise ValueError('Input SHA256 mismatch')
    output.parent.mkdir(parents=True,exist_ok=True)
    now=datetime.now(timezone.utc);patches={}
    with patch.open(encoding='utf-8-sig') as stream:
        for line in stream:
            d=json.loads(line)
            if not isinstance(d,dict) or set(d)!={'key','expected_row_sha256','changes','known_at','reason'}:
                raise ValueError('Invalid patch fields')
            if not isinstance(d['key'],dict) or set(d['key'])!=set(keys) or any(not isinstance(v,str) or not v.strip() for v in d['key'].values()):raise ValueError('Invalid patch primary key')
            if not isinstance(d['changes'],dict) or not d['changes'] or any(not isinstance(v,str) for v in d['changes'].values()):raise ValueError('Changes must be explicit nonempty string field mapping')
            if not set(d['changes'])<=set(mutable_columns):raise ValueError('Patch changes undeclared mutable columns or business key / clocks')
            if not isinstance(d['expected_row_sha256'],str) or len(d['expected_row_sha256'])!=64 or any(c not in '0123456789abcdef' for c in d['expected_row_sha256']):raise ValueError('Expected row SHA256 required')
            if not isinstance(d['reason'],str) or not 12<=len(d['reason'].strip())<=800:raise ValueError('Revision reason must contain 12-800 characters')
            if clock(d['known_at'])>now:raise ValueError('Future revision clock rejected')
            k=encode([d['key'][c] for c in keys])
            if k in patches or len(patches)>=MAX_PATCHES:raise ValueError('Duplicate patch key or patch budget exceeded')
            patches[k]=d
    if not patches:raise ValueError('No corrections supplied')
    with tempfile.TemporaryDirectory(prefix='.revision-',dir=output.parent) as tmp:
        tmp=Path(tmp);stage=tmp/'snapshot';stage.mkdir();data=stage/'data.csv';ledger=stage/'revisions.jsonl'
        with closing(sqlite3.connect(tmp/'keys.sqlite')) as db,base.open(encoding='utf-8-sig',newline='') as f,data.open('w',encoding='utf-8',newline='') as out,ledger.open('w',encoding='utf-8') as log:
            db.execute('CREATE TABLE keys(k TEXT PRIMARY KEY) WITHOUT ROWID')
            reader=csv.DictReader(f);fields=reader.fieldnames
            if not fields or len(fields)!=len(set(fields)) or any(not c for c in fields) or not set([*keys,event_clock,revision_clock,*mutable_columns])<=set(fields):raise ValueError('Missing or duplicate CSV fields')
            if any(not set(d['changes'])<=set(fields) for d in patches.values()):raise ValueError('Unknown change column')
            writer=csv.DictWriter(out,fieldnames=fields);writer.writeheader();rows=changed=0
            for row in reader:
                rows+=1
                if rows>MAX_ROWS or None in row or any(v is None for v in row.values()) or any(not row[c].strip() for c in keys):raise ValueError('Invalid CSV row or row budget exceeded')
                k=encode([row[c] for c in keys])
                try:db.execute('INSERT INTO keys VALUES(?)',(k,))
                except sqlite3.IntegrityError as exc:raise ValueError('Duplicate primary key in base') from exc
                event=clock(row[event_clock]);prior=clock(row[revision_clock])
                if not event<=prior<=now:raise ValueError('Invalid initial revision clock: require event <= known <= now')
                d=patches.pop(k,None)
                if d:
                    sha=row_sha(row,fields);known=clock(d['known_at'])
                    if sha!=d['expected_row_sha256']:raise ValueError('Stale expected row SHA256')
                    if known<=prior or known<event:raise ValueError('Correction clock must follow previous revision and event')
                    if all(row[c]==v for c,v in d['changes'].items()):raise ValueError('Correction changes no data values')
                    new={**row,**d['changes'],revision_clock:known.isoformat()}
                    log.write(json.dumps({'source_row':rows,'key':d['key'],'before_sha256':sha,'after_sha256':row_sha(new,fields),'before':row,'after':new,'known_at':known.isoformat(),'recorded_at':now.isoformat(),'reason':d['reason'].strip()},ensure_ascii=False,sort_keys=True,allow_nan=False)+'\n')
                    row=new;changed+=1
                writer.writerow(row)
                if rows%10000==0:
                    out.flush();log.flush();db.commit()
                    if data.stat().st_size+ledger.stat().st_size>MAX_BYTES:raise ValueError('Output storage budget exceeded')
            if patches:raise ValueError('Correction key not found in base snapshot')
            for stream in (out,log):stream.flush();os.fsync(stream.fileno())
        if data.stat().st_size+ledger.stat().st_size>MAX_BYTES or digest(base)!=base_sha256 or digest(patch)!=patch_sha256:raise ValueError('Input changed or output storage budget exceeded')
        receipt={'format':'timepilot-revision-snapshot-v1','primary_key':keys,'mutable_columns':mutable_columns,'event_clock':event_clock,'revision_clock':revision_clock,'base_sha256':base_sha256,'patch_sha256':patch_sha256,'output_sha256':digest(data),'ledger_sha256':digest(ledger),'rows':rows,'revised_rows':changed,'recorded_at':now.isoformat(),'scope':'corrected snapshot only; retain base for prior vintages and import with explicit revision availability semantics'}
        with (stage/'receipt.json').open('w',encoding='utf-8') as f:json.dump(receipt,f,ensure_ascii=False,indent=2);f.flush();os.fsync(f.fileno())
        if output.exists():raise ValueError('Output directory already exists')
        os.rename(stage,output)
    return receipt


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('base','patch','output','revision-clock','event-clock','base-sha256','patch-sha256'):p.add_argument('--'+name,required=True)
    p.add_argument('--key',action='append',required=True);p.add_argument('--mutable',action='append',required=True);a=p.parse_args()
    print(json.dumps(prepare(a.base,a.patch,a.output,a.key,a.revision_clock,a.event_clock,a.base_sha256,a.patch_sha256,a.mutable),ensure_ascii=False,indent=2))
if __name__=='__main__':main()
