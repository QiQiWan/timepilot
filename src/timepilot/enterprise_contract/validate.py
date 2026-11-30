#!/usr/bin/env python3
"""Offline structural and semantic validation of supply-chain data contracts.

The enterprise profile is independent of ODCS. Structural validation is not a
substitute for running data quality checks or executing access policy.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parent
MAP = {
    'contract': 'sc_dataset_contract.v1.schema.json',
    'event': 'sc_event_envelope.v1.schema.json',
    'mapping': 'sc_entity_mapping.v1.schema.json',
    'snapshot': 'sc_snapshot_manifest.v1.schema.json',
    'metric': 'sc_metric_contract.v1_2.schema.json',
    'policy': 'sc_access_policy.v1_2.schema.json',
    'quality': 'sc_quality_receipt.v1_2.schema.json',
}
SHA = re.compile(r'^[0-9a-f]{64}$')


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def timestamp(value):
    date = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if date.utcoffset() is None:
        raise ValueError('Timestamp has no UTC offset')
    return date


def schema_file(data, kind):
    if kind == 'contract' and data.get('schema_version') == 'scdc-1.2':
        return ROOT / 'schemas/sc_dataset_contract.v1_2.schema.json'
    if kind == 'contract' and data.get('schema_version') == 'scdc-1.1':
        return ROOT / 'schemas/sc_dataset_contract.v1_1.schema.json'
    return ROOT / 'schemas' / MAP[kind]


def validate_json(data, kind):
    schema = load(schema_file(data, kind))
    errors = [f'JSON Schema: {e.message} at {list(e.path)}'
              for e in Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(data)]
    if errors:
        return sorted(errors)
    if kind == 'contract':
        return validate_contract(data)
    if kind == 'event':
        if data['record_mode'] == 'actual' and timestamp(data['known_at']) < timestamp(data['occurred_at']):
            errors.append('Actual event cannot be known before it occurs')
        if data.get('supersedes_event_id') == data['event_id']:
            errors.append('Event cannot supersede itself')
        if data['record_mode']=='revision' and not data.get('supersedes_event_id'):
            errors.append('Revision event must point to superseded event')
    elif kind == 'mapping':
        if timestamp(data['valid_from']) >= timestamp(data['valid_to']):
            errors.append('Mapping validity interval must be nonempty and increasing')
    elif kind == 'snapshot':
        if not SHA.fullmatch(data['content_sha256']):
            errors.append('Snapshot content_sha256 must be lowercase 64-character SHA256')
        if data['storage_uri'].strip().lower().startswith(('http://','https://')):
            errors.append('Snapshot must use a controlled immutable object reference')
    return errors


def validate_contract(data):
    errors = []
    v11 = data['schema_version'] in ('scdc-1.1', 'scdc-1.2')
    v12 = data['schema_version'] == 'scdc-1.2'
    fields = data['fields']
    names = [f['name'] for f in fields]
    field_ids = [f['field_id'] for f in fields]
    if len(names) != len(set(names)):
        errors.append('Duplicate field names')
    if len(field_ids) != len(set(field_ids)):
        errors.append('Duplicate stable field IDs')
    field_types = {f['name']: f['type'] for f in fields}
    field_index = set(names)
    keys = data['keys']
    for key_name in ('primary_key', 'business_key'):
        keys_list = keys.get(key_name, [])
        if len(keys_list) != len(set(keys_list)):
            errors.append(f'Duplicate {key_name} fields')
        for col in keys_list:
            if col not in field_index:
                errors.append(f'Unknown primary/business key: {col}')
    for col in keys['primary_key']:
        for f in fields:
            if f['name'] == col and f['nullable']:
                errors.append(f'Primary key must not be nullable: {col}')
    for fk in keys.get('foreign_keys', []):
        for col in fk['fields']:
            if col not in field_index:
                errors.append(f'Unknown foreign-key column: {col}')
        if len(fk['fields']) != len(fk['reference_fields']):
            errors.append('Foreign-key column cardinality mismatch')
        if len(fk['fields']) != len(set(fk['fields'])):
            errors.append('Foreign-key fields must be distinct')
        if fk['cardinality'] in ('many_to_many_bridge', 'one_to_many_aggregate') and fk['join_policy'] == 'exact':
            errors.append('Multiplicity-expanding joins require an explicit bridge or aggregate')
        if v11 and fk['namespace'] != keys['entity_namespace'] and not fk.get('mapping_contract'):
            errors.append(f'Cross-namespace join needs approved mapping_contract: {fk["reference_contract"]}')
    temporal = data['temporal']
    for name, col in temporal.items():
        if name.endswith('_field'):
            if col not in field_index:
                errors.append(f'Unknown temporal field {name}: {col}')
            elif name not in ('revision_field','sequence_field') and field_types[col] != 'timestamp':
                errors.append(f'Temporal field {name} must refer to a timestamp: {col}')
    if v11:
        # Shape tags are multi-label, but a primary record kind must retain
        # its essential business shape to avoid incompatible task routing.
        required_shapes={'master':{'entity'},'transaction':{'table'},
            'snapshot':{'table'},'event':{'event'},'timeseries':{'series','panel'},
            'relation':{'edge'},'forecast':{'external'},'reference':{'table'},
            'document':{'media_ref'},'scenario':{'external'}}
        if not set(data['shapes']) & required_shapes[data['record_kind']]:
            errors.append('Record kind and logical shapes are inconsistent')
        try: ZoneInfo(temporal['timezone'])
        except (ZoneInfoNotFoundError, ValueError):
            errors.append('Invalid IANA timezone')
        if bool(temporal.get('valid_from_field')) != bool(temporal.get('valid_to_field')):
            errors.append('Validity must declare both start and end')
        if temporal['availability_clock'] == 'source_published' and not temporal.get('known_at_field'):
            errors.append('Source publication clock needs known_at_field')
        if temporal['availability_clock'] == 'consumer_visible' and not (temporal.get('known_at_field') and temporal.get('ingested_at_field')):
            errors.append('Consumer clock needs both known_at and ingested_at')
    if data['record_kind'] == 'forecast' and not {'target_time_field', 'issued_at_field'}.issubset(temporal):
        errors.append('Forecast must declare target time and issuance clock')
    if data['record_kind'] == 'snapshot' and 'event_time_field' not in temporal:
        errors.append('Snapshot needs a business as-of timestamp')
    if data['record_kind'] == 'event' and 'event_time_field' not in temporal:
        errors.append('Event needs an occurred_at timestamp')
    if data['delivery']['mode'] == 'cdc' and 'revision_field' not in temporal:
        errors.append('CDC needs a source revision/sequence field')
    if v11 and data['delivery'].get('sequence_field') and data['delivery']['sequence_field'] not in field_index:
        errors.append('Unknown delivery sequence field')
    semantic_dict = {f['element_id']: f for f in load(ROOT / 'dictionary/core_semantic_registry.v1.json')['fields']}
    code_sets = {x['id']: x for x in load(ROOT / 'dictionary/core_code_sets.v1.json')['code_sets']}
    classification = ['public', 'internal', 'confidential', 'restricted']
    dataset_class = data['security']['classification']
    for f in fields:
        available_field = f.get('available_at_field')
        if available_field and available_field not in field_index:
            errors.append(f'Field availability points to unknown column: {f["name"]}')
        if available_field and field_types.get(available_field) != 'timestamp':
            errors.append(f'Field availability must be a timestamp: {f["name"]}')
        if f['type'] == 'decimal':
            if 'precision' not in f or 'scale' not in f:
                errors.append(f'Decimal must declare precision and scale: {f["name"]}')
            elif f['scale'] > f['precision']:
                errors.append(f'Invalid decimal scale: {f["name"]}')
        if f['semantic_type'] == 'currency' and not f.get('currency'):
            errors.append(f'Money requires currency code: {f["name"]}')
        if v11 and f['semantic_type'] in ('measure','currency') and f['type'] not in ('int64','float64','decimal'):
            errors.append(f'Numeric business measure must have a numeric physical type: {f["name"]}')
        if v11:
            if f['semantic_type'] in ('measure', 'currency') and not f.get('unit'):
                errors.append(f'Numeric business measure needs unit: {f["name"]}')
            if f['availability_role'] == 'future_known' and not (available_field or temporal.get('issued_at_field')):
                errors.append(f'Future-known field needs source issuance clock: {f["name"]}')
            if f.get('semantic_ref'):
                ref = f['semantic_ref']
                if ref not in semantic_dict:
                    errors.append(f'Unknown semantic reference: {ref}')
                elif semantic_dict[ref]['recommended_type'] not in (f['type'], 'number'):
                    errors.append(f'Semantic type mismatch for {ref}')
            if f.get('code_set') and f['code_set'] not in code_sets:
                errors.append(f'Unregistered code_set: {f["code_set"]}')
            if f.get('code_set') in code_sets and data['status']=='active' and code_sets[f['code_set']]['status']!='approved':
                errors.append(f'Active contract cannot use unapproved code set: {f["code_set"]}')
            if f['semantic_type']=='currency' and data['status']=='active' and f.get('tax_basis','unknown')=='unknown':
                errors.append(f'Active money contract must confirm tax basis: {f["name"]}')
            if f.get('data_classification') and classification.index(f['data_classification']) > classification.index(dataset_class):
                errors.append(f'Field sensitivity exceeds data contract: {f["name"]}')
    seen_rules = set()
    for r in data['quality_rules']:
        if r['rule_id'] in seen_rules:
            errors.append(f'Duplicate quality rule: {r["rule_id"]}')
        seen_rules.add(r['rule_id'])
        for col in r['fields']:
            if col not in field_index:
                errors.append(f'Quality rule {r["rule_id"]} references missing field: {col}')
        if r['type'] == 'range' and r.get('min_value') is not None and r.get('max_value') is not None:
            if r['min_value'] > r['max_value']:
                errors.append(f'Quality range inverted: {r["rule_id"]}')
        if v12 and r['type']=='regex':
            pat=r.get('pattern','')
            # Regex is intentionally restricted to simple patterns; unbounded
            # backtracking expressions cannot be safely evaluated using stdlib re.
            if not pat or any(token in pat for token in ('(',')','|','(?','\\1')):
                errors.append(f'Unsupported unsafe regex pattern: {r["rule_id"]}')
        if v12 and r['type']=='max_length' and not r.get('max_length'):
            errors.append(f'Maximum length rule needs max_length: {r["rule_id"]}')
        if v11 and r['type'] == 'accepted_values' and not r.get('allowed_values'):
            errors.append(f'Accepted-values rule must list values: {r["rule_id"]}')
    if v11:
        gov = data['governance']
        roles = [x['role'] for x in gov['approvals']]
        if len(roles) != len(set(roles)):
            errors.append('Duplicate approval roles')
        if data['status'] in ('active', 'deprecated', 'retired'):
            needs = {'business_owner','technical_owner'}
            if gov['approval_status'] != 'approved' or not needs.issubset(roles):
                errors.append('Active or retired contract needs business and technical approvals')
        if data['status'] == 'draft' and gov['approval_status'] == 'approved':
            errors.append('Draft cannot have final approval status')
        if 'panel' in data['shapes'] or 'series' in data['shapes']:
            if not temporal.get('event_time_field'):
                errors.append('Panel/series require event-time field')
        if 'event' in data['shapes'] and not temporal.get('event_time_field'):
            errors.append('Event shape requires event-time field')
    if v12:
        ctx = data['business_context']
        use = data['usage_policy']
        refs = data['standard_refs']
        if ctx['system_of_record'] != data['producer']['source_system']:
            errors.append('Business system of record differs from producer source')
        if ctx['change_semantics'] == 'cdc' and data['delivery']['mode'] != 'cdc':
            errors.append('Business change semantics and delivery mode disagree')
        if use['predictive_availability'] == 'verified_consumer_clock' and temporal.get('availability_clock') != 'consumer_visible':
            errors.append('Consumer-clock policy requires consumer-visible temporal availability')
        if use['predictive_availability'] == 'verified_source_clock' and temporal.get('availability_clock') != 'source_published':
            errors.append('Source-clock policy requires source-published temporal availability')
        if use['predictive_availability'] == 'forbidden' and 'forecasting' in use['allowed_purposes']:
            errors.append('Predictive use cannot be both forbidden and permitted')
        if (use['predictive_availability'] != 'forbidden' and 'forecasting' in use['allowed_purposes']
                and not temporal.get('known_at_field')):
            errors.append('Predictive use requires a publication clock')
        for fname in use['prohibited_fields']:
            if fname not in field_index:
                errors.append('Unknown prohibited field: ' + fname)
        if any(f.get('is_label',False) for f in fields) and use['label_policy'] == 'not_a_label':
            errors.append('Declared label field needs explicit label policy')
        if use['label_policy'] == 'matured_only' and not temporal.get('label_mature_at_field'):
            errors.append('Matured labels require label_mature_at_field')
        if len(ctx['entity_types']) != len(set(ctx['entity_types'])):
            errors.append('Duplicate business entity type')
        if refs['unit_dictionary'] != 'sc-units-1.2':
            errors.append('Unknown unit dictionary version')
        registered_units = {x['unit'] for x in load(ROOT / 'dictionary/core_units.v1_2.json')['units']}
        for f in fields:
            if f.get('unit') and f['unit'] not in registered_units:
                errors.append(f'Unregistered unit for {f["name"]}: {f["unit"]}')
            if str(f.get('unit','')).startswith('row:'):
                unit_column=f['unit'].split(':',1)[1]
                spec=next((x for x in fields if x['name']==unit_column),None)
                if not spec or spec['type']!='string' or spec['nullable']:
                    errors.append('Row-declared unit needs a required string unit column: '+f['name'])
                if use.get('predictive_availability')!='forbidden' or 'forecasting' in use.get('allowed_purposes',[]):
                    errors.append('Row-declared units require a separately normalized predictive contract: '+f['name'])
            if f.get('is_label') and f['name'] not in use['prohibited_fields']:
                errors.append(f'Label must be prohibited as feature: {f["name"]}')
            if f.get('privacy_transform') == 'none' and f.get('data_classification') == 'restricted':
                errors.append(f'Restricted field requires an explicit privacy transform: {f["name"]}')
        if data['record_kind'] == 'scenario' and 'scenario' not in use['allowed_purposes']:
            errors.append('Scenario contract must declare scenario as an allowed purpose')
    return errors


def infer_kind(name):
    if name.endswith('.contract.json'): return 'contract'
    if name.endswith('.metric.json'): return 'metric'
    if name.endswith('.policy.json'): return 'policy'
    if name.endswith('.quality.json'): return 'quality'
    if name.endswith('.event.json'): return 'event'
    if name.endswith('.mapping.json'): return 'mapping'
    if name.endswith('.example.json'): return 'snapshot'
    raise ValueError('Unknown file kind: ' + name)


def main():
    parser = argparse.ArgumentParser(description='Validate supply-chain enterprise contracts')
    parser.add_argument('--example', action='append')
    args = parser.parse_args()
    paths = [Path(x) for x in args.example] if args.example else (sorted((ROOT / 'examples').glob('*.json')) + sorted((ROOT / 'templates').glob('*.contract.json')))
    failures = 0
    for p in paths:
        problems = validate_json(load(p), infer_kind(p.name))
        print(('PASS' if not problems else 'FAIL'), p.name)
        for e in problems: print('  -', e)
        failures += bool(problems)
    print('validated', len(paths), 'examples; failures', failures)
    return 1 if failures else 0

if __name__ == '__main__':
    raise SystemExit(main())
