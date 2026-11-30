"""Durable single-host partition exports. Replay from the signed request.

The worker lock covers execution and publication; cancellation is cooperative
until a database-serialized publishing boundary. No partially built asset is
made visible. Interrupted attempts reuse verified completed chunks; explicit
failures or cancellation clear the private checkpoints.
"""
import logging
import shutil
from pathlib import Path
from uuid import uuid4
from .contracts import FoundationError, content_sha
from .service import json_text, utcnow
from .standardization_jobs import StandardizationJobs, MAX_ATTEMPTS
from .partitioned_views import PartitionedViewInput, create, _root, checkpoint_root
from timepilot.project_migrations import catalog_startup_lock
from timepilot.enterprise_security import SecurityError

LOG=logging.getLogger(__name__)


class Cancelled(Exception):
    pass


class PartitionJobs(StandardizationJobs):
    # Share the existing owner/role enforcement and signed document reader,
    # but use a separate queue, worker lock and cancellation state machine.
    def __init__(self,service):
        self.service=service;self.catalog=service.catalog
        self.lock=Path(service.root)/'partition-worker.lock'
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS df_partition_jobs(
                job_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, owner_id TEXT NOT NULL,
                status TEXT NOT NULL, phase TEXT NOT NULL, request TEXT NOT NULL,
                request_sha256 TEXT NOT NULL, result TEXT, result_sha256 TEXT, error TEXT,
                attempts INTEGER NOT NULL DEFAULT 0, done INTEGER NOT NULL DEFAULT 0,
                total INTEGER NOT NULL DEFAULT 0, cancel_requested INTEGER NOT NULL DEFAULT 0,
                commit_started INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL)''')
            if 'commit_started' not in {r[1] for r in db.execute('PRAGMA table_info(df_partition_jobs)')}:
                db.execute('ALTER TABLE df_partition_jobs ADD COLUMN commit_started INTEGER NOT NULL DEFAULT 0')
                db.execute("UPDATE df_partition_jobs SET commit_started=1 WHERE phase='publishing'")
            db.execute('CREATE INDEX IF NOT EXISTS idx_partition_jobs ON df_partition_jobs(project_id,owner_id,created_at)')

    def _row(self,pid,jid,actor):
        with self.catalog._db() as db:
            row=db.execute('SELECT * FROM df_partition_jobs WHERE project_id=? AND job_id=? AND owner_id=?',(pid,jid,actor)).fetchone()
        if not row:raise KeyError('Partition job not found')
        return dict(row)

    def _public(self,row):
        result={k:row[k] for k in ('job_id','project_id','status','phase','attempts','done','total','cancel_requested','commit_started','error','created_at','updated_at')}
        if row['result'] is not None:result['result']=self._document(row,'result')
        return result

    def list(self,pid):
        actor=self._actor(pid,write=False)
        with self.catalog._db() as db:
            rows=db.execute("SELECT * FROM df_partition_jobs WHERE project_id=? AND owner_id=? ORDER BY CASE WHEN status IN ('queued','running') THEN 0 ELSE 1 END,created_at DESC,rowid DESC LIMIT 50",(pid,actor)).fetchall()
        return {'items':[self._public(dict(row)) for row in rows]}

    def submit(self,pid,request):
        actor=self._actor(pid)
        if not request.specification.confirm:raise FoundationError('Confirm partitioned feature export')
        doc=request.model_dump(mode='json');raw=json_text(doc);digest=content_sha(doc)
        if len(raw)>350_000:raise FoundationError('Partition request too large')
        jid=uuid4().hex;now=utcnow()
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            existing=db.execute("SELECT * FROM df_partition_jobs WHERE project_id=? AND owner_id=? AND request_sha256=? AND status IN ('queued','running','succeeded') ORDER BY rowid DESC LIMIT 1",(pid,actor,digest)).fetchone()
            if existing:return self._public(dict(existing))
            if db.execute("SELECT COUNT(*) FROM df_partition_jobs WHERE project_id=? AND status IN ('queued','running')",(pid,)).fetchone()[0]>=20:raise FoundationError('Project partition queue is full (20 active jobs)')
            db.execute("INSERT INTO df_partition_jobs(job_id,project_id,owner_id,status,phase,request,request_sha256,created_at,updated_at) VALUES(?,?,?,'queued','queued',?,?,?,?)",(jid,pid,actor,raw,digest,now,now))
        return self.get(pid,jid)

    def cancel(self,pid,jid):
        actor=self._actor(pid)
        with self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT * FROM df_partition_jobs WHERE project_id=? AND job_id=? AND owner_id=?',(pid,jid,actor)).fetchone()
            if not row:raise KeyError('Partition job not found')
            if row['status']=='cancelled':return self._public(dict(row))
            if row['status']=='queued':
                db.execute("UPDATE df_partition_jobs SET status='cancelled',phase='cancelled',cancel_requested=1,updated_at=? WHERE job_id=?",(utcnow(),jid))
            elif row['status']=='running' and not row['commit_started']:
                db.execute('UPDATE df_partition_jobs SET cancel_requested=1,updated_at=? WHERE job_id=?',(utcnow(),jid))
            else:raise FoundationError('Only queued or running pre-publication jobs may be cancelled')
        return self.get(pid,jid)

    def retry(self,pid,jid):
        actor=self._actor(pid);self._row(pid,jid,actor)
        with self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT * FROM df_partition_jobs WHERE job_id=?',(jid,)).fetchone()
            if row['status'] not in ('failed','cancelled') or row['attempts']>=MAX_ATTEMPTS:raise FoundationError('Only failed or cancelled jobs below retry limit can be retried')
            if db.execute("SELECT 1 FROM df_partition_jobs WHERE project_id=? AND owner_id=? AND request_sha256=? AND status IN ('queued','running','succeeded')",(pid,actor,row['request_sha256'])).fetchone():raise FoundationError('Equivalent partition request already exists')
            if db.execute("SELECT COUNT(*) FROM df_partition_jobs WHERE project_id=? AND status IN ('queued','running')",(pid,)).fetchone()[0]>=20:raise FoundationError('Project partition queue is full')
            db.execute("UPDATE df_partition_jobs SET status='queued',phase='queued',done=0,total=0,cancel_requested=0,commit_started=0,error=NULL,updated_at=? WHERE job_id=?",(utcnow(),jid))
        return self.get(pid,jid)

    def _cleanup(self,row):
        for path in _root(self.service,row['project_id']).glob('.staging-'+row['job_id']+'-*'):
            if path.is_dir() and not path.is_symlink():shutil.rmtree(path)

    def _clear_checkpoint(self,row):
        path=checkpoint_root(self.service,row['project_id'],row['job_id'])
        if path.is_dir() and not path.is_symlink():shutil.rmtree(path)

    def _work_locked(self):
        # Inherited work_once holds a cross-process lock throughout this method.
        with self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute("SELECT * FROM df_partition_jobs WHERE status IN ('running','queued') ORDER BY CASE status WHEN 'running' THEN 0 ELSE 1 END,created_at,rowid LIMIT 1").fetchone()
            if not row:return False
            row=dict(row);jid=row['job_id']
            terminal='cancelled' if row['cancel_requested'] else 'failed' if row['attempts']>=MAX_ATTEMPTS else None
            if not terminal:
                # commit_started survives replay; phase still reports real work.
                db.execute("UPDATE df_partition_jobs SET status='running',phase='verifying',attempts=attempts+1,done=0,total=0,updated_at=? WHERE job_id=?",(utcnow(),jid))
        def progress(phase,done,total):
            with self.catalog._db() as db:
                db.execute('BEGIN IMMEDIATE')
                current=db.execute('SELECT commit_started,cancel_requested FROM df_partition_jobs WHERE job_id=?',(jid,)).fetchone()
                if current['cancel_requested']:raise Cancelled()
                db.execute('UPDATE df_partition_jobs SET phase=?,done=?,total=?,commit_started=?,updated_at=? WHERE job_id=?',(phase,done,total,int(bool(current['commit_started'] or phase=='publishing')),utcnow(),jid))
        try:
            self._cleanup(row)
            if terminal=='cancelled':raise Cancelled()
            if terminal=='failed':raise FoundationError('Interrupted attempt limit reached; check asset catalog before resubmitting')
            with self._owner(row['project_id'],row['owner_id']):
                self.catalog.writable(row['project_id'])
                result=create(self.service,row['project_id'],PartitionedViewInput.model_validate(self._document(row,'request')),progress=progress,job_id=jid)
            self._clear_checkpoint(row)
            receipt={k:result[k] for k in ('partitioned_view_id','manifest_sha256','rows','source_rows','excluded_source_rows','scope') if k in result}
            receipt['partition_count']=len(result['partitions'])
            with self.catalog._db() as db:
                db.execute("UPDATE df_partition_jobs SET status='succeeded',phase='complete',result=?,result_sha256=?,error=NULL,done=?,total=?,updated_at=? WHERE job_id=?",(json_text(receipt),content_sha(receipt),result.get('source_rows',result['rows']),result.get('source_rows',result['rows']),utcnow(),jid))
        except Cancelled:
            self._clear_checkpoint(row)
            with self.catalog._db() as db:
                db.execute("UPDATE df_partition_jobs SET status='cancelled',phase='cancelled',updated_at=? WHERE job_id=?",(utcnow(),jid))
        except Exception as exc:
            self._clear_checkpoint(row)
            LOG.exception('Partition job failed: %s',jid)
            error=str(exc)[:1200] if isinstance(exc,(FoundationError,SecurityError)) else 'Partition execution failed; inspect system logs'
            with self.catalog._db() as db:
                db.execute("UPDATE df_partition_jobs SET status='failed',phase='failed',error=?,updated_at=? WHERE job_id=?",(error,utcnow(),jid))
        return True
