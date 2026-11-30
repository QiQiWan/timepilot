"""Exact disk-backed structural relation audit for full reviewed sources.

No temporal eligibility claim; match counts use original key multiplicities.
Effective intervals are checked in sorted key/time order, without retaining
all rows in Python. Source bytes are checked before and after each scan.
"""
import csv
import sqlite3
import tempfile
from pathlib import Path
from .contracts import FoundationError
from .service import hash_file
from .audit_index import MAX_AUDIT_ROWS
from .temporal import parse_time,parse_validity_interval
from .partition_source_index import micros

MAX_RELATION_ROWS=4_000_000


def scan(source):
    count=source['manifest']['row_count'];sha=source['version']['data_sha256']
    if not 1<=count<=MAX_AUDIT_ROWS or hash_file(source['path'])!=sha:raise FoundationError('Relation audit source count or checksum mismatch')
    n=0
    with source['path'].open(newline='',encoding='utf-8-sig') as stream:
        reader=csv.DictReader(stream)
        if reader.fieldnames!=source['columns']:raise FoundationError('Relation audit source columns mismatch')
        for n,row in enumerate(reader,1):
            if n>count or None in row or any(v is None for v in row.values()):raise FoundationError('Relation audit source row mismatch')
            yield row
    if n!=count or hash_file(source['path'])!=sha:raise FoundationError('Relation audit source changed during scan')


def audit(service,pid,spec):
    from .entity_mappings import relation_mapping,MappingIndex
    service.catalog.get(pid);assets={};total=0
    for binding in spec.assets:
        sem,source,_=service.semantic(pid,binding.asset_id,binding.version_id,binding.semantic_sha256)
        count=source['manifest']['row_count'];total+=count;assets[binding.alias]=(sem,source)
        if not 1<=count<=MAX_AUDIT_ROWS or total>MAX_RELATION_ROWS:raise FoundationError('Relation audit exceeds 1m rows per source or 4m aggregate rows')
    if not spec.relations:return {'status':'review_required','scope':'no relations; verified source contracts','checked_source_rows':total,'relations':[],'writes_performed':0,'requires_confirmation':True}
    reports=[]
    with tempfile.TemporaryDirectory(prefix='tp-rel-audit-') as tmp:
        db=sqlite3.connect(Path(tmp)/'audit.sqlite3')
        try:
            db.execute('PRAGMA cache_size=-16384');db.execute('PRAGMA temp_store=FILE');db.execute('PRAGMA journal_mode=OFF');db.execute('PRAGMA synchronous=OFF')
            for relation in spec.relations:
                lsem,ls=assets[relation.left_alias];rsem,rs=assets[relation.right_alias];ln=ls['manifest']['row_count'];rn=rs['manifest']['row_count']
                if relation.left_key not in {f.source_column for f in lsem.fields} or relation.right_key not in {f.source_column for f in rsem.fields}:raise FoundationError('Relation key is absent from a reviewed asset')
                mapping=relation_mapping(service,pid,relation,lsem,rsem);idx=MappingIndex(mapping) if mapping else None
                db.executescript('DROP TABLE IF EXISTS l;DROP TABLE IF EXISTS r;DROP TABLE IF EXISTS intervals;CREATE TABLE l(key TEXT PRIMARY KEY,n INTEGER NOT NULL) WITHOUT ROWID;CREATE TABLE r(key TEXT PRIMARY KEY,n INTEGER NOT NULL) WITHOUT ROWID;CREATE TABLE intervals(key TEXT,start INTEGER,end INTEGER);')
                blockers=[];warnings=[];mapped=0
                for row in scan(ls):
                    key=row.get(relation.left_key)
                    if idx:
                        if 'source_system' in row and row['source_system']!=mapping['source_system']:continue
                        event=parse_time(row.get(lsem.event_time),lsem.time_zone,name='mapping anchor event time');hit=idx.candidate(key,event)
                        if not hit:continue
                        key=hit[3]['canonical_id'];mapped+=1
                    if key is not None and str(key).strip():db.execute('INSERT INTO l VALUES(?,1) ON CONFLICT(key) DO UPDATE SET n=n+1',(key,))
                has_intervals=relation.temporal_join=='asof_valid' and bool(rsem.valid_from and rsem.valid_to)
                for row in scan(rs):
                    key=row.get(relation.right_key)
                    if key is None or not str(key).strip():continue
                    db.execute('INSERT INTO r VALUES(?,1) ON CONFLICT(key) DO UPDATE SET n=n+1',(key,))
                    if has_intervals:
                        start,end=parse_validity_interval(row,rsem);db.execute('INSERT INTO intervals VALUES(?,?,?)',(key,micros(start),micros(end)))
                matched,pairs=db.execute('SELECT COALESCE(SUM(l.n),0),COALESCE(SUM(l.n*r.n),0) FROM l JOIN r USING(key)').fetchone()
                max_right=db.execute('SELECT COALESCE(MAX(n),0) FROM r').fetchone()[0]
                if mapping:warnings.append('Mapping validity checked by anchor event; mapping publication and source key visibility are checked at each decision in TaskView')
                if relation.temporal_join=='current' and max_right>1:blockers.append('Static dimension has multiple rows per join key')
                if relation.temporal_join=='asof_valid':
                    if not has_intervals:blockers.append('Time-aware dimension lacks reviewed validity intervals')
                    else:
                        last_key=None;last_end=None
                        for key,start,end in db.execute('SELECT key,start,end FROM intervals ORDER BY key,start,end'):
                            if end<=start or (key==last_key and start<last_end):blockers.append('Dimension has overlapping/invalid effective intervals');break
                            last_key,last_end=key,end
                if matched<ln:warnings.append(f'{ln-matched} anchor rows have no structural key match')
                if relation.temporal_join in ('asof_valid','lookback_event_count','graph_snapshot','asof_external'):warnings.append('Temporal publication/validity eligibility is verified per sample only at TaskView compilation')
                reports.append({'relation':relation.name,'temporal_join':relation.temporal_join,'left_rows':ln,'right_rows':rn,'matched_left_rows_by_key':matched,'unmatched_left_rows_by_key':ln-matched,'potential_raw_pairs':pairs,'max_right_rows_per_key':max_right,'status':'blocked' if blockers else 'review_required',**({'mapping_set_id':relation.crosswalk_id,'mapped_anchor_rows':mapped} if mapping else {}),'blockers':blockers,'warnings':warnings})
                db.commit()
        finally:db.close()
    return {'status':'blocked' if any(r['blockers'] for r in reports) else 'review_required','scope':'full structural key audit; temporal PIT is deferred to TaskView','checked_source_rows':total,'relations':reports,'writes_performed':0,'requires_confirmation':True,'audit_backend':'sqlite_disk_full_scan'}
