"""Exact temporary uniqueness index for immutable large CSV sources."""
from contextlib import contextmanager
import json
import sqlite3
import tempfile
from pathlib import Path

MAX_AUDIT_ROWS = 1_000_000
DISK_THRESHOLD = 300_000

class _Namespace:
    def __init__(self, db, name):
        self.db, self.name = db, name

    def add_if_new(self, key):
        raw = json.dumps(key, ensure_ascii=False, separators=(',', ':'))
        return self.db.execute('INSERT OR IGNORE INTO keys VALUES (?,?)', (self.name, raw)).rowcount == 1

class _MemoryNamespace:
    def __init__(self):
        self.keys = set()

    def add_if_new(self, key):
        if key in self.keys:
            return False
        self.keys.add(key)
        return True

@contextmanager
def audit_indices(row_count, *, directory=None):
    if row_count <= DISK_THRESHOLD:
        yield lambda name: _MemoryNamespace()
        return
    with tempfile.TemporaryDirectory(prefix='tp-key-index-', dir=directory) as folder:
        db = sqlite3.connect(Path(folder) / 'keys.sqlite3')
        try:
            db.execute('PRAGMA cache_size=-8192')
            db.execute('PRAGMA journal_mode=OFF')
            db.execute('PRAGMA synchronous=OFF')
            db.execute('CREATE TABLE keys(namespace TEXT NOT NULL, key TEXT NOT NULL, PRIMARY KEY(namespace,key)) WITHOUT ROWID')
            yield lambda name: _Namespace(db, name)
        finally:
            db.close()
