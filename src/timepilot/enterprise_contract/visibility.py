"""Signed, bounded field-level PIT audit for SCDC data in TimePilot.

Returns aggregate evidence only. Cannot approve contracts or feed predictors to a
training task. Unknown clocks, late revisions and immature labels fail closed.
"""
from __future__ import annotations
import csv
import hashlib
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from .adapter import inspect_enterprise_contract


def _hash_file(path:Path)->str:
    digest=hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):digest.update(chunk)
    return digest.hexdigest()


def _instant(value):
    if value is None or not str(value).strip():raise ValueError('Missing clock')
    parsed=datetime.fromisoformat(str(value).replace('Z','+00:00'))
    if parsed.tzinfo is None or parsed.utcoffset() is None:raise ValueError('Clock has no timezone')
    return parsed.astimezone(timezone.utc)


def check_field_at_decision(row:dict,contract:dict,field:dict,decision_value, *,valid_at_value=None):
    """Mirrors the SCDC offline field-visibility rules, with no inferences."""
    policy=contract.get('usage_policy',{})
    name=field['name']
    if 'forecasting' not in policy.get('allowed_purposes',[]):return 'PURPOSE_FORBIDDEN'
    if policy.get('predictive_availability')=='forbidden':return 'PREDICTIVE_USE_FORBIDDEN'
    if name in policy.get('prohibited_fields',[]):return 'PROHIBITED_FEATURE'
    if field.get('is_label') or field.get('semantic_type')=='label':return 'LABEL_CANNOT_BE_X'
    if field.get('availability_role')=='postfact':return 'POSTFACT_VARIABLE'
    temporal=contract['temporal']
    if temporal.get('availability_clock') not in ('source_published','consumer_visible'):
        return 'UNKNOWN_AVAILABILITY_POLICY'
    required=[temporal.get('known_at_field')]
    if temporal.get('availability_clock')=='consumer_visible':required.append(temporal.get('ingested_at_field'))
    if field.get('available_at_field'):required.append(field['available_at_field'])
    if temporal.get('revision_known_at_field'):required.append(temporal['revision_known_at_field'])
    if field.get('availability_role')=='future_known':required.append(temporal.get('issued_at_field'))
    if not all(k and row.get(k) for k in required):return 'UNKNOWN_AVAILABILITY'
    try:
        decision=_instant(decision_value)
        clocks=[_instant(row[k]) for k in required]
        if max(clocks)>decision:return 'LATE_PUBLICATION'
        if field.get('availability_role')=='observed':
            occurred=temporal.get('event_time_field')
            if not occurred or not row.get(occurred):return 'UNKNOWN_EVENT_TIME'
            if _instant(row[occurred])>decision:return 'FUTURE_OBSERVATION'
        if temporal.get('valid_from_field') and valid_at_value is None:
            return 'UNKNOWN_BUSINESS_VALIDITY'
        if valid_at_value is not None and temporal.get('valid_from_field'):
            start=temporal['valid_from_field'];end=temporal.get('valid_to_field')
            end_nullable=next((f.get('nullable',False) for f in contract['fields'] if f['name']==end),False)
            if not end or not row.get(start) or end not in row or (not row.get(end) and not end_nullable):return 'UNKNOWN_BUSINESS_VALIDITY'
            t=_instant(valid_at_value)
            if t < _instant(row[start]) or (row.get(end) and t >= _instant(row[end])):return 'OUTSIDE_VALIDITY'
        return 'VISIBLE'
    except (TypeError,ValueError,OverflowError,KeyError):return 'INVALID_TIMESTAMP'


