"""Read-only enterprise data-contract bridge to TimePilot AssetSemantic v1.

Never invent business clocks, approve a draft, or publish another project's
asset. The caller supplies project-scoped, signed source columns only.
"""
from __future__ import annotations
import hashlib
import json
import re
from pathlib import Path
from pydantic import BaseModel,Field,ConfigDict
from .validate import validate_json
from .catalog import get_template
from timepilot.data_foundation.contracts import AssetSemantic,FieldRule,content_sha


class EnterprisePreviewRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    asset_id: str=Field(min_length=1,max_length=150)
    version_id: str=Field(min_length=1,max_length=150)
    contract: dict|None=None
    template_id: str|None=Field(default=None,min_length=2,max_length=80)
    column_map: dict[str,str]=Field(default_factory=dict,max_length=512)
    entity_key_hint: str|None=None


TYPE_MAP={'string':'string','boolean':'boolean','int64':'integer','float64':'float',
          'decimal':'decimal','timestamp':'datetime','date':'date','binary':'binary',
          'list':'list','struct':'struct'}
SEMANTIC_MAP={'identifier':'identifier','measure':'measurement','category':'category',
              'time':'time','status':'status','currency':'currency','label':'label',
              'text':'text','boolean':'boolean','reference':'unknown'}
KIND_TO_SHAPE={'master':['entity'],'transaction':['table'],'snapshot':['table'],
               'event':['event'],'timeseries':['series'],'relation':['edge'],
               'forecast':['external'],'reference':['table'],'scenario':['external'],
               'document':['media_ref']}


def standards_profile_sha256():
    # Pin code and reference data used to interpret the enterprise contract.
    root=Path(__file__).resolve().parent
    files=[root/'adapter.py',root/'validate.py',root/'catalog.py',root/'visibility.py',root/'profile.py',root/'compatibility.py',root/'impact.py',root/'crosswalk.py',*(root/'schemas').glob('*.json'),
           *(root/'dictionary').glob('*.json'),*(root/'templates').glob('*.json')]
    digest=hashlib.sha256()
    for file in sorted(files,key=lambda x:x.relative_to(root).as_posix()):
        digest.update(file.relative_to(root).as_posix().encode('utf-8')+b'\0')
        digest.update(hashlib.sha256(file.read_bytes()).digest())
    return digest.hexdigest()


