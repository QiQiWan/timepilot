"""Durable standardization queue, shared by embedded and external publication workers.

Single-host only: a process-safe lock spans claim, execution and terminal commit.
A dead process releases the lock; an interrupted running job is replayed from the
signed request, never from a partially written CSV. Existing publication receipt
provides the idempotent commit identity. No user session token is persisted.
"""
from __future__ import annotations

import json
import logging
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from pydantic import Field
from .contracts import FoundationError, Strict, content_sha
from .service import json_text, utcnow
from . import standardization as engine
from timepilot.enterprise_contract.adapter import standards_profile_sha256
from .standardization import StandardizationPlan, StandardizationPublish, preview, publish
from timepilot.project_migrations import catalog_startup_lock
from timepilot.enterprise_security import CURRENT_PRINCIPAL, Principal, SecurityError

LOG = logging.getLogger(__name__)
MAX_ATTEMPTS = 3


class ConfirmPreview(Strict):
    preview_job_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    confirm: bool = False
    accept_warnings: bool = False


class StandardizationJobs:
    def __init__(self, service):
        self.service = service
        self.catalog = service.catalog
        self.lock = Path(service.root) / 'standardization-worker.lock'
        with self.catalog._lock, self.catalog._db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS df_standardization_jobs(
              job_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, owner_id TEXT NOT NULL,
              kind TEXT NOT NULL, status TEXT NOT NULL, phase TEXT NOT NULL,
              asset_id TEXT NOT NULL, version_id TEXT NOT NULL, request TEXT NOT NULL,
              request_sha256 TEXT NOT NULL, result TEXT, result_sha256 TEXT, error TEXT,
              attempts INTEGER NOT NULL DEFAULT 0, checked_rows INTEGER NOT NULL DEFAULT 0,
              total_rows INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)''')
            db.execute('''CREATE INDEX IF NOT EXISTS idx_standard_jobs ON df_standardization_jobs
                (project_id,asset_id,version_id,created_at)''')

    def _actor(self, pid, *, write=True):
        (self.catalog.writable if write else self.catalog.get)(pid)
        security = getattr(self.catalog, 'security', None)
        if security is None:
            return 'local'
        principal = CURRENT_PRINCIPAL.get()
        if principal is None:
            raise SecurityError('Login required for standardization job')
        security.allowed_project(principal, pid, required='editor' if write else 'viewer')
        return principal.user_id

    @contextmanager
    def _owner(self, pid, owner):
        security = getattr(self.catalog, 'security', None)
        if security is None:
            if owner != 'local':
                raise SecurityError('Enterprise task cannot run in local mode')
            yield
            return
        with security._db() as db:
            user = db.execute('SELECT user_id,tenant_id,username,tenant_role,active FROM users WHERE user_id=?', (owner,)).fetchone()
        if user is None or not user['active']:
            raise SecurityError('Standardization owner is no longer active')
        actor = Principal(user['user_id'], user['tenant_id'], user['username'], user['tenant_role'], 'internal-standardization-worker', '')
        security.allowed_project(actor, pid, required='editor')
        token = CURRENT_PRINCIPAL.set(actor)
        try:
            yield
        finally:
            CURRENT_PRINCIPAL.reset(token)

    @staticmethod
    def _document(row, key):
        doc = json.loads(row[key])
        if content_sha(doc) != row[key+'_sha256']:
            raise FoundationError('Standardization job '+key+' signature mismatch')
        return doc

    def _public(self, row):
        public = {k: row[k] for k in ('job_id','project_id','kind','status','phase','asset_id','version_id','error','attempts','checked_rows','total_rows','created_at','updated_at')}
        if row['result'] is not None:
            public['result'] = self._document(row, 'result')
        return public

    def _row(self, pid, jid, actor):
        with self.catalog._db() as db:
            row = db.execute('SELECT * FROM df_standardization_jobs WHERE project_id=? AND job_id=? AND owner_id=?',(pid,jid,actor)).fetchone()
        if not row:
            raise KeyError('Standardization job not found')
        return dict(row)

    def get(self, pid, jid):
        return self._public(self._row(pid,jid,self._actor(pid,write=False)))

    def list(self, pid, aid, vid):
        actor = self._actor(pid,write=False)
        self.service._source(pid,aid,vid)
        with self.catalog._db() as db:
            rows = db.execute('''SELECT * FROM df_standardization_jobs WHERE project_id=? AND owner_id=?
                AND asset_id=? AND version_id=? ORDER BY created_at DESC,rowid DESC LIMIT 30''',(pid,actor,aid,vid)).fetchall()
        return {'items':[self._public(dict(row)) for row in rows]}

    def _submit(self, pid, actor, kind, plan, request):
        source = self.service._source(pid,plan.asset_id,plan.version_id)
        doc = request.model_dump(mode='json')
        digest = content_sha(doc)
        if len(json_text(doc)) > 350_000:
            raise FoundationError('Standardization job request too large')
        jid = uuid4().hex
        now = utcnow()
        with self.catalog._lock, self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('''SELECT * FROM df_standardization_jobs WHERE project_id=? AND owner_id=? AND kind=?
                AND request_sha256=? AND status IN ('queued','running','succeeded') ORDER BY rowid DESC LIMIT 1''',(pid,actor,kind,digest)).fetchone()
            if existing:
                existing=dict(existing)
                # Old successful previews cannot prevent re-preview after a
                # standards/engine upgrade. Publication always recomputes.
                if kind!='preview' or existing['status']!='succeeded':
                    return self._public(existing)
                result=self._document(existing,'result')
                if (result.get('engine_sha256')==engine.engine_signature()
                        and result.get('standards_profile_sha256')==standards_profile_sha256()
                        and result.get('source_sha256')==source['manifest']['data_sha256']):
                    return self._public(existing)
            count = db.execute("SELECT COUNT(*) FROM df_standardization_jobs WHERE project_id=? AND status IN ('queued','running')",(pid,)).fetchone()[0]
            if count >= 20:
                raise FoundationError('Project standardization queue is full (20 active jobs)')
            db.execute('''INSERT INTO df_standardization_jobs(job_id,project_id,owner_id,kind,status,phase,asset_id,version_id,
                request,request_sha256,total_rows,created_at,updated_at) VALUES(?,?,?,?,'queued','queued',?,?,?,?,?,?,?)''',
                (jid,pid,actor,kind,plan.asset_id,plan.version_id,json_text(doc),digest,source['manifest']['row_count'],now,now))
        return self.get(pid,jid)

    def submit_preview(self, pid, plan):
        return self._submit(pid,self._actor(pid),'preview',plan,plan)

    def submit_publish(self, pid, confirmation):
        actor = self._actor(pid)
        row = self._row(pid,confirmation.preview_job_id,actor)
        if row['kind']!='preview' or row['status']!='succeeded' or not confirmation.confirm:
            raise FoundationError('Completed preview and explicit human confirmation required')
        result = self._document(row,'result')
        if (result.get('engine_sha256')!=engine.engine_signature() or result.get('standards_profile_sha256')!=standards_profile_sha256()):
            raise FoundationError('Preview engine or standards changed; submit a new preview')
        if result['status']=='blocked' or (result['status']=='warning' and not confirmation.accept_warnings):
            raise FoundationError('Quality gate blocked or warning not accepted')
        plan = StandardizationPlan.model_validate(self._document(row,'request'))
        request = StandardizationPublish(plan=plan,preview_sha256=result['preview_sha256'],confirm=True,accept_warnings=confirmation.accept_warnings)
        return self._submit(pid,actor,'publish',plan,request)

    def cancel(self,pid,jid):
        actor=self._actor(pid)
        self._row(pid,jid,actor)
        with self.catalog._db() as db:
            updated=db.execute("UPDATE df_standardization_jobs SET status='cancelled',phase='cancelled',updated_at=? WHERE project_id=? AND job_id=? AND owner_id=? AND status='queued'",(utcnow(),pid,jid,actor))
            if updated.rowcount!=1:
                raise FoundationError('Only queued jobs can be cancelled; a running publication must finish safely')
        return self.get(pid,jid)

    def retry(self,pid,jid):
        actor=self._actor(pid)
        self._row(pid,jid,actor)
        with self.catalog._db() as db:
            updated=db.execute("UPDATE df_standardization_jobs SET status='queued',phase='queued',error=NULL,checked_rows=0,updated_at=? WHERE project_id=? AND job_id=? AND owner_id=? AND status='failed' AND attempts<?",(utcnow(),pid,jid,actor,MAX_ATTEMPTS))
            if updated.rowcount!=1:
                raise FoundationError('Only failed jobs below the retry limit can be retried')
        return self.get(pid,jid)

    def work_once(self):
        try:
            with catalog_startup_lock(self.lock,timeout_seconds=0):
                return self._work_locked()
        except TimeoutError:
            return False

    def _work_locked(self):
        # No other worker can hold this lock: any running row is a crashed
        # attempt, not a live task. Claim and terminal updates are durable.
        with self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE df_standardization_jobs SET status='failed',phase='failed',error='Interrupted attempt limit reached',updated_at=? WHERE status='running' AND attempts>=?",(utcnow(),MAX_ATTEMPTS))
            row=db.execute("SELECT * FROM df_standardization_jobs WHERE status IN ('running','queued') AND attempts<? ORDER BY CASE status WHEN 'running' THEN 0 ELSE 1 END,created_at LIMIT 1",(MAX_ATTEMPTS,)).fetchone()
            if row is None:
                return False
            row=dict(row);jid=row['job_id']
            db.execute("UPDATE df_standardization_jobs SET status='running',phase='verifying',attempts=attempts+1,checked_rows=0,updated_at=? WHERE job_id=?",(utcnow(),jid))
        def progress(phase, checked=0):
            with self.catalog._db() as db:
                db.execute('UPDATE df_standardization_jobs SET phase=?,checked_rows=?,updated_at=? WHERE job_id=? AND status=\'running\'',(phase,checked,utcnow(),jid))
        try:
            with self._owner(row['project_id'],row['owner_id']):
                self.catalog.writable(row['project_id'])
                doc=self._document(row,'request')
                if row['kind']=='preview':
                    result=preview(self.service,row['project_id'],StandardizationPlan.model_validate(doc),progress=progress)
                elif row['kind']=='publish':
                    result=publish(self.service,row['project_id'],StandardizationPublish.model_validate(doc),progress=progress)
                else:
                    raise FoundationError('Unknown standardization job kind')
            with self.catalog._db() as db:
                db.execute("UPDATE df_standardization_jobs SET status='succeeded',phase='complete',checked_rows=?,result=?,result_sha256=?,error=NULL,updated_at=? WHERE job_id=?",(result['row_count'],json_text(result),content_sha(result),utcnow(),jid))
        except Exception as exc:
            LOG.exception('Standardization job failed: %s',jid)
            # Avoid exposing arbitrary filesystem paths or source cell values.
            error=str(exc)[:1200] if isinstance(exc,(FoundationError,SecurityError)) else 'Standardization execution failed; inspect system logs'
            with self.catalog._db() as db:
                db.execute("UPDATE df_standardization_jobs SET status='failed',phase='failed',error=?,updated_at=? WHERE job_id=?",(error,utcnow(),jid))
        return True
