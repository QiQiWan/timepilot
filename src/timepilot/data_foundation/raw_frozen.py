"""No-label prediction from compatible reviewed source versions or replacements.

Internal compiler mode never creates a training TaskView. Frozen study owner
selects exact source rows; original and new bundles are verified on each read.
"""
from __future__ import annotations
import json
import math
from pydantic import Field, model_validator
from .contracts import Strict, FoundationError, TaskViewInput, DatasetBundleInput, content_sha
from .service import json_text, utcnow, hash_file
from .task_views import compile_task_view, read_verified_csv, COMPILER_VERSION
from .temporal import parse_time
from .standardization_jobs import StandardizationJobs
from .feature_studies import _source
from .frozen_study import _read, policy_for
from .classification_operating_point import inference_outputs
from .model_assets import _semantic_identity, _prediction_row, _verified
from timepilot.model_adapters.frozen_tabular import predict

MAX_ROWS=5000
MAX_BYTES=32*1024*1024

class RawSourceReview(Strict):
    asset_id: str=Field(min_length=1,max_length=150)
    version_id: str=Field(min_length=1,max_length=150)
    review_note: str=Field(min_length=12,max_length=800)
    confirm: bool=False


class RawFrozenInput(Strict):
    bundle_id: str=Field(pattern=r'^[a-f0-9]{24}$')
    expected_state_sha256: str=Field(pattern=r'^[a-f0-9]{64}$')
    source_rows: list[int]=Field(min_length=1,max_length=MAX_ROWS)
    as_of: str|None=Field(default=None,max_length=80)
    replacement_reviews: dict[str,str]=Field(default_factory=dict,max_length=12)
    confirm: bool=False
    expected_policy_sha256: str|None=Field(default=None,pattern=r'^[a-f0-9]{64}$')

    @model_validator(mode='after')
    def positions(self):
        if len(set(self.source_rows))!=len(self.source_rows) or min(self.source_rows)<1 or max(self.source_rows)>20000:
            raise ValueError('Choose distinct 1-based source rows within 20000')
        if any(not isinstance(n,str) or len(n.strip())<12 or len(n)>800 for n in self.replacement_reviews.values()):raise ValueError('Replacement source review notes must be 12–800 characters')
        return self


def _contract_identity(sem):
    return content_sha(sem.model_dump(mode='json',exclude={'asset_id','version_id','review_note'}))


def _load(service,pid,bundle):
    assets={};rows={};refs={}
    total=0
    for b in bundle['assets']:
        sem,src,review=service.semantic(pid,b['asset_id'],b['version_id'],b['semantic_sha256'])
        digest=src['version']['data_sha256'];path=src['path']
        total+=path.stat().st_size
        if total>64*1024*1024:raise FoundationError('Inference source budget exceeds 64 MiB')
        if hash_file(path)!=digest:raise FoundationError('Inference source checksum mismatch')
        rows[b['alias']]=read_verified_csv(path,expected_columns=src['columns'],max_rows=20000)
        if hash_file(path)!=digest:raise FoundationError('Inference source changed during read')
        assets[b['alias']]={'semantic':sem,'data_sha256':digest}
        refs[b['alias']]={**b,'source_sha256':digest,'semantic_identity':_semantic_identity(sem),'contract_identity':_contract_identity(sem),'inference_target':review.get('audit',{}).get('inference_target')}
    return assets,rows,refs


def _compatible(old,new,oldrefs,newrefs,anchor,reviews):
    if old['relations']!=new['relations'] or set(oldrefs)!=set(newrefs):raise FoundationError('Frozen relation/alias contract changed')
    replacements={alias for alias in oldrefs if oldrefs[alias]['asset_id']!=newrefs[alias]['asset_id']}
    if replacements!=set(reviews):raise FoundationError('Explicit review required for exactly the replaced source aliases')
    for alias in oldrefs:
        a,b=oldrefs[alias],newrefs[alias]
        if a['contract_identity']!=b['contract_identity']:
            raise FoundationError('Frozen asset, semantic or unit contract changed')
    if (oldrefs[anchor]['asset_id']==newrefs[anchor]['asset_id'] and oldrefs[anchor]['version_id']==newrefs[anchor]['version_id']) or oldrefs[anchor]['source_sha256']==newrefs[anchor]['source_sha256']:
        raise FoundationError('Inference requires a distinct compatible anchor data version')


def _matrix(rows,features):
    import numpy as np
    a=[]
    for row in rows:
        vals=[]
        for name in features:
            v=row[name]
            if v in (None,''):vals.append(float('nan'));continue
            try:v=float(v)
            except (ValueError,TypeError):raise FoundationError('Compiled X is not numeric') from None
            if not math.isfinite(v) or abs(v)>1e100:raise FoundationError('Compiled X outside finite numeric bounds')
            vals.append(v)
        a.append(vals)
    return np.asarray(a,dtype=float)


