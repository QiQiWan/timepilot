"""Signed remediation comparisons over completed full-scan preview jobs.
A passed recheck is evidence about the new data/plan, not proof that every old
record was repaired. The service never waives a blocking rule.
"""
from __future__ import annotations
import json
import csv
from collections import Counter
from pydantic import Field
from .contracts import Strict, FoundationError, content_sha
from .service import json_text, utcnow, hash_file
from .entity_mappings import actor


class QualityReviewInput(Strict):
    before_job_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    after_job_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    owner: str = Field(min_length=1,max_length=120)
    remediation_note: str = Field(min_length=4,max_length=800)
    confirm: bool = False


def initialize(service):
    with service.catalog._lock,service.catalog._db() as db:
        db.execute('''CREATE TABLE IF NOT EXISTS df_quality_reviews(
            project_id TEXT NOT NULL, review_id TEXT NOT NULL, reviewer_id TEXT NOT NULL,
            document TEXT NOT NULL, created_at TEXT NOT NULL,
            PRIMARY KEY(project_id,review_id))''')


def _preview(queue,pid,jid,reviewer):
    row=queue._row(pid,jid,reviewer)
    if row['kind']!='preview' or row['status']!='succeeded':
        raise FoundationError('Quality comparison needs completed preview jobs')
    result=queue._document(row,'result');plan=queue._document(row,'request')
    source=queue.service._source(pid,row['asset_id'],row['version_id'])
    if (result['source_asset_id']!=row['asset_id'] or result['source_version_id']!=row['version_id']
        or source['manifest']['data_sha256']!=result['source_sha256'] or hash_file(source['path'])!=result['source_sha256']
        or result['quality']['scope']!='all_rows' or result['quality']['checked_rows']!=source['manifest']['row_count']
        or plan['asset_id']!=row['asset_id'] or plan['version_id']!=row['version_id']):
        raise FoundationError('Preview source, full-scan scope or identity differs from signed record')
    return result,plan,row['result_sha256']


def _key_counts(service,pid,result,plan):
    # Compare exact original key tuples, including leading zeros. A changed
    # spelling/type normalization is conservatively treated as changed scope.
    keys=plan['contract']['keys']['primary_key']
    if not keys:return None
    mapped=[result['field_mapping'][key] for key in keys]
    src=service._source(pid,result['source_asset_id'],result['source_version_id'])
    counts=Counter();missing=0;scanned=0
    with src['path'].open(encoding='utf-8-sig',newline='') as f:
        reader=csv.DictReader(f)
        if reader.fieldnames!=src['columns']:raise FoundationError('Quality comparison source header changed')
        for scanned,row in enumerate(reader,1):
            if None in row or any(v is None for v in row.values()):raise FoundationError('Malformed quality comparison source row')
            key=tuple(row[n] for n in mapped)
            if any(not v.strip() for v in key):missing+=1;continue
            counts[key]+=1
    if scanned!=result['row_count'] or hash_file(src['path'])!=result['source_sha256']:
        raise FoundationError('Quality comparison source changed during identity scan')
    return counts,missing


