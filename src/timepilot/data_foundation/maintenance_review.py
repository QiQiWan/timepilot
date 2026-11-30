"""Human review of exact paired evidence; never deploys or changes a running cycle."""
from __future__ import annotations
from typing import Literal
import json
from pydantic import Field
from .contracts import Strict, FoundationError, content_sha
from .forecast_workbench import ModelUse, _contract
from .forecast_comparison import ForecastComparisonRequest, compare_forecasts
from .service import json_text, utcnow
from .temporal import parse_time


class MaintenanceReview(Strict):
    name: str = Field(min_length=1, max_length=80, pattern=r'^[A-Za-z0-9_-]+$')
    expected_revision: int = Field(ge=1)
    comparison: ForecastComparisonRequest
    comparison_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    decision: Literal['retain','switch']
    note: str = Field(min_length=12, max_length=800)
    confirm: bool = False


class MaintenanceReviews:
    def __init__(self, service):
        self.service=service
        self.use=ModelUse(service)
        self.queue=self.use.queue
        self.catalog=self.use.catalog
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS df_forecast_maintenance_reviews(
                project_id TEXT NOT NULL, owner_id TEXT NOT NULL, name TEXT NOT NULL,
                review_id TEXT NOT NULL, document TEXT NOT NULL, digest TEXT NOT NULL,
                PRIMARY KEY(project_id,owner_id,review_id))''')

    @staticmethod
    def _decode(row):
        doc=json.loads(row['document'])
        if (content_sha(doc)!=row['digest'] or any(doc[k]!=row[k] for k in ('project_id','owner_id','name','review_id'))
                or content_sha(doc['request'])!=doc['review_id']):
            raise FoundationError('Maintenance review checksum mismatch')
        return doc

    def list(self,pid,name,offset=0,limit=50):
        actor=self.queue._actor(pid,write=False)
        if not 0<=offset<=10000 or not 1<=limit<=100:
            raise FoundationError('Invalid maintenance history pagination')
        with self.catalog._db() as db:
            rows=db.execute('SELECT * FROM df_forecast_maintenance_reviews WHERE project_id=? AND owner_id=? AND name=? ORDER BY rowid DESC LIMIT ? OFFSET ?', (pid,actor,name,limit,offset)).fetchall()
            total=db.execute('SELECT count(*) FROM df_forecast_maintenance_reviews WHERE project_id=? AND owner_id=? AND name=?',(pid,actor,name)).fetchone()[0]
        return {'items':[self._decode(r) for r in rows],'total':total,'offset':offset,'limit':limit}

    def submit(self,pid,q):
        actor=self.queue._actor(pid)
        if not q.confirm or len(q.note.strip())<12:
            raise FoundationError('Explicit maintenance review confirmation and reason required')
        request=q.model_dump(mode='json');rid=content_sha(request)
        # Replay a committed identical request, even after a later revision.
        with self.catalog._db() as db:
            r=db.execute('SELECT * FROM df_forecast_maintenance_reviews WHERE project_id=? AND owner_id=? AND review_id=?',(pid,actor,rid)).fetchone()
        if r:return self._decode(r)
        # Recompute server-side; never accept a client-provided metric or recommendation.
        rep=compare_forecasts(self.service,pid,q.comparison)
        if rep['comparison_sha256']!=q.comparison_sha256:
            raise FoundationError('Comparison evidence changed; recompute before review')
        _,ref=self.queue._asset(pid,q.comparison.reference_job_id)
        _,cand=self.queue._asset(pid,q.comparison.candidate_job_id)
        rjob=ref['identity']['request']['model_job_id'];cjob=cand['identity']['request']['model_job_id']
        rsha=rep['reference_model_sha256'];csha=rep['candidate_model_sha256']
        contract=_contract(self.service,pid,cjob,csha)
        # Prospective here means recorded outcome availability postdates both forecast publications.
        # It does not establish independent ground truth or production eligibility.
        if q.decision=='switch' and (rep['recommendation']!='review_candidate' or rep['matched']<30 or rep['coverage']<.8 or not rep['candidate_minus_reference_mae']<0):
            raise FoundationError('Evidence-bound switch requires prospective improvement, >=30 paired actuals and >=80% coverage; retain or collect evidence')
        self.queue._actor(pid)
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            r=db.execute('SELECT * FROM df_forecast_maintenance_reviews WHERE project_id=? AND owner_id=? AND review_id=?',(pid,actor,rid)).fetchone()
            if r:return self._decode(r)
            row=db.execute('SELECT * FROM df_forecast_model_use WHERE project_id=? AND owner_id=? AND name=? ORDER BY revision DESC LIMIT 1',(pid,actor,q.name)).fetchone()
            old=self.use._decode(row) if row else None
            if not old or old['revision']!=q.expected_revision:
                raise TimeoutError('Model-use revision changed; refresh before reviewing')
            if (old['model_job_id'],old['model_sha256'])!=(rjob,rsha) or old['contract_sha256']!=contract:
                raise FoundationError('Comparison reference must be the current compatible named model')
            if db.execute('SELECT count(*) FROM df_forecast_maintenance_reviews WHERE project_id=? AND owner_id=? AND name=?',(pid,actor,q.name)).fetchone()[0]>=1000:
                raise FoundationError('Maintenance review history budget exceeded')
            new=old
            if q.decision=='switch':
                cutoff=parse_time(q.comparison.evaluation_as_of,None,name='comparison cutoff').isoformat()
                if db.execute('SELECT 1 FROM df_forecast_actuals WHERE job_id IN (?,?) AND created_at>? LIMIT 1',(q.comparison.reference_job_id,q.comparison.candidate_job_id,cutoff)).fetchone():
                    raise TimeoutError('Actual evidence registered or revised after comparison cutoff; recompute before switching')
                if old['revision']>=10000:raise FoundationError('Model-use history budget exceeded')
                new={**old,'revision':old['revision']+1,'model_job_id':cjob,'model_sha256':csha,
                     'previous_model_job_id':rjob,'previous_model_sha256':rsha,'note':q.note.strip(),'updated_at':utcnow(),
                     'maintenance_review_id':rid,'comparison_sha256':rep['comparison_sha256'],'production_eligible':False}
                db.execute('INSERT INTO df_forecast_model_use VALUES(?,?,?,?,?,?)',(pid,actor,q.name,new['revision'],json_text(new),content_sha(new)))
            doc={'format':'forecast-maintenance-review-v1','project_id':pid,'owner_id':actor,'name':q.name,'review_id':rid,
                 'request':request,'comparison':rep,'previous_revision':old['revision'],'resulting_revision':new['revision'],
                 'model_job_id':new['model_job_id'],'model_sha256':new['model_sha256'],'created_at':utcnow(),
                 'scope':'human_review_named_model_selection_only; existing cycles and jobs remain pinned','production_eligible':False}
            db.execute('INSERT INTO df_forecast_maintenance_reviews VALUES(?,?,?,?,?,?)',(pid,actor,q.name,rid,json_text(doc),content_sha(doc)))
        return doc
