"""Business-semantic change impact checker; conservative by default."""
from .validate import validate_json


def split_version(v):
    return tuple(int(x) for x in v.split('.'))


def compare_contracts(before, after):
    old=validate_json(before,'contract');new=validate_json(after,'contract')
    if old or new:
        raise ValueError('Both contracts must validate before compatibility evaluation')
    breaking=[];nonbreaking=[]
    if before['contract_id']!=after['contract_id']:
        breaking.append('contract identity changed')
    for key in ('grain','record_kind','domain','shapes','business_context','usage_policy','standard_refs'):
        if before.get(key)!=after.get(key):breaking.append(key+' changed')
    for key in ('source_system','source_object'):
        if before['producer'].get(key)!=after['producer'].get(key):
            breaking.append('producer.'+key+' changed')
    for key in ('mode','format','sequence_field'):
        if before['delivery'].get(key)!=after['delivery'].get(key):
            breaking.append('delivery.'+key+' changed')
    for key in ('primary_key','business_key','entity_namespace','foreign_keys'):
        if before['keys'].get(key)!=after['keys'].get(key):breaking.append('keys.'+key+' changed')
    for key in ('event_time_field','known_at_field','ingested_at_field','valid_from_field','valid_to_field',
                'target_time_field','issued_at_field','label_mature_at_field','revision_field',
                'availability_clock','timezone'):
        if before['temporal'].get(key)!=after['temporal'].get(key):breaking.append('temporal.'+key+' changed')
    if before['security']['classification']!=after['security']['classification']:
        breaking.append('classification changed; requires security reapproval')
    oldf={x['field_id']:x for x in before['fields']}
    newf={x['field_id']:x for x in after['fields']}
    for fid,f in oldf.items():
        if fid not in newf:
            breaking.append('removed stable field: '+fid);continue
        g=newf[fid]
        for k in ('name','type','semantic_type','unit','currency','scale','precision','code_set',
                  'availability_role','available_at_field','source_namespace','semantic_ref','tax_basis','is_label','privacy_transform'):
            if f.get(k)!=g.get(k):
                breaking.append(fid+': '+k+' changed')
        if f['nullable'] and not g['nullable']:
            breaking.append(fid+': became required')
        if not f['nullable'] and g['nullable']:
            nonbreaking.append(fid+': relaxed nullability')
    for fid,f in newf.items():
        if fid not in oldf:
            (nonbreaking if f['nullable'] else breaking).append('added '+('optional' if f['nullable'] else 'required')+' field: '+fid)
    oldrules={x['rule_id']:x for x in before['quality_rules']}
    newrules={x['rule_id']:x for x in after['quality_rules']}
    for rid,rule in newrules.items():
        if rid not in oldrules and rule['severity']=='block':
            breaking.append('new mandatory quality rule: '+rid)
        elif rid in oldrules and rule!=oldrules[rid]:
            breaking.append('quality rule changed: '+rid)
    for rid in oldrules:
        if rid not in newrules:breaking.append('quality rule removed: '+rid)
    oldv=split_version(before['contract_version']);newv=split_version(after['contract_version'])
    if newv<=oldv:
        breaking.append('version must increase')
    if breaking and newv[0]==oldv[0]:
        breaking.append('breaking change requires a new major version')
    if not breaking and nonbreaking and newv[:2]==oldv[:2]:
        breaking.append('new optional fields require at least a minor version bump')
    return {'compatible':not breaking,'breaking':breaking,'nonbreaking':nonbreaking,
            'previous_version':before['contract_version'],'new_version':after['contract_version']}