def compare(service,pid,request):
    reviewer=actor(service,pid,write=True)
    if not request.confirm or not request.owner.strip() or len(request.remediation_note.strip())<4:
        raise FoundationError('Responsible owner, remediation note and explicit review are required')
    if request.before_job_id==request.after_job_id:raise FoundationError('Choose different before and after previews')
    from .standardization_jobs import StandardizationJobs
    queue=StandardizationJobs(service)
    a,ap,asha=_preview(queue,pid,request.before_job_id,reviewer)
    b,bp,bsha=_preview(queue,pid,request.after_job_id,reviewer)
    from .standardization import engine_signature
    from timepilot.enterprise_contract.adapter import standards_profile_sha256
    for k in ('contract_sha256','engine_sha256','standards_profile_sha256'):
        if a[k]!=b[k]:raise FoundationError('Comparison requires identical contract, engine and standards: '+k)
    if b['engine_sha256']!=engine_signature() or b['standards_profile_sha256']!=standards_profile_sha256():
        raise FoundationError('Quality comparisons require the current audited engine; rerun both previews')
    if a['status'] not in ('blocked','warning'):raise FoundationError('Before preview has no reported findings')
    if a['source_sha256']==b['source_sha256'] and all(ap.get(k)==bp.get(k) for k in ('column_map','source_units','source_tax_basis','entity_key_hint')):
        raise FoundationError('No data or transformation change between previews')
    amap={f['rule']:f for f in a['quality']['findings']};bmap={f['rule']:f for f in b['quality']['findings']}
    changes=[{'rule':k,'before_affected_rows':amap.get(k,{}).get('affected_rows',0),
              'after_affected_rows':bmap.get(k,{}).get('affected_rows',0),
              'severity':(bmap.get(k) or amap[k])['severity']}
             for k in sorted(amap.keys()|bmap.keys())]
    before_keys=_key_counts(service,pid,a,ap);after_keys=_key_counts(service,pid,b,bp)
    scope_changed=a['row_count']!=b['row_count']
    identity={'method':'not_available_no_primary_key','verified_unique_nonempty_keys':False}
    if before_keys is not None and after_keys is not None:
        ak,am=before_keys;bk,bm=after_keys
        removed=len(ak.keys()-bk.keys());added=len(bk.keys()-ak.keys())
        changed_multiplicity=sum(ak[k]!=bk[k] for k in ak.keys()&bk.keys())
        verified=not (am or bm or any(v>1 for v in ak.values()) or any(v>1 for v in bk.values()))
        identity={'method':'exact_original_primary_key_tuples','verified_unique_nonempty_keys':verified,
                  'before_distinct_keys':len(ak),'after_distinct_keys':len(bk),
                  'before_missing_key_rows':am,'after_missing_key_rows':bm,
                  'removed_keys':removed,'added_keys':added,'changed_key_multiplicity':changed_multiplicity}
        scope_changed=scope_changed or bool(removed or added or changed_multiplicity or am!=bm)
    status='findings_remaining'
    if b['status']=='passed':
        status='recheck_passed_scope_changed' if scope_changed else ('recheck_passed' if identity['verified_unique_nonempty_keys'] else 'recheck_passed_scope_unverified')
    doc={'schema_version':'tp-quality-review-1.0','project_id':pid,'reviewed_by':reviewer,
         'owner':request.owner,'remediation_note':request.remediation_note,'contract_sha256':a['contract_sha256'],
         'before_job_id':request.before_job_id,'after_job_id':request.after_job_id,
         'before_result_sha256':asha,'after_result_sha256':bsha,
         'before':{k:a[k] for k in ('source_asset_id','source_version_id','source_sha256','row_count','status')},
         'after':{k:b[k] for k in ('source_asset_id','source_version_id','source_sha256','row_count','status')},
         'rule_comparison':changes,'scope_changed':scope_changed,'identity_comparison':identity,
         'status':status,
         'original_record_repair_verified':False,'publication_authorized':False}
    rid=content_sha(doc)
    with service.catalog._lock,service.catalog._db() as db:
        db.execute('INSERT OR IGNORE INTO df_quality_reviews VALUES(?,?,?,?,?)',(pid,rid,reviewer,json_text(doc),utcnow()))
    return get(service,pid,rid)


def get(service,pid,rid):
    reviewer=actor(service,pid)
    with service.catalog._db() as db:
        row=db.execute('SELECT document,created_at FROM df_quality_reviews WHERE project_id=? AND review_id=? AND reviewer_id=?',(pid,rid,reviewer)).fetchone()
    if row is None:raise KeyError('Quality remediation review not found')
    doc=json.loads(row['document'])
    if content_sha(doc)!=rid or doc['project_id']!=pid:raise FoundationError('Quality review signature mismatch')
    return {**doc,'review_id':rid,'created_at':row['created_at']}


def list_reviews(service,pid):
    reviewer=actor(service,pid)
    with service.catalog._db() as db:
        rows=db.execute('SELECT review_id FROM df_quality_reviews WHERE project_id=? AND reviewer_id=? ORDER BY created_at DESC LIMIT 100',(pid,reviewer)).fetchall()
    return {'items':[get(service,pid,r['review_id']) for r in rows]}
