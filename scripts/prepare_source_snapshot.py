"""Administrator-side, read-only incremental source capture.

Creates a candidate CSV snapshot, not a published project asset. Never execute
untrusted source configuration as a web request or run arbitrary SQL.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import re
import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from prepare_incremental_csv import MAX_BYTES, MAX_ROWS, digest, prepare

MAX_FILES = 1000
MAX_PAGES = 2000
MAX_RESPONSE = 16 * 1024**2
PAGE_SIZE = 1000
ID = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')


def canonical(doc):
    return json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def signature(doc):
    return hashlib.sha256(canonical(doc).encode()).hexdigest()


def validate(config):
    if not isinstance(config, dict):
        raise ValueError('Expected a source configuration object')
    kind = config.get('kind')
    allowed = {'directory': {'path', 'pattern'}, 'http': {'url', 'token_env', 'cursor_field', 'initial_cursor'},
               'sqlite': {'path', 'table', 'cursor_field', 'initial_cursor'}}
    common = {'kind', 'columns', 'primary_key'}
    if kind not in allowed or set(config) - common - allowed[kind]:
        raise ValueError('Unknown source kind or configuration field')
    cols = config.get('columns')
    if not isinstance(cols, dict) or not 1 <= len(cols) <= 512 or any(not isinstance(k,str) or not k.strip() or not isinstance(v,str) or not v.strip() for k,v in cols.items()) or len(set(cols.values())) != len(cols):
        raise ValueError('Provide distinct explicit output-to-source column mappings')
    keys = config.get('primary_key')
    if not isinstance(keys,list) or not keys or len(set(keys)) != len(keys) or not set(keys) <= set(cols):
        raise ValueError('Invalid primary key mapping')
    if kind in ('directory','sqlite') and not isinstance(config.get('path'),str):
        raise ValueError('Source path required')
    if kind == 'directory':
        pat = config.get('pattern','*.csv')
        if not isinstance(pat,str) or '/' in pat or '\\' in pat or '..' in pat or not pat.endswith('.csv'):
            raise ValueError('Directory capture supports a flat CSV filename pattern')
    else:
        if config.get('cursor_field') not in cols.values() or type(config.get('initial_cursor')) is not int or not -1 <= config['initial_cursor'] < 2**63-1:
            raise ValueError('Explicit mapped integer cursor and initial_cursor required')
    if kind == 'sqlite':
        if not all(isinstance(v,str) and ID.fullmatch(v) for v in [config.get('table'), *cols.values()]):
            raise ValueError('SQLite requires plain table and column identifiers, not SQL')
    if kind == 'http':
        if not isinstance(config.get('url'),str):
            raise ValueError('HTTP endpoint required')
        url = urlsplit(config['url'])
        if not url.hostname or url.username or url.password or url.query or url.fragment or (url.scheme != 'https' and not (url.scheme == 'http' and url.hostname in ('127.0.0.1','::1','localhost'))):
            raise ValueError('Use HTTPS (HTTP only on loopback), no embedded credential, query or redirect')
        if config.get('token_env') is not None and (not isinstance(config['token_env'],str) or not ID.fullmatch(config['token_env'])):
            raise ValueError('Specify an environment variable name, not a credential')
    return config


def scalar(value):
    if value is None:
        return ''
    if isinstance(value,str):
        return value
    if type(value) is int or (type(value) is float and math.isfinite(value)):
        return str(value)
    raise ValueError('Mapped source values must be text, finite numeric or null')


def directory_rows(cfg, previous):
    root = Path(cfg['path']).resolve(strict=True)
    if not root.is_dir():
        raise ValueError('Directory source required')
    files = sorted(root.glob(cfg.get('pattern','*.csv')))
    if len(files) > MAX_FILES:
        raise ValueError('File count budget exceeded')
    prior = previous.get('files',{})
    seen = {}; total_bytes=0
    for f in files:
        if f.is_symlink() or not f.is_file() or f.stat().st_size > MAX_BYTES:
            raise ValueError('Invalid or oversized directory source file')
        total_bytes+=f.stat().st_size
        if total_bytes>MAX_BYTES:raise ValueError('Directory source total byte budget exceeded')
        seen[f.name] = digest(f)
    if any(seen.get(k) != v for k,v in prior.items()):
        raise ValueError('Previously captured file changed or disappeared; use reviewed correction workflow')
    for f in files:
        if f.name in prior:
            continue
        with f.open(encoding='utf-8-sig',newline='') as src:
            reader = csv.DictReader(src)
            if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames) or not set(cfg['columns'].values()) <= set(reader.fieldnames):
                raise ValueError('Missing or ambiguous CSV source columns')
            for row in reader:
                if None in row or any(v is None for v in row.values()):
                    raise ValueError('Invalid CSV row width')
                yield row
        if digest(f) != seen[f.name]:
            raise ValueError('Source file changed during capture')
    if any(not f.is_file() or f.is_symlink() or digest(f)!=seen[f.name] for f in files):
        raise ValueError('Directory source changed before capture completion')
    previous['files'] = seen


def sqlite_rows(cfg, previous):
    path = Path(cfg['path']).resolve(strict=True)
    # Normal read-only SQLite transaction respects committed WAL content.
    # Explicitly do not use immutable=1 on a live database.
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=5)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('BEGIN')
        table = cfg['table']
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=? AND upper(ltrim(sql)) NOT LIKE 'CREATE VIRTUAL TABLE%'",(table,)).fetchone():
            raise ValueError('SQLite source must be an ordinary table')
        col = cfg['cursor_field']
        fields={r['name'] for r in db.execute(f'PRAGMA table_info("{table}")')}
        if not set(cfg['columns'].values())<=fields:raise ValueError('Mapped SQLite column does not exist')
        if db.execute(f"SELECT 1 FROM \"{table}\" WHERE typeof(\"{col}\")!='integer' LIMIT 1").fetchone():raise ValueError('SQLite cursor must contain only integers')
        selection = ','.join('"'+v+'"' for v in cfg['columns'].values())
        # One snapshot query; duplicate watermarks cannot hide on page boundaries.
        for row in db.execute(f'SELECT {selection} FROM "{table}" WHERE "{col}">? ORDER BY "{col}"',(previous['cursor'],)):
            yield dict(row)


def http_rows(cfg, previous):
    import httpx
    headers = {'Accept':'application/json'}
    if cfg.get('token_env'):
        token = os.environ.get(cfg['token_env'])
        if not token:
            raise ValueError('Required credential environment variable is unset')
        headers['Authorization'] = 'Bearer '+token
    cursor = previous['cursor']
    with httpx.Client(follow_redirects=False,timeout=10,trust_env=False,headers=headers) as client:
        for _ in range(MAX_PAGES):
            for attempt in range(3):
                try:
                    with client.stream('GET',cfg['url'],params={'after':cursor,'limit':PAGE_SIZE}) as resp:
                        if resp.status_code in (429,500,502,503,504):
                            raise httpx.TransportError('Retryable source status')
                        if resp.status_code != 200:
                            raise ValueError(f'HTTP source status {resp.status_code}; redirects are not followed')
                        chunks = bytearray()
                        for chunk in resp.iter_bytes():
                            chunks.extend(chunk)
                            if len(chunks)>MAX_RESPONSE:
                                raise ValueError('HTTP page response exceeds budget')
                        page = json.loads(chunks)
                    break
                except httpx.TransportError:
                    if attempt == 2:
                        raise ValueError('HTTP source unavailable after 3 attempts') from None
                    time.sleep(.1*2**attempt)
            if not isinstance(page,dict) or not isinstance(page.get('items'),list) or type(page.get('has_more')) is not bool or len(page['items'])>PAGE_SIZE or (page['has_more'] and not page['items']):
                raise ValueError('Invalid cursor page; expected items and has_more')
            for row in page['items']:
                yield row
                # Outer writer has validated and advanced the cursor.
                cursor = previous['cursor']
            if not page['has_more']:
                return
        raise ValueError('HTTP page budget exceeded')


def capture(config, output, *, previous=None, previous_sha256=None):
    cfg = dict(validate(config))
    if cfg['kind'] in ('directory','sqlite'):cfg['path']=str(Path(cfg['path']).resolve(strict=True))
    identity = signature({**cfg,'columns':list(cfg['columns'].items())})
    output = Path(output).absolute()
    if output.exists():
        raise ValueError('Choose a new immutable output directory')
    if (previous is None) != (previous_sha256 is None):
        raise ValueError('Previous snapshot and its connector receipt digest must be supplied together')
    state = {'files':{}} if cfg['kind']=='directory' else {'cursor':cfg['initial_cursor']}
    base = None
    if previous is not None:
        previous = Path(previous)
        raw = (previous/'connector.json').read_bytes()
        if hashlib.sha256(raw).hexdigest()!=previous_sha256:
            raise ValueError('Previous connector receipt SHA256 mismatch')
        parent = json.loads(raw)
        if parent.get('format')!='source-candidate-v1' or parent.get('configuration_sha256')!=identity:
            raise ValueError('Source configuration changed; start reviewed migration')
        base = previous/'data.csv'
        if digest(base)!=parent['data_sha256'] or digest(previous/'receipt.json')!=parent['merge_receipt_sha256']:
            raise ValueError('Previous snapshot integrity mismatch')
        state = parent['state']
    original_state = canonical(state)
    output.parent.mkdir(parents=True,exist_ok=True)
    # Single writer per destination; never overwrite an existing snapshot.
    lock = output.parent/('.'+output.name+'.capture.lock')
    fd = os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    try:
        with tempfile.TemporaryDirectory(prefix='.source-capture-',dir=output.parent) as work:
            work = Path(work)
            if base is None:
                base=work/'base.csv'
                with base.open('w',encoding='utf-8',newline='') as f:
                    csv.writer(f).writerow(cfg['columns'])
            base_sha=digest(base)
            if previous is not None and base_sha!=parent['data_sha256']:raise ValueError('Previous snapshot changed during capture')
            delta=work/'delta.csv'
            count=0
            with delta.open('w',encoding='utf-8',newline='') as f:
                writer=csv.DictWriter(f,fieldnames=list(cfg['columns']));writer.writeheader()
                stream={'directory':directory_rows,'sqlite':sqlite_rows,'http':http_rows}[cfg['kind']](cfg,state)
                with closing(stream):
                    for row in stream:
                        if not isinstance(row,dict) or not set(cfg['columns'].values())<=set(row):
                            raise ValueError('Missing mapped source field')
                        if cfg['kind']!='directory':
                            cursor=row[cfg['cursor_field']]
                            if type(cursor) is not int or not state['cursor']<cursor<2**63:
                                raise ValueError('Source cursor must be strictly increasing integer')
                            state['cursor']=cursor
                        writer.writerow({name:scalar(row[source]) for name,source in cfg['columns'].items()})
                        count+=1
                        if count>MAX_ROWS:
                            raise ValueError('Source row budget exceeded')
                        if count%1000==0:
                            f.flush()
                            if delta.stat().st_size>MAX_BYTES:
                                raise ValueError('Source byte budget exceeded')
            if delta.stat().st_size>MAX_BYTES:
                raise ValueError('Source byte budget exceeded')
            if previous is not None and count==0 and canonical(state)==original_state:
                return {'status':'unchanged','data_sha256':parent['data_sha256'],'previous_receipt_sha256':previous_sha256,'rows_received':0}
            candidate=work/'candidate'
            merged=prepare(base,delta,candidate,cfg['primary_key'],base_sha,digest(delta))
            receipt={'format':'source-candidate-v1','configuration_sha256':identity,'kind':cfg['kind'],
                     'state':state,'previous_receipt_sha256':previous_sha256,'data_sha256':merged['output_sha256'],
                     'merge_receipt_sha256':digest(candidate/'receipt.json'),'rows_received':count,'output_rows':merged['output_rows'],
                     'inserted_rows':merged['inserted_rows'],'identical_replays':merged['identical_replays'],
                     'status':'awaiting_import_and_semantic_review'}
            with (candidate/'connector.json').open('w',encoding='utf-8') as f:
                f.write(canonical(receipt)+'\n');f.flush();os.fsync(f.fileno())
            if output.exists():
                raise ValueError('Output directory already exists')
            os.rename(candidate,output)
            return {**receipt,'connector_receipt_sha256':digest(output/'connector.json')}
    finally:
        os.close(fd);lock.unlink(missing_ok=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config',required=True,type=Path);p.add_argument('--output',required=True,type=Path)
    p.add_argument('--previous',type=Path);p.add_argument('--previous-sha256')
    args=p.parse_args()
    print(json.dumps(capture(json.loads(args.config.read_text(encoding='utf-8')),args.output,previous=args.previous,previous_sha256=args.previous_sha256),ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