class RawPredictions:
    def __init__(self,service):
        self.service=service;self.catalog=service.catalog;self.auth=StandardizationJobs(service)
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS df_raw_frozen_results(
                project_id TEXT NOT NULL,result_id TEXT NOT NULL,owner_id TEXT NOT NULL,
                document TEXT NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(project_id,result_id))''')

    def _spec(self,pid,view_id):
        # Called only after the verified frozen-study owner check.
        with self.catalog._db() as db:
            raw=db.execute('SELECT document FROM df_task_views WHERE project_id=? AND view_id=?',(pid,view_id)).fetchone()
        return TaskViewInput.model_validate(json.loads(raw['document'])['identity']['spec'])

    def review_source(self,pid,view_id,q):
        self.auth._actor(pid)
        if not q.confirm or len(q.review_note.strip())<12:raise FoundationError('Confirm new anchor source and its compatible pre-outcome fields')
        _read(self.service,pid,view_id);spec=self._spec(pid,view_id)
        bundle=self.service.bundle(pid,spec.bundle_id);binding=next(x for x in bundle['assets'] if x['alias']==spec.anchor_alias)
        sem,_,_=self.service.semantic(pid,binding['asset_id'],binding['version_id'],binding['semantic_sha256'])
        if q.asset_id==binding['asset_id'] and q.version_id==binding['version_id']:raise FoundationError('Review a new source version')
        # Keep all original field names, order, units and time roles. Only
        # the identity/review note differs; the special audit is separate.
        incoming=sem.model_copy(update={'asset_id':q.asset_id,'version_id':q.version_id,'review_note':q.review_note})
        from .standardization import output_run, get_run
        standardized=output_run(self.service,pid,q.asset_id,q.version_id)
        if standardized:
            receipt=get_run(self.service,pid,standardized)
            if receipt['status']!='published' or receipt.get('inference_target')!=spec.target_column or not receipt.get('semantic_sha256'):
                raise FoundationError('Select a published inference-only standardization for the frozen target')
            reviewed,_,audit=self.service.semantic(pid,q.asset_id,q.version_id,receipt['semantic_sha256'])
            if _contract_identity(reviewed)!=_contract_identity(sem) or audit.get('audit',{}).get('inference_target')!=spec.target_column:
                raise FoundationError('Frozen standardization contract or inference target changed')
            result={'asset_id':q.asset_id,'version_id':q.version_id,'semantic_sha256':receipt['semantic_sha256'],
                    'source_sha256':audit['source_sha256'],'checked_rows':audit['row_count'],'status':'confirmed','standardization_run_id':standardized}
        else:
            result=self.service.register_semantic(pid,incoming,inference_target=spec.target_column)
        bindings=[{**b,'asset_id':q.asset_id,'version_id':q.version_id,'semantic_sha256':result['semantic_sha256']} if b['alias']==spec.anchor_alias else b for b in bundle['assets']]
        candidate=self.service.create_bundle(pid,DatasetBundleInput.model_validate({'name':'Frozen inference source '+q.version_id[:60],'assets':bindings,'relations':bundle['relations'],'confirm':True}))
        replacements={spec.anchor_alias:q.review_note} if q.asset_id!=binding['asset_id'] else {}
        return {**result,'bundle_id':candidate['bundle_id'],'replacement_reviews':replacements,'scope':'inference_only','anchor_alias':spec.anchor_alias,'target_column':spec.target_column,'notice':'Target values may be absent. Only exclusive outcome clocks may be absent on those rows. Not a training semantic review.'}

    def create(self,pid,view_id,q):
        actor=self.auth._actor(pid)
        if not q.confirm:raise FoundationError('Confirm exact no-label inference members')
        state,final,study,req=_read(self.service,pid,view_id)
        if final['model_state_sha256']!=q.expected_state_sha256:raise FoundationError('Frozen state identity changed')
        view,training,ids=_source(self.service,pid,view_id)
        spec=self._spec(pid,view_id)
        if view['compiler_version']!=COMPILER_VERSION or spec.compile_backend!='python':raise FoundationError('Current Python TaskView compiler required for raw prediction')
        if not spec.anchor_id:raise FoundationError('Raw inference requires an explicit stable business sample key')
        old=self.service.bundle(pid,spec.bundle_id);new=self.service.bundle(pid,q.bundle_id)
        _,oldrows,oldrefs=_load(self.service,pid,old);assets,rows,refs=_load(self.service,pid,new)
        anchor=spec.anchor_alias;_compatible(old,new,oldrefs,refs,anchor,q.replacement_reviews)
        if any(r['inference_target'] is not None and (a!=anchor or r['inference_target']!=spec.target_column) for a,r in refs.items()):raise FoundationError('Inference-only semantic audit belongs to a different target or alias')
        sem=assets[anchor]['semantic']
        def key_of(r):
            key=r[spec.anchor_id]
            if not key.strip():raise FoundationError('Blank business anchor key')
            return (key,parse_time(r[spec.decision_at],sem.time_zone,name='anchor decision')) if spec.anchor_kind=='temporal' else key
        oldkeys={key_of(r) for _,r in oldrows[anchor]}
        allkeys=[key_of(r) for _,r in rows[anchor]]
        if len(allkeys)!=len(set(allkeys)):raise FoundationError('Repeated business anchor identity in new source')
        positions=frozenset(q.source_rows);selected={i:r for i,r in rows[anchor] if i in positions}
        if set(selected)!=positions:raise FoundationError('Inference member does not exist in reviewed source')
        # A new version/row number cannot make an old sample new.
        if any(key_of(r) in oldkeys for r in selected.values()):raise FoundationError('Inference anchor overlaps original source business key')
        if spec.anchor_kind=='temporal':
            if not q.as_of:raise FoundationError('Temporal inference requires a declared decision cutoff')
            cutoff=parse_time(q.as_of,None,name='inference as_of')
            # Exclude the entire original supervised cohort, including its
            # development holdout. All selected decisions must follow it.
            boundary=max(parse_time(r['label_mature_at'],'UTC',name='original maturity') for r in training)
            last_decision=max(parse_time(r['decision_at'],'UTC',name='original decision') for r in training)
            for r in selected.values():
                t=parse_time(r[spec.decision_at],sem.time_zone,name='inference decision')
                if t<=max(boundary,last_decision) or t>cutoff:raise FoundationError('Inference decision overlaps original cohort or exceeds as_of')
        elif q.as_of is not None:raise FoundationError('Independent samples cannot invent a decision clock')
        else:
            # A group that was seen during development is permissible for
            # prediction, but is not a held-out entity claim.
            cutoff=None
        from .entity_mappings import get as get_mapping
        new['mapping_sets']={r['name']:get_mapping(self.service,pid,r['crosswalk_id']) for r in new['relations'] if r.get('crosswalk_id')}
        compiled=compile_task_view(specification=spec.model_copy(update={'bundle_id':q.bundle_id}),bundle=new,assets=assets,rows=rows,inference_rows=positions)
        if compiled['row_count']!=len(positions) or {r['source_row'] for r in compiled['rows']}!=positions or {'target','label_mature_at'}&set(compiled['columns']):
            raise FoundationError('No-label compiler returned different members or a target column')
        names=state['features'];x=_matrix(compiled['rows'],names)
        predictions=predict(state,x,names)
        field=next(f for f in sem.fields if f.source_column==spec.target_column)
        items=[];members=set()
        for row,links,z in zip(compiled['rows'],compiled['lineage'],predictions):
            if links['sample_id']!=row['sample_id'] or not math.isfinite(float(z)):raise FoundationError('Inference lineage/output mismatch')
            key=selected[row['source_row']][spec.anchor_id]
            # Stable across compatible versions and different model/feature orders.
            position=content_sha({'reviewed_domain':oldrefs[anchor]['contract_identity'],'target':spec.target_column,'entity':row['entity_id'] if spec.anchor_kind=='temporal' else None,'position':(row.get('target_at') or row['decision_at']) if spec.anchor_kind=='temporal' else key})
            if position in members:raise FoundationError('Duplicate business prediction target')
            members.add(position)
            items.append(dict(sample_id=row['sample_id'],position_sha256=position,business_key=key,entity=row['entity_id'],decision_at=row['decision_at'] or None,target_at=row.get('target_at') or None,source_row=row['source_row'],feature_available_at=row['feature_available_at'] or None,prediction=float(z),features={n:row[n] for n in names},lineage=links))
        doc=dict(format='raw-frozen-prediction-v1',project_id=pid,owner_id=actor,view_id=view_id,final_sha256=study['final_sha256'],state_sha256=q.expected_state_sha256,bundle_id=q.bundle_id,source_refs=refs,original_refs=oldrefs,request=q.model_dump(mode='json'),compiler_version=COMPILER_VERSION,features=names,task_kind=req.task_kind,model=state['family'],positive_label=req.positive_label,negative_label=req.negative_label,unit=field.unit,anchor_kind=spec.anchor_kind,target_column=spec.target_column,scope='reviewed_static_frozen_inference' if spec.anchor_kind=='row_independent' else 'pit_frozen_inference',items=items,issues=compiled['issues'])
        adjusted=inference_outputs(predictions,policy_for(study,final,state) if q.expected_policy_sha256 else None,q.expected_policy_sha256,req.positive_label,req.negative_label)
        if adjusted:
            doc['classification_policy']=adjusted['classification_policy']
            for item,score,label in zip(items,adjusted['adjusted_scores'],adjusted['predicted_labels']):
                item.update(adjusted_score=score,predicted_label=label)
        else:
            doc['request'].pop('expected_policy_sha256',None)  # preserve historical receipt identity
        doc['result_sha256']=content_sha(doc);payload=json_text(doc)
        if len(payload.encode('utf-8'))>MAX_BYTES:raise FoundationError('Inference receipt exceeds storage budget')
        self.auth._actor(pid)
        self.service.bundle(pid,q.bundle_id);self.service.bundle(pid,spec.bundle_id)
        with self.catalog._lock,self.catalog._db() as db:
            db.execute('BEGIN IMMEDIATE')
            oldrow=db.execute('SELECT document FROM df_raw_frozen_results WHERE project_id=? AND result_id=?',(pid,doc['result_sha256'])).fetchone()
            if oldrow:
                if oldrow['document']!=payload:raise FoundationError('Immutable result conflict')
            else:
                count,size=db.execute('SELECT count(*),coalesce(sum(length(cast(document as blob))),0) FROM df_raw_frozen_results WHERE project_id=?',(pid,)).fetchone()
                if count>=500 or size+len(payload.encode('utf-8'))>256*1024*1024:raise FoundationError('Raw inference result storage budget exhausted')
                db.execute('INSERT INTO df_raw_frozen_results VALUES(?,?,?,?,?)',(pid,doc['result_sha256'],actor,payload,utcnow()))
        return self.get(pid,doc['result_sha256'])

    def get(self,pid,rid):
        actor=self.auth._actor(pid,write=False)
        with self.catalog._db() as db:
            r=db.execute('SELECT * FROM df_raw_frozen_results WHERE project_id=? AND result_id=? AND owner_id=?',(pid,rid,actor)).fetchone()
        if r is None:raise KeyError('Frozen inference result not found')
        d=json.loads(r['document']);_verified(d,'result_sha256')
        if d['project_id']!=pid or d['owner_id']!=actor or d['result_sha256']!=rid:raise FoundationError('Frozen inference identity mismatch')
        state,final,study,req=_read(self.service,pid,d['view_id'])
        if d['final_sha256']!=study['final_sha256'] or d['state_sha256']!=final['model_state_sha256'] or d['features']!=state['features']:raise FoundationError('Frozen inference model changed')
        expected=d['request'].get('expected_policy_sha256')
        if expected:
            adjusted=inference_outputs([i['prediction'] for i in d['items']],policy_for(study,final,state),expected,req.positive_label,req.negative_label)
            if (d.get('classification_policy')!=adjusted['classification_policy'] or
                    [i.get('adjusted_score') for i in d['items']]!=adjusted['adjusted_scores'] or
                    [i.get('predicted_label') for i in d['items']]!=adjusted['predicted_labels']):
                raise FoundationError('Frozen classification result policy mismatch')
        elif 'classification_policy' in d or any('adjusted_score' in i or 'predicted_label' in i for i in d['items']):
            raise FoundationError('Unrequested frozen classification output')
        self.service.bundle(pid,d['bundle_id'])
        for ref in d['source_refs'].values():
            sem,src,_=self.service.semantic(pid,ref['asset_id'],ref['version_id'],ref['semantic_sha256'])
            if hash_file(src['path'])!=ref['source_sha256'] or _semantic_identity(sem)!=ref['semantic_identity']:raise FoundationError('Frozen inference source changed')
        return d


def rows(d):
    for item in d['items']:
        yield _prediction_row(item,scope=d['scope'],model=d['model'],prediction_kind='positive_class_probability' if d['task_kind']=='tabular_classification' else 'numeric_forecast',sample=item['sample_id'],entity=item['entity'],decision=item['decision_at'],target=item['target_at'],source_row=item['source_row'],unit=d['unit'])


def classification_csv(service,pid,result_id,expected_policy_sha256):
    """Export the exact evaluated-policy output separately from legacy raw-score BI."""
    import csv,io
    doc=RawPredictions(service).get(pid,result_id)
    policy=doc.get('classification_policy')
    if not policy or expected_policy_sha256!=policy['policy_sha256']:
        raise FoundationError('Select the exact frozen classification policy result')
    fields=('sample_id','business_key','entity','decision_at','target_at','source_row','prediction','adjusted_score','predicted_label','threshold','policy_sha256','result_sha256')
    out=io.StringIO(newline='');writer=csv.DictWriter(out,fieldnames=fields);writer.writeheader()
    def safe(v):
        return "'"+v if isinstance(v,str) and v.lstrip().startswith(('=','+','-','@')) else v
    for item in doc['items']:
        row={k:item[k] for k in fields[:-3]}
        row.update(threshold=policy['threshold'],policy_sha256=policy['policy_sha256'],result_sha256=result_id)
        writer.writerow({k:safe(v) for k,v in row.items()})
    return out.getvalue()