def inspect_enterprise_contract(contract,*,asset_id,version_id,source_columns,source_sha256,
                                entity_key_hint=None,column_map=None):
    # The contract must be an actual supplied document or a bundled unapproved
    # template. No user-controlled file path or executable expression is allowed.
    if not isinstance(contract,dict):
        raise ValueError('Enterprise contract must be an object')
    if len(json.dumps(contract,ensure_ascii=False)) > 200000:
        raise ValueError('Enterprise contract exceeds 200 KB preview limit')
    column_map=column_map or {}
    if not isinstance(column_map,dict) or len(column_map)>512:
        raise ValueError('Invalid source-column mapping')
    allowed_names={f.get('name') for f in contract.get('fields',[]) if isinstance(f,dict)}
    invalid_map=[n for n in column_map if n not in allowed_names]
    if invalid_map:raise ValueError('Column mapping references unknown enterprise fields: '+','.join(invalid_map[:10]))
    if any(not isinstance(col,str) or not col or len(col)>256 for col in column_map.values()):
        raise ValueError('Every mapped source column must be a nonempty field name')
    issues=validate_json(contract,'contract')
    # Do not claim compliance if only the legacy version is available.
    shapes=contract.get('shapes') or KIND_TO_SHAPE.get(contract.get('record_kind'),['table'])
    if len(contract.get('fields',[]))>512:issues.append('Contract exceeds TimePilot field limit')
    if len(shapes)>6:issues.append('TimePilot supports at most six declared shapes')
    if len(contract.get('keys',{}).get('primary_key',[]))>4:
        issues.append('TimePilot supports at most four primary key columns; no key may be dropped')
    columns=set(source_columns)
    field_names={f.get('name'):column_map.get(f.get('name'),f.get('source_field',f.get('name')))
                 for f in contract.get('fields',[]) if isinstance(f,dict)}
    missing=sorted(set(field_names.values())-columns)
    extra=sorted(columns-set(field_names.values()))
    if missing:issues.append('Signed asset is missing contracted columns: '+','.join(missing[:10]))
    if extra:issues.append('Contract does not review every source column: '+','.join(extra[:10]))
    if len(set(field_names.values()))!=len(field_names):issues.append('Several enterprise fields refer to the same source column')
    if not isinstance(source_sha256,str) or not re.fullmatch(r'[0-9a-f]{64}',source_sha256):
        issues.append('Missing immutable source signature')
    if contract.get('status')!='active':
        issues.append('Enterprise contract is not active and approved')
    time=contract.get('temporal',{})
    clock=time.get('availability_clock')
    if clock not in ('source_published','consumer_visible','not_for_prediction'):
        issues.append('Unrecognized enterprise availability-clock policy')
    if clock=='not_for_prediction':
        issues.append('Enterprise contract explicitly prohibits predictive features')
    usage=contract.get('usage_policy',{})
    if usage.get('predictive_availability')=='forbidden':
        issues.append('Enterprise usage policy prohibits predictive features')
    prohibited=set(usage.get('prohibited_fields') or [])
    label_names={f.get('name') for f in contract.get('fields',[]) if f.get('semantic_type')=='label'}
    # Only explicitly matured labels may be published as Y-only fields. Other
    # usage restrictions have no lossless internal representation yet.
    if prohibited and (not prohibited.issubset(label_names) or usage.get('label_policy')!='matured_only' or not time.get('label_mature_at_field')):
        issues.append('Label/prohibited field restrictions require per-task reviewed X/Y roles')
    if contract.get('record_kind') in ('document','scenario'):
        issues.append('This record kind needs a specialized model adapter before use as a training table')
    if contract.get('keys',{}).get('foreign_keys'):
        issues.append('Cross-asset foreign keys require separately reviewed TimePilot relations')
    if any(s in shapes for s in ('panel','event','edge','hierarchy')) and not entity_key_hint:
        issues.append('Multi-entity, event and graph semantics need an explicit entity key')
    if entity_key_hint and entity_key_hint not in field_names:
        issues.append('Entity key hint must name a contracted field')
    field_list=[]
    for field in contract.get('fields',[]):
        col=field_names.get(field.get('name'))
        if not col or col not in columns:continue
        try:
            field_list.append(FieldRule(source_column=col,
                semantic_type=SEMANTIC_MAP.get(field.get('semantic_type'),'unknown'),
                physical_type=TYPE_MAP.get(field.get('type'),'unknown'),
                status='proposed',unit=field.get('unit'),nullable=field.get('nullable',True),
                availability_role=('postfact' if field.get('name') in prohibited and field.get('name') in label_names else field.get('availability_role') if field.get('availability_role') in
                    ('static','observed','future_known','postfact') else 'unspecified'),
                available_at_column=field_names.get(field.get('available_at_field')) if field.get('available_at_field') else None,
                enterprise_field_id=field.get('field_id')))
        except ValueError as exc:
            issues.append('Invalid TimePilot field mapping '+str(col)+': '+str(exc))
    # Present uncontracted columns for manual review; never silently discard.
    for col in extra:
        try:field_list.append(FieldRule(source_column=col))
        except ValueError:issues.append('Uncontracted column is invalid: '+str(col))
    semantic=None
    record_kind=contract.get('record_kind')
    roles={f.get('availability_role') for f in contract.get('fields',[]) if isinstance(f,dict)}
    record_mode={'forecast':'forecast','scenario':'scenario'}.get(record_kind,'unknown')
    if record_kind=='timeseries' and 'observed' in roles and 'future_known' not in roles:
        record_mode='observed'
    if field_list and len(field_list)<=512 and not any(i.startswith('Signed asset') for i in issues):
        keys=contract.get('keys',{})
        def source(field):return field_names.get(field) if field else None
        try:
            semantic=AssetSemantic(asset_id=asset_id,version_id=version_id,
                shapes=shapes[:6],record_mode=record_mode,grain=str(contract.get('grain','needs review'))[:120],fields=field_list,
                primary_key=[source(x) for x in keys.get('primary_key',[])][:4],
                entity_key=source(entity_key_hint),entity_namespace=keys.get('entity_namespace') if entity_key_hint else None,
                event_time=source(time.get('event_time_field')),
                known_at=source(time.get('known_at_field')),
                consumer_received_at=source(time.get('ingested_at_field')),
                revision_known_at=source(time.get('revision_known_at_field')),
                issued_at=source(time.get('issued_at_field')),
                availability_clock=clock if clock in ('source_published','consumer_visible') else 'source_published',
                enterprise_contract_sha256=hashlib.sha256(json.dumps(contract,sort_keys=True,separators=(',',':'),
                                                          ensure_ascii=False).encode('utf-8')).hexdigest(),
                valid_from=source(time.get('valid_from_field')),
                valid_to=source(time.get('valid_to_field')),
                label_mature_at=source(time.get('label_mature_at_field')),
                time_zone=time.get('timezone'),
                availability='known_time' if time.get('known_at_field') else 'unknown',
                confirmed=False,review_note='Enterprise contract imported as unconfirmed proposal')
        except (ValueError,TypeError) as e:
            issues.append('Mapping to TimePilot contract requires review: '+str(e))
    elif not field_list:
        issues.append('No source field could be mapped')
    contract_sha=hashlib.sha256(json.dumps(contract,sort_keys=True,separators=(',',':'),
                              ensure_ascii=False).encode('utf-8')).hexdigest()
    mapped_count=len([col for col in field_names.values() if col in columns])
    total_fields=len(field_names)
    fix_actions=[]
    if missing:fix_actions.append('在字段映射中选择已有源列，或由数据负责人补充缺失字段。')
    if extra:fix_actions.append('逐项确认未纳入合同的源字段含义，必要时更新合同版本。')
    if clock=='consumer_visible':fix_actions.append('已映射时间字段；待确认语义后 TaskView 会计算 max(源发布时间,消费端接收时间,修订时间)，逐字段审计，不再要求预先生成派生列。')
    if contract.get('status')!='active':fix_actions.append('请业务和技术责任人正式审批合同；此预检不具备审批权限。')
    if any(x in shapes for x in ('panel','event','edge')) and not entity_key_hint:
        fix_actions.append('为多实体数据确认业务实体主键及命名空间。')
    return {'status':'review_required' if not issues else 'blocked',
            'issues':issues,'contract_id':contract.get('contract_id'),
            'contract_version':contract.get('contract_version'),
            'enterprise_contract_sha256':contract_sha,'source_sha256':source_sha256,
            'standards_profile_sha256':standards_profile_sha256(),
            'contract_schema_version':contract.get('schema_version'),
            'can_auto_confirm':False,
            'semantic_proposal':semantic.model_dump(mode='json') if semantic else None,
            'semantic_proposal_sha256':content_sha(semantic) if semantic else None,
            'available_source_columns':sorted(columns),
            'field_mapping':field_names,
            'mapping_coverage':{'matched':mapped_count,'total':total_fields,
                                'missing':missing,'unreviewed_source_columns':extra},
            'next_actions':fix_actions,
            'review_mode':'read_only_no_approval_no_publish'}
