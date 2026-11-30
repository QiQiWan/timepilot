"""Immutable, explicitly reviewed cross-system ID mappings for temporal dimension joins.
Approval references are business assertions, not externally authenticated attestations.
The catalog never rewrites the original entity identifiers.
"""
from __future__ import annotations
from bisect import bisect_right
import json
from collections import defaultdict
from pydantic import Field
from .contracts import Strict, FoundationError, content_sha
from .temporal import parse_time, feature_clock
from .service import json_text, utcnow
from timepilot.enterprise_contract.crosswalk import _verify


class EntityMappingInput(Strict):
    name: str = Field(min_length=1,max_length=120)
    source_system: str = Field(min_length=1,max_length=120)
    source_namespace: str = Field(min_length=1,max_length=80)
    canonical_namespace: str = Field(min_length=1,max_length=80)
    mappings: list[dict] = Field(min_length=1,max_length=20000)
    approval_ref: str = Field(min_length=4,max_length=300)
    review_note: str = Field(min_length=4,max_length=800)
    confirm: bool = False


def initialize(service):
    with service.catalog._lock, service.catalog._db() as db:
        db.execute('''CREATE TABLE IF NOT EXISTS df_entity_mappings(
          project_id TEXT NOT NULL, mapping_set_id TEXT NOT NULL,
          document TEXT NOT NULL, created_at TEXT NOT NULL,
          PRIMARY KEY(project_id,mapping_set_id))''')


def actor(service,pid,*,write=False):
    (service.catalog.writable if write else service.catalog.get)(pid)
    security=getattr(service.catalog,'security',None)
    if security is None:return 'local'
    from timepilot.enterprise_security import CURRENT_PRINCIPAL,SecurityError
    principal=CURRENT_PRINCIPAL.get()
    if principal is None:raise SecurityError('Login required')
    security.allowed_project(principal,pid,required='editor' if write else 'viewer')
    return principal.user_id


def register(service,pid,request):
    reviewer=actor(service,pid,write=True)
    if not request.confirm:raise FoundationError('Explicit confirmation of externally reviewed entity mappings is required')
    if request.source_namespace==request.canonical_namespace:
        raise FoundationError('Cross-system mapping requires distinct namespaces')
    payload=request.model_dump(mode='json',exclude={'confirm'})
    if len(json_text(payload).encode('utf-8'))>12_000_000:
        raise FoundationError('Mapping set exceeds 12 MB')
    for key in ('name','source_system','source_namespace','canonical_namespace','approval_ref','review_note'):
        if not payload[key].strip():raise FoundationError('Mapping review fields must not be blank')
    for row in request.mappings:
        if any(not isinstance(v,str) or not v.strip() or len(v)>1000 for v in row.values()):
            raise FoundationError('Mapping entries must contain bounded nonempty strings')
        if (row.get('status')!='approved' or row.get('source_system')!=request.source_system
            or row.get('source_namespace')!=request.source_namespace or row.get('canonical_namespace')!=request.canonical_namespace):
            raise FoundationError('Only approved entries in the declared system and namespace pair can be registered')
    errors,_=_verify(request.mappings)
    if errors:raise FoundationError('; '.join(errors[:10]))
    payload['mappings']=sorted(payload['mappings'],key=lambda r:r['mapping_id'])
    doc={'schema_version':'tp-entity-mapping-1.0','project_id':pid,'registered_by':reviewer,**payload}
    mid=content_sha(doc)
    with service.catalog._lock,service.catalog._db() as db:
        db.execute('INSERT OR IGNORE INTO df_entity_mappings VALUES(?,?,?,?)',(pid,mid,json_text(doc),utcnow()))
    return get(service,pid,mid,include_entries=False)


