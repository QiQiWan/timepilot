"""Project-signed SCDC crosswalk coverage preview; never changes business IDs.

Input mappings are untrusted, potentially self-asserted records. A status of
'approved' is only a dataset value, not authenticated company authorization.
"""
from __future__ import annotations
import csv
from collections import Counter
from pathlib import Path
from .validate import validate_json
from .visibility import _hash_file, _instant
from timepilot.data_foundation.contracts import content_sha


def _verify(mappings:list[dict]):
    if len(mappings)>20000:raise ValueError('Crosswalk list exceeds 20,000 entries')
    issues=[];ids=set();grouped={}
    for entry in mappings:
        errs=validate_json(entry,'mapping')
        if errs:issues.extend(errs[:3]);continue
        mid=entry['mapping_id']
        if mid in ids:issues.append('Duplicate mapping_id: '+mid)
        ids.add(mid)
        if entry['status']!='approved':continue
        start=_instant(entry['valid_from']);end=_instant(entry['valid_to'])
        key=(entry['source_system'],entry['source_namespace'],entry['source_id'])
        grouped.setdefault(key,[]).append((start,end,entry))
    for key,parts in grouped.items():
        parts.sort(key=lambda p:p[0])
        for before,after in zip(parts,parts[1:]):
            if after[0]<before[1]:issues.append('Overlapping mapping intervals for source namespace')
    return issues,grouped


def audit_signed_crosswalk(*,path:Path,manifest:dict,mappings:list[dict],columns:dict[str,str],
                           max_rows:int=1000):
    if not 1<=max_rows<=5000:raise ValueError('Crosswalk preview budget is 1..5000 rows')
    names=[field['name'] for field in manifest['columns']]
    required=('source_system','source_namespace','source_id','valid_at','decision_at')
    if set(columns)!=set(required) or any(value not in names for value in columns.values()):
        raise ValueError('Explicit source-system/namespace/id/validity/decision column mapping is required')
    if len(set(columns.values()))!=len(columns):raise ValueError('Crosswalk time/identity fields must be distinct columns')
    if path.is_symlink() or not path.is_file():raise ValueError('Signed source unavailable')
    sha=manifest['data_sha256']
    if _hash_file(path)!=sha:raise ValueError('Signed source changed before crosswalk audit')
    issues,index=_verify(mappings)
    if issues:
        return {'status':'BLOCKED','errors':issues[:30],'checked_rows':0,
                'requires_external_identity_confirmation':True,'writes_performed':0}
    result=Counter();checked=0;truncated=False
    with path.open(encoding='utf-8-sig',newline='') as source:
        reader=csv.DictReader(source)
        if reader.fieldnames!=names:raise ValueError('Signed source columns mismatch')
        for row in reader:
            if None in row:raise ValueError('Malformed source CSV')
            if checked>=max_rows:truncated=True;break
            checked+=1
            value={field:row.get(column) for field,column in columns.items()}
            if any(not value[k] or not str(value[k]).strip() for k in required):
                result['INVALID_INPUT']+=1;continue
            try:
                effective=_instant(value['valid_at']);decision=_instant(value['decision_at'])
                candidates=[entry for start,end,entry in index.get((value['source_system'],
                    value['source_namespace'],value['source_id']),[]) if start<=effective<end]
                visible=[m for m in candidates if _instant(m['known_at'])<=decision]
                if len(visible)==1:reason='MATCHED'
                elif len(visible)>1:reason='AMBIGUOUS_MAPPING'
                elif candidates:reason='MAPPING_NOT_KNOWN_AT_DECISION'
                else:reason='UNMATCHED_SOURCE_OR_VALIDITY'
            except (ValueError,TypeError):reason='INVALID_TIMESTAMP'
            result[reason]+=1
    if _hash_file(path)!=sha:raise ValueError('Signed source changed during crosswalk audit')
    if not truncated and checked!=manifest['row_count']:
        raise ValueError('Source row count differs from signed manifest')
    fully_matched=not truncated and checked>0 and result['MATCHED']==checked
    return {'schema_version':'tp-enterprise-crosswalk-1.0',
      'status':'REVIEW_REQUIRED' if fully_matched else 'BLOCKED',
      'checked_rows':checked,'source_rows':manifest['row_count'],'truncated':truncated,
      'matched_rows':result['MATCHED'],'coverage':round(result['MATCHED']/checked,6) if checked else 0.0,
      'reasons':dict(sorted(result.items())),'source_sha256':sha,
      'mapping_set_sha256':content_sha(mappings),'row_mapping_sha256':content_sha(columns),
      'requires_external_identity_confirmation':True,'writes_performed':0,
      'notes':['Same numeric/string ID in different systems is not evidence of entity equivalence.',
               'Approved status in uploaded mapping JSON is not verified identity approval.',
               'Unmatched, late and partially scanned records cannot be silently joined to a predictive dataset.']}