def audit_signed_visibility(*,path:Path,manifest:dict,contract:dict,asset_id:str,version_id:str,
                            feature_fields:list[str],decision_time_column:str,
                            column_map:dict|None=None,valid_at_column:str|None=None,max_rows:int=1000):
    if not 1<=max_rows<=5000:raise ValueError('Row budget must be between 1 and 5000')
    if not isinstance(feature_fields,list) or not 1<=len(feature_fields)<=64 or len(feature_fields)!=len(set(feature_fields)):
        raise ValueError('Select 1..64 distinct enterprise feature fields')
    if path.is_symlink() or not path.is_file():raise ValueError('Signed source unavailable')
    expected=manifest['data_sha256']
    if not isinstance(expected,str) or not re.fullmatch('[0-9a-f]{64}',expected):raise ValueError('Invalid signed source digest')
    if _hash_file(path)!=expected:raise ValueError('Signed source hash mismatch before PIT audit')
    names=[c['name'] for c in manifest['columns']]
    if len(names)!=len(set(names)):raise ValueError('Duplicate source fields')
    if decision_time_column not in names or (valid_at_column and valid_at_column not in names):
        raise ValueError('Decision or validity time column is absent from signed source')
    mapping=column_map or {}
    contract_fields={f['name']:f for f in contract.get('fields',[])}
    if any(name not in contract_fields for name in feature_fields):raise ValueError('Unknown enterprise feature field')
    from .validate import validate_json
    problems=validate_json(contract,'contract')
    if problems:raise ValueError('Invalid enterprise contract: '+'; '.join(problems[:4]))
    preview=inspect_enterprise_contract(contract,asset_id=asset_id,version_id=version_id,
        source_columns=names,source_sha256=expected,column_map=mapping)
    lookup=preview['field_mapping']
    counters={name:Counter() for name in feature_fields}
    processed=0;truncated=False
    with path.open('r',encoding='utf-8-sig',newline='') as stream:
        reader=csv.DictReader(stream)
        if reader.fieldnames!=names:raise ValueError('Signed CSV columns differ from source manifest')
        for row in reader:
            if None in row or any(v is None for v in row.values()):raise ValueError('Malformed CSV record')
            if processed>=max_rows:
                truncated=True;break
            processed+=1
            mapped={name:row[col] for name,col in lookup.items() if col in row}
            for field_name in feature_fields:
                if lookup.get(field_name) not in names:
                    reason='UNMAPPED_FIELD'
                else:
                    reason=check_field_at_decision(mapped,contract,contract_fields[field_name],
                        row.get(decision_time_column),valid_at_value=row.get(valid_at_column) if valid_at_column else None)
                counters[field_name][reason]+=1
    if _hash_file(path)!=expected:raise ValueError('Signed source changed during PIT audit')
    if not truncated and processed!=manifest['row_count']:raise ValueError('Signed manifest row count mismatch')
    summary=[]
    for name,counts in counters.items():
        visible=counts.get('VISIBLE',0)
        summary.append({'field':name,'source_column':lookup.get(name),'visible_rows':visible,
                        'blocked_rows':processed-visible,'reasons':dict(sorted(counts.items())),
                        'all_checked_rows_visible':processed>0 and visible==processed})
    return {'schema_version':'tp-enterprise-visibility-1.0',
            'status':'review_required' if not truncated and processed>0 and all(x['all_checked_rows_visible'] for x in summary) else 'blocked',
            'review_mode':'sample_pit_only_no_approval_no_training',
            'asset_id':asset_id,'version_id':version_id,'source_sha256':expected,
            'contract_id':contract.get('contract_id'),'contract_version':contract.get('contract_version'),
            'enterprise_contract_sha256':preview['enterprise_contract_sha256'],
            'standards_profile_sha256':preview['standards_profile_sha256'],
            'decision_time_column':decision_time_column,'valid_at_column':valid_at_column,
            'checked_rows':processed,'source_rows':manifest['row_count'],'truncated':truncated,
            'features':summary,'can_auto_confirm':False,
            'notes':['仅为签名 CSV 的有界逐字段时间审计；不会创建特征或训练模型。',
                     '即使所检查样本均可用，未检查行、跨表 PIT、标签成熟和折内拟合仍需在 TaskView/训练器验证。']}