def get(service,pid,mid,*,include_entries=True):
    actor(service,pid)
    with service.catalog._db() as db:
        row=db.execute('SELECT document,created_at FROM df_entity_mappings WHERE project_id=? AND mapping_set_id=?',(pid,mid)).fetchone()
    if row is None:raise KeyError('Project entity mapping not found')
    doc=json.loads(row['document'])
    if content_sha(doc)!=mid or doc.get('project_id')!=pid:
        raise FoundationError('Entity mapping signature mismatch')
    result={k:v for k,v in doc.items() if include_entries or k!='mappings'}
    return {**result,'mapping_set_id':mid,'created_at':row['created_at'],'entry_count':len(doc['mappings']),
            'external_approval_verified':False}


def list_sets(service,pid):
    actor(service,pid)
    with service.catalog._db() as db:
        rows=db.execute('SELECT mapping_set_id FROM df_entity_mappings WHERE project_id=? ORDER BY created_at DESC LIMIT 100',(pid,)).fetchall()
    return {'items':[get(service,pid,r['mapping_set_id'],include_entries=False) for r in rows]}


def relation_mapping(service,pid,rel,left,right):
    if not rel.crosswalk_id:
        if not left.entity_namespace or left.entity_namespace!=right.entity_namespace:
            raise FoundationError('Ambiguous cross-system ID: approve an entity namespace mapping first')
        return None
    doc=get(service,pid,rel.crosswalk_id)
    if (doc['source_namespace']!=left.entity_namespace or doc['canonical_namespace']!=right.entity_namespace
        or rel.left_key!=left.entity_key or rel.right_key!=right.entity_key):
        raise FoundationError('Mapping namespaces and reviewed entity keys must match the relation')
    if not left.event_time or not left.time_zone or left.availability!='known_time':
        raise FoundationError('Mapped relation requires a reviewed anchor event and publication clock')
    return doc


class MappingIndex:
    def __init__(self,doc):
        self.doc=doc;groups=defaultdict(list)
        for entry in doc['mappings']:
            groups[entry['source_id']].append((parse_time(entry['valid_from'],None,name='mapping valid_from'),
                 parse_time(entry['valid_to'],None,name='mapping valid_to'),
                 parse_time(entry['known_at'],None,name='mapping known_at'),entry))
        self.groups={k:sorted(v,key=lambda t:t[0]) for k,v in groups.items()}
        self.starts={k:[t[0] for t in v] for k,v in self.groups.items()}

    def candidate(self,source_id,event):
        rows=self.groups.get(source_id,[])
        i=bisect_right(self.starts.get(source_id,[]),event)-1
        return rows[i] if i>=0 and event<rows[i][1] else None

    def resolve(self,row,sem,rel,decision,*,row_id):
        event=parse_time(row.get(sem.event_time),sem.time_zone,name='mapping anchor event time')
        if event>decision:return None,'MAPPING_FUTURE_ANCHOR',None
        visible,_,clock=feature_clock(row,semantic=sem,column=rel.left_key,decision=decision,row_id=row_id)
        if not visible:return None,'MAPPING_SOURCE_KEY_NOT_VISIBLE',None
        # The canonical ID also depends on the event clock that selects its validity interval.
        visible,_,event_clock=feature_clock(row,semantic=sem,column=sem.event_time,decision=decision,row_id=row_id)
        if not visible:return None,'MAPPING_EVENT_TIME_NOT_VISIBLE',None
        system_clock=None
        if 'source_system' in row:
            if row['source_system']!=self.doc['source_system']:
                return None,'MAPPING_SOURCE_SYSTEM_MISMATCH',None
            visible,_,system_clock=feature_clock(row,semantic=sem,column='source_system',decision=decision,row_id=row_id)
            if not visible:return None,'MAPPING_SOURCE_SYSTEM_NOT_VISIBLE',None
        hit=self.candidate(row.get(rel.left_key),event)
        if not hit:return None,'MAPPING_UNMATCHED',None
        if hit[2]>decision:return None,'MAPPING_NOT_KNOWN_AT_DECISION',None
        bound=max(x for x in (hit[2],clock,event_clock,system_clock) if x is not None)
        return hit[3],'VISIBLE',bound
