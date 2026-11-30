"""Temporary full-source observation index. All visibility checks remain in task_views.

Integer microseconds avoid floating timestamp precision loss and ISO lexical edge
cases. Index records include the complete signed source row and its original row
number. SQL only chooses time/entity candidates; the shared compiler decides PIT.
"""
from datetime import datetime, timezone
import json
import sqlite3
from .contracts import FoundationError
from .temporal import parse_time

_EPOCH=datetime(1970,1,1,tzinfo=timezone.utc)


def micros(stamp):
    delta=stamp-_EPOCH
    return (delta.days*86400+delta.seconds)*1_000_000+delta.microseconds


class PartitionSourceIndex:
    def __init__(self,path,sem,shifted):
        self.sem=sem
        self.db=sqlite3.connect(path)
        try:
            self.db.execute('PRAGMA cache_size=-16384')
            self.db.execute('PRAGMA temp_store=FILE')
            self.db.execute('PRAGMA journal_mode=OFF')
            self.db.execute('PRAGMA synchronous=OFF')
            self.db.execute('CREATE TABLE obs(entity TEXT NOT NULL, tick INTEGER NOT NULL, rowno INTEGER PRIMARY KEY, stamp TEXT NOT NULL, record TEXT NOT NULL)')
            self.db.execute('CREATE '+('UNIQUE ' if shifted else '')+'INDEX obs_time ON obs(entity,tick'+('' if shifted else ',rowno')+')')
        except BaseException:
            self.close();raise

    def add(self,rowno,row):
        sem=self.sem;entity=row.get(sem.entity_key)
        if not entity or not entity.strip():raise FoundationError('Missing indexed entity')
        stamp=parse_time(row.get(sem.event_time),sem.time_zone,name='indexed event_time')
        try:self.db.execute('INSERT INTO obs VALUES(?,?,?,?,?)',(entity,micros(stamp),rowno,stamp.isoformat(),json.dumps(row,ensure_ascii=False,separators=(',',':'))))
        except sqlite3.IntegrityError as exc:raise FoundationError('Duplicate entity/event time: fixed horizon requires an unambiguous observed target; review revisions first') from exc

    def finish(self):self.db.commit()

    def history(self,entity,lower,decision):
        cursor=self.db.execute('SELECT stamp,rowno,record FROM obs WHERE entity=? AND tick>=? AND tick<? ORDER BY tick DESC,rowno DESC',(entity,micros(lower),micros(decision)))
        try:
            for stamp,rowno,record in cursor:yield datetime.fromisoformat(stamp),rowno,json.loads(record)
        finally:cursor.close()

    def target(self,entity,stamp):
        hit=self.db.execute('SELECT rowno,record FROM obs WHERE entity=? AND tick=?',(entity,micros(stamp))).fetchone()
        return (hit[0],json.loads(hit[1])) if hit else None

    def close(self):self.db.close()


class PartitionRelationIndex:
    """Disk-backed exact-key candidates, preserving original source order.

    Visibility, cardinality and time filtering are deliberately delegated to the
    canonical compiler. Limit candidate materialization before fetching rows.
    """
    def __init__(self,path):
        self.db=sqlite3.connect(path)
        try:
            self.db.execute('PRAGMA cache_size=-16384')
            self.db.execute('PRAGMA temp_store=FILE')
            self.db.execute('CREATE TABLE candidate(relation TEXT, key TEXT, rowno INTEGER, record TEXT, PRIMARY KEY(relation,key,rowno)) WITHOUT ROWID')
        except BaseException:
            self.close();raise

    def add(self,relations,rowno,row):
        doc=json.dumps(row,ensure_ascii=False,separators=(',',':'))
        for rel in relations:
            key=row.get(rel['right_key'])
            if key is not None and str(key).strip():
                self.db.execute('INSERT INTO candidate VALUES(?,?,?,?)',(rel['name'],key,rowno,doc))

    def finish(self):self.db.commit()

    def matches(self,relation,key,budget):
        # Bound peak memory independently of the per-partition total budget.
        cap=min(4096,budget)
        if cap<0:raise FoundationError('Partition relation candidate budget exceeded')
        hits=self.db.execute('SELECT rowno,record FROM candidate WHERE relation=? AND key=? ORDER BY rowno LIMIT ?', (relation,key,cap+1)).fetchall()
        if len(hits)>cap:raise FoundationError('Partition relation candidate budget exceeded; aggregate dense keys or reduce partition_rows')
        return [(pos,json.loads(record)) for pos,record in hits]

    def close(self):self.db.close()
