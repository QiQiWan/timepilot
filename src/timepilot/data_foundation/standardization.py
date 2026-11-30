"""Project-scoped SCDC transformations. Preview is read-only; publish replays the
entire signed plan and uses the existing generic/BI publication pipeline.
No invented business timestamps, implicit currency/identifier conversions or
row dropping. Unsupported contract clauses fail closed.
"""
from __future__ import annotations

import csv
import json
import math
import re
import tempfile
from collections import Counter
from datetime import date
from fractions import Fraction
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from pydantic import Field

from .contracts import AssetSemantic, FoundationError, Strict, content_sha
from .service import hash_file, json_text, utcnow
from .temporal import parse_time
from timepilot.enterprise_contract.adapter import inspect_enterprise_contract, standards_profile_sha256
from timepilot.enterprise_contract.validate import validate_json
from timepilot.project_migrations import catalog_startup_lock

from .audit_index import MAX_AUDIT_ROWS, audit_indices

MAX_ROWS = MAX_AUDIT_ROWS
VERSION = 'tp-standardization-1.1'

def engine_signature():
    root=Path(__file__).resolve().parents[1]
    return content_sha({str(p.relative_to(root)):hash_file(p) for p in (Path(__file__).resolve(),root/'data_foundation/audit_index.py',root/'data_foundation/temporal.py',root/'data_foundation/contracts.py',root/'enterprise_contract/adapter.py',root/'enterprise_contract/validate.py')})


class StandardizationPlan(Strict):
    asset_id: str = Field(min_length=1, max_length=150)
    version_id: str = Field(min_length=1, max_length=150)
    contract: dict
    column_map: dict[str, str] = Field(default_factory=dict, max_length=256)
    source_units: dict[str, str] = Field(default_factory=dict, max_length=256)
    source_tax_basis: dict[str, str] = Field(default_factory=dict, max_length=256)
    entity_key_hint: str | None = None
    inference_target: str | None = Field(default=None,min_length=1,max_length=256)
    review_note: str = Field(min_length=4, max_length=800)


class StandardizationPublish(Strict):
    plan: StandardizationPlan
    preview_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    confirm: bool = False
    accept_warnings: bool = False


def initialize(service):
    with service.catalog._lock, service.catalog._db() as db:
        db.execute('''CREATE TABLE IF NOT EXISTS df_standardization_runs(
            project_id TEXT NOT NULL, run_id TEXT NOT NULL, import_id TEXT NOT NULL,
            source_asset_id TEXT NOT NULL, source_version_id TEXT NOT NULL,
            document TEXT NOT NULL, document_sha256 TEXT NOT NULL,
            output_asset_id TEXT, output_version_id TEXT,
            semantic_sha256 TEXT, status TEXT NOT NULL,
            PRIMARY KEY(project_id,run_id), UNIQUE(project_id,import_id))''')
        db.execute('''CREATE INDEX IF NOT EXISTS idx_df_standard_output
            ON df_standardization_runs(project_id,output_asset_id,output_version_id)''')


def _units():
    root = Path(__file__).resolve().parents[1] / 'enterprise_contract' / 'dictionary'
    return {x['unit']: x for x in json.loads((root/'core_units.v1_2.json').read_text(encoding='utf-8'))['units']}


def _factor(source, target, units):
    if source not in units or target not in units or target.startswith('row:'):
        raise FoundationError('Unknown or row-dependent unit: review a fixed unit contract')
    if source == target:
        return Fraction(1)
    a,b=units[source],units[target]
    if (a['dimension'] != b['dimension'] or a['base_unit'] != b['base_unit']
            or a['factor'] is None or b['factor'] is None
            or a['dimension'] not in ('mass','time')):
        raise FoundationError('No approved multiplicative conversion for '+source+' -> '+target)
    return Fraction(Decimal(a['factor']))/Fraction(Decimal(b['factor']))


def _decimal(value, field, factor):
    # No grouping separator, NaN, infinity or implicit rounding.
    if not re.fullmatch(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]{1,3})?', value) or len(value)>100:
        raise ValueError('invalid numeric literal')
    with localcontext() as ctx:
        ctx.prec=160
        rational=Fraction(Decimal(value))*factor
        number=Decimal(rational.numerator)/Decimal(rational.denominator)
        if not number.is_finite() or abs(number.adjusted())>400:
            raise ValueError('invalid numeric magnitude')
        kind=field['type']
        if kind=='int64':
            if rational.denominator!=1 or not -(2**63)<=number<2**63:
                raise ValueError('int64 overflow or fractional value')
            return str(int(number))
        if kind=='decimal':
            precision,scale=field['precision'],field['scale']
            if precision>38 or scale>precision:
                raise ValueError('decimal exceeds DuckDB precision')
            quantized=number.quantize(Decimal(1).scaleb(-scale))
            if Fraction(quantized)!=rational or abs(quantized)>=Decimal(10)**(precision-scale):
                raise ValueError('decimal precision/scale exceeded; no implicit rounding')
            return format(quantized,'f')
        v=float(number)
        if not math.isfinite(v) or (number and v==0):
            raise ValueError('float64 overflow or underflow')
        return repr(v)


def _convert(raw, field, factor, tz):
    if raw is None:
        raise ValueError('missing CSV cell')
    if not raw.strip():
        if not field['nullable']:
            raise ValueError('required field is empty')
        return ''
    kind=field['type']
    if kind=='string':
        return raw  # preserve leading zeros, spelling and whitespace
    value=raw.strip()
    if kind in ('int64','decimal','float64'):
        return _decimal(value,field,factor)
    if kind=='timestamp':
        if not re.search(r'[T ]\d{2}:\d{2}',value):
            raise ValueError('timestamp must include time of day')
        return parse_time(value,tz,name=field['name']).isoformat()
    if kind=='date':
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',value):
            raise ValueError('date requires ISO YYYY-MM-DD')
        return date.fromisoformat(value).isoformat()
    if kind=='boolean':
        if value.lower() not in ('true','false','1','0'):
            raise ValueError('invalid boolean')
        return 'true' if value.lower() in ('true','1') else 'false'
    raise ValueError('unsupported CSV encoding')


def _safe_regex(pattern):
    # The bundled SCDC patterns are single bounded character classes. Refuse
    # arbitrary regex with ambiguous repetitions/backtracking.
    if not re.fullmatch(r'\[[A-Za-z0-9_\-]+\]\{[1-9][0-9]?\}',pattern or ''):
        raise FoundationError('Unsupported regex pattern; use bounded character class')
    return re.compile(pattern)


def _native_schema(contract):
    types={'string':'VARCHAR','timestamp':'TIMESTAMPTZ','date':'DATE',
           'boolean':'BOOLEAN','int64':'BIGINT','float64':'DOUBLE'}
    return {f['name']: (f"DECIMAL({f['precision']},{f['scale']})" if f['type']=='decimal'
                         else types[f['type']]) for f in contract['fields']}


def _prepare(service,pid,plan,output,*,progress=None):
    if progress:progress("verifying",0)
    source=service._source(pid,plan.asset_id,plan.version_id)
    contract=plan.contract
    if len(json_text(contract))>200_000:
        raise FoundationError('Contract exceeds 200 KB')
    errors=validate_json(contract,'contract')
    if errors:
        raise FoundationError('; '.join(errors[:10]))
    if contract.get('schema_version')!='scdc-1.2' or contract.get('status')!='active':
        raise FoundationError('Provide an externally approved active SCDC 1.2 contract; templates are drafts')
    if 'forecasting' not in contract['usage_policy']['allowed_purposes']:
        raise FoundationError('This contract does not permit forecasting')
    fields=contract['fields'];names=[f['name'] for f in fields]
    if contract['security'].get('contains_personal_data') or contract['security']['classification']=='restricted' or any(f.get('privacy_transform') not in (None,'none') for f in fields):
        raise FoundationError('Personal/restricted data or privacy transformations require a separately verified privacy adapter')
    if len(names)>256 or any(not n or len(n)>256 or n=='__tp_rowid' for n in names):
        raise FoundationError('Contract exceeds native BI field limits')
    if len({n.casefold() for n in names})!=len(names):
        raise FoundationError('Case-insensitive field name collision')
    if any(f['type'] not in ('string','int64','float64','decimal','timestamp','date','boolean') for f in fields):
        raise FoundationError('Composite CSV encodings are not supported by this standardizer')
    if any(f['type']=='decimal' and f['precision']>38 for f in fields):
        raise FoundationError('Decimal precision exceeds native BI limit of 38')
    # Review both the original mapping and the target semantic contract.
    proposal=inspect_enterprise_contract(contract,asset_id=plan.asset_id,version_id=plan.version_id,
        source_columns=source['columns'],source_sha256=source['manifest']['data_sha256'],
        entity_key_hint=plan.entity_key_hint,column_map=plan.column_map)
    if proposal['issues']:
        raise FoundationError('; '.join(proposal['issues'][:15]))
    mapping=proposal['field_mapping']
    # Every source column is accounted for; no implicit omission or synthesis.
    canonical=inspect_enterprise_contract(contract,asset_id=plan.asset_id,version_id=plan.version_id,
        source_columns=names,source_sha256=source['manifest']['data_sha256'],
        entity_key_hint=plan.entity_key_hint,column_map={n:n for n in names})
    if canonical['issues'] or not canonical['semantic_proposal']:
        raise FoundationError('; '.join(canonical['issues']) or 'Unsupported semantic shape')
    sem=canonical['semantic_proposal']
    sem['fields']=[dict(f,status='confirmed') for f in sem['fields']]
    sem['review_note']=plan.review_note
    sem['confirmed']=True
    # Validate before writing data. Specialized graph/scenario adapters remain blocked.
    semantic=AssetSemantic.model_validate(sem)
    optional_clocks=set()
    if plan.inference_target is not None:
        from .temporal import inference_outcome_clocks
        optional_clocks=inference_outcome_clocks(semantic,plan.inference_target)
        target=next((f for f in fields if f['name']==plan.inference_target),None)
        # This is a restricted use of the SAME approved contract. Never edit
        # the contract or waive its not_null, temporal_order or other rules.
        if not target or target['semantic_type']!='label' or not target['nullable']:
            raise FoundationError('Inference-only standardization requires an explicitly nullable approved label field')
        if any(not next(f for f in fields if f['name']==n)['nullable'] for n in optional_clocks):
            raise FoundationError('Inference-only exclusive outcome clocks must be nullable in the approved contract')
    units=_units();factors={};expected_units={f['name'] for f in fields if f.get('unit')}
    if set(plan.source_units)!=expected_units:
        raise FoundationError('Explicit source units required for every contracted unit field, and no others')
    expected_tax={f['name']:f['tax_basis'] for f in fields if f['semantic_type']=='currency'}
    if plan.source_tax_basis!=expected_tax:
        raise FoundationError('Monetary field tax bases must be explicitly confirmed and identical to the contract')
    for f in fields:
        factors[f['name']]=_factor(plan.source_units[f['name']],f['unit'],units) if f.get('unit') else Fraction(1)
    rules=contract['quality_rules'];seen={};patterns={}
    for rule in rules:
        kind=rule['type'];rid=rule['rule_id']
        if kind=='unique':seen[rid]=None
        elif kind=='regex':patterns[rid]=_safe_regex(rule.get('pattern'))
        elif kind=='temporal_order' and len(rule['fields'])<2:
            raise FoundationError('Temporal order requires at least two fields')
        elif kind not in ('not_null','accepted_values','range','temporal_order','immutable_source','max_length','regex'):
            raise FoundationError('Unsupported quality rule requires a separate verified adapter: '+kind)
    if source['manifest']['row_count']>MAX_ROWS:
        raise FoundationError('Standardization exceeds 1,000,000-row audited limit; no partial scan is accepted')
    expected=source['manifest']['data_sha256']
    if hash_file(source['path'])!=expected:
        raise FoundationError('Source signature mismatch')
    counters=Counter();examples={};counts=Counter();tz=contract['temporal'].get('timezone')
    def fail(key,row):
        counters[key]+=1
        if len(examples.setdefault(key,[]))<10:examples[key].append(row)
    clock_columns={sem[k] for k in ('event_time','known_at','consumer_received_at','revision_known_at','issued_at','valid_from','label_mature_at') if sem.get(k)}
    clock_columns.update(f['available_at_column'] for f in sem['fields'] if f.get('available_at_column'))
    checked=0;no_label_rows=0
    with audit_indices(source['manifest']['row_count'], directory=output.parent) as index, source['path'].open(encoding='utf-8-sig',newline='') as inp,output.open('w',encoding='utf-8',newline='') as out:
        primary=index('primary')
        seen={rid:index('rule:'+rid) for rid in seen}
        reader=csv.DictReader(inp)
        if reader.fieldnames!=source['columns']:
            raise FoundationError('Signed source header differs from manifest')
        csv.writer(out,quoting=csv.QUOTE_ALL).writerow(names)
        writer=csv.DictWriter(out,fieldnames=names)
        for checked,row in enumerate(reader,1):
            if progress and (checked==1 or checked%1000==0):progress("converting",checked-1)
            if checked>MAX_ROWS or checked>source['manifest']['row_count'] or None in row or any(v is None for v in row.values()):
                raise FoundationError('Malformed row or full scan limit exceeded at source row '+str(checked+1))
            record={};bad=False
            for f in fields:
                name=f['name']
                try:record[name]=_convert(row[mapping[name]],f,factors[name],tz)
                except (ValueError,InvalidOperation,OverflowError):
                    fail('field:'+name,checked+1);bad=True
            if bad:continue
            no_target=plan.inference_target is not None and not record[plan.inference_target].strip()
            if no_target:no_label_rows+=1
            for name in clock_columns:
                if not record[name] and not (no_target and name in optional_clocks):fail('clock:'+name,checked+1)
            if sem.get('consumer_received_at') and record[sem['consumer_received_at']] and record[sem['known_at']]:
                if parse_time(record[sem['consumer_received_at']],tz,name='received')<parse_time(record[sem['known_at']],tz,name='published'):
                    fail('consumer_before_publication',checked+1)
            if 'tax_basis' in record and expected_tax and any(record['tax_basis']!=basis for basis in expected_tax.values()):
                fail('tax_basis_mismatch',checked+1)
            for name in names:
                if record[name]!='':counts[name]+=1
            pk=tuple(record[x] for x in contract['keys']['primary_key'])
            if pk:
                if not primary.add_if_new(pk) or any(not x.strip() for x in pk):fail('primary_key',checked+1)
            if sem.get('entity_key') and not record[sem['entity_key']].strip():fail('entity_key',checked+1)
            if sem.get('valid_from') and record[sem['valid_from']] and record[sem['valid_to']]:
                if parse_time(record[sem['valid_to']],tz,name='valid_to')<=parse_time(record[sem['valid_from']],tz,name='valid_from'):
                    fail('validity_interval',checked+1)
            for r in rules:
                rid,kind=r['rule_id'],r['type'];vals=[record[n] for n in r['fields']];violation=False
                if kind=='not_null':violation=any(not v.strip() for v in vals)
                elif kind=='unique':
                    key=tuple(vals);violation=not seen[rid].add_if_new(key) or any(not v.strip() for v in vals)
                elif kind=='accepted_values':
                    allowed={str(v).lower() if isinstance(v,bool) else str(v) for v in r['allowed_values']}
                    violation=any(v not in allowed for v in vals if v!='')
                elif kind=='range':
                    try:
                        violation=any((r.get('min_value') is not None and Decimal(v)<Decimal(str(r['min_value']))) or
                            (r.get('max_value') is not None and Decimal(v)>Decimal(str(r['max_value']))) for v in vals if v!='')
                    except (InvalidOperation,ValueError):violation=True
                elif kind=='temporal_order':
                    try:
                        times=[parse_time(v,tz,name=rid) for v in vals];violation=any(a>b for a,b in zip(times,times[1:]))
                    except FoundationError:violation=True
                elif kind=='regex':violation=any(not patterns[rid].fullmatch(v) for v in vals if v!='')
                elif kind=='max_length':violation=any(len(v)>r['max_length'] for v in vals)
                if violation:fail('rule:'+rid,checked+1)
            writer.writerow(record)
    if progress:progress("quality",checked)
    if checked!=source['manifest']['row_count'] or not checked or hash_file(source['path'])!=expected:
        raise FoundationError('Source row count or signature changed during full audit')
    # A failed row was never published. Warnings can be explicitly accepted;
    # threshold-bearing rules are conservatively zero-tolerance pending semantics.
    if plan.inference_target is not None and not no_label_rows:
        fail('inference_requires_missing_target',1)
    severity={'rule:'+r['rule_id']:r['severity'] for r in rules}
    findings=[{'rule':k,'severity':severity.get(k,'block'),'affected_rows':v,'source_csv_rows':examples[k]}
              for k,v in sorted(counters.items())]
    blocked=any(f['severity']=='block' for f in findings)
    output_sha=None if blocked else hash_file(output)
    doc={'schema_version':VERSION,'project_id':pid,'plan':plan.model_dump(mode='json'),
         'source_asset_id':plan.asset_id,'source_version_id':plan.version_id,
         'contract_id':contract['contract_id'],'contract_version':contract['contract_version'],
         'contract_sha256':proposal['enterprise_contract_sha256'],'standards_profile_sha256':standards_profile_sha256(),
         'engine_sha256':engine_signature(), 'source_sha256':expected,'output_sha256':output_sha,'row_count':checked,'columns':names,
         'field_mapping':mapping,'source_units':plan.source_units,'target_units':{f['name']:f['unit'] for f in fields if f.get('unit')},
         'native_schema':_native_schema(contract),'semantic_proposal':sem,
         'scope':'inference_only' if plan.inference_target is not None else 'standard',
         'inference_target':plan.inference_target,'no_label_rows':no_label_rows,
         'optional_outcome_clocks':sorted(optional_clocks),
         'quality':{'scope':'all_rows','checked_rows':checked,'status':'blocked' if blocked else 'warning' if findings else 'passed',
                    'findings':findings,'executed_rules':[r['rule_id'] for r in rules],
                    'nonempty_counts':dict(counts),'threshold_policy':'zero_tolerance','relationship_checks':'not_executed'}}
    return doc


def _public(doc):
    return {k:v for k,v in doc.items() if k not in ('plan','semantic_proposal','native_schema')}


def preview(service,pid,plan,*,progress=None):
    with tempfile.TemporaryDirectory(prefix='tp-standard-') as folder:
        doc=_prepare(service,pid,plan,Path(folder)/'data.csv',progress=progress)
    return {**_public(doc),'preview_sha256':content_sha(doc),'status':doc['quality']['status'],'writes_performed':0}


def _record(service,pid,run_id):
    service.catalog.get(pid)
    with service.catalog._db() as db:
        row=db.execute('SELECT * FROM df_standardization_runs WHERE project_id=? AND run_id=?',(pid,run_id)).fetchone()
    if not row:raise KeyError('Standardization run not found')
    doc=json.loads(row['document'])
    if content_sha(doc)!=row['document_sha256'] or row['document_sha256']!=run_id:
        raise FoundationError('Standardization receipt signature mismatch')
    return dict(row),doc


def output_run(service,pid,asset_id,version_id):
    with service.catalog._db() as db:
        row=db.execute('SELECT run_id FROM df_standardization_runs WHERE project_id=? AND output_asset_id=? AND output_version_id=?',
                       (pid,asset_id,version_id)).fetchone()
        if row is None and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='unified_assets'").fetchone():
            row=db.execute('''SELECT r.run_id FROM df_standardization_runs r JOIN unified_assets a
                ON a.project_id=r.project_id AND a.import_id=r.import_id
                WHERE a.project_id=? AND a.asset_id=?''',(pid,asset_id)).fetchone()
    return row['run_id'] if row else None


def verify_binding(service,pid,sem,run_id):
    row,doc=_record(service,pid,run_id)
    if row['output_asset_id']!=sem.asset_id or row['output_version_id']!=sem.version_id or row['status'] not in ('materialized','published'):
        raise FoundationError('Standardization binding does not refer to this materialized asset')
    expected=dict(doc['semantic_proposal'],asset_id=sem.asset_id,version_id=sem.version_id)
    if content_sha(sem)!=content_sha(AssetSemantic.model_validate(expected)):
        raise FoundationError('Semantic revision differs from approved standardization receipt')
    source=service._source(pid,sem.asset_id,sem.version_id)
    if source['manifest']['data_sha256']!=doc['output_sha256']:
        raise FoundationError('Standardized output hash differs from receipt')
    original=service._source(pid,doc['source_asset_id'],doc['source_version_id'])
    if original['manifest']['data_sha256']!=doc['source_sha256']:
        raise FoundationError('Original source hash differs from receipt')
    return doc


def publish(service,pid,request,*,progress=None):
    service.catalog.writable(pid)
    if getattr(service.catalog,'security',None) is not None:
        from timepilot.enterprise_security import CURRENT_PRINCIPAL, SecurityError
        principal=CURRENT_PRINCIPAL.get()
        if principal is None:raise SecurityError('需要登录后发布标准化资产')
        service.catalog.security.allowed_project(principal,pid,required='editor')
    if not request.confirm:raise FoundationError('Explicit human confirmation required')
    plan=request.plan
    with tempfile.TemporaryDirectory(prefix='tp-standard-') as folder:
        output=Path(folder)/'data.csv';doc=_prepare(service,pid,plan,output,progress=progress)
        run_id=content_sha(doc)
        if run_id!=request.preview_sha256:
            raise FoundationError('Preview changed; run full audit again')
        if doc['quality']['status']=='blocked' or (doc['quality']['status']=='warning' and not request.accept_warnings):
            raise FoundationError('Quality gate blocked; correct issues or explicitly accept warnings')
        import_id=str(uuid5(NAMESPACE_URL,'timepilot-standardization:'+pid+':'+run_id))
        if not getattr(service.platform,'native',None):
            raise FoundationError('Native BI publication dependency unavailable')
        from timepilot.project_publication import ProjectPublication
        from timepilot.generic_assets import PublishGeneral
        if progress:progress("publishing",doc["row_count"])
        with catalog_startup_lock(service.root/('standard-'+run_id+'.lock'),timeout_seconds=300):
            with service.catalog._lock,service.catalog._db() as db:
                db.execute('''INSERT OR IGNORE INTO df_standardization_runs
                    (project_id,run_id,import_id,source_asset_id,source_version_id,document,document_sha256,status)
                    VALUES(?,?,?,?,?,?,?,'prepared')''',(pid,run_id,import_id,plan.asset_id,plan.version_id,json_text(doc),run_id))
            saved,_=_record(service,pid,run_id)
            if saved['status']=='published':
                service.semantic(pid,saved['output_asset_id'],saved['output_version_id'],saved['semantic_sha256'])
                return get_run(service,pid,run_id)
            imports=service.catalog.imports
            if (imports.root/import_id/'manifest.json').is_file():
                manifest=imports.manifest(import_id)
            else:
                with output.open('rb') as f:manifest=imports.ingest(f,'standardized.csv',import_id=import_id)
            if manifest['source_sha256']!=doc['output_sha256']:
                raise FoundationError('Generated import differs from signed output')
            candidates=[c for c in manifest['candidates'] if c['columns']==doc['columns'] and c.get('header_row')==1]
            if len(candidates)!=1:
                raise FoundationError('Generated CSV was not recognized as exactly one complete canonical table')
            cid=candidates[0]['candidate_id'];service.catalog.attach_import(pid,import_id)
            pub=ProjectPublication(service.catalog,service.platform.native,platform=service.platform,generic=service.platform.generic)
            name=(plan.contract['name']+' [标准化]')[:100]
            spec=PublishGeneral(name=name,confirm=True)
            meta=pub.generic.publish(import_id,cid,spec)
            if meta['data_sha256']!=doc['output_sha256'] or meta['row_count']!=doc['row_count']:
                raise FoundationError('Generic publisher changed canonical data; refuse BI registration')
            result=pub.publish(pid,import_id,cid,spec,standardization_run_id=run_id)
            if result['status']!='ready':
                raise FoundationError('Standard data prepared, native BI not ready; retry same preview')
            version=meta['version_id']
            aid=str(uuid5(NAMESPACE_URL,'timepilot-asset:'+pid+':'+import_id+':'+cid))
            with service.catalog._lock,service.catalog._db() as db:
                db.execute('''UPDATE df_standardization_runs SET output_asset_id=?,output_version_id=?,status='materialized'
                    WHERE project_id=? AND run_id=?''',(aid,version,pid,run_id))
            if progress:progress("signing",doc["row_count"])
            sem=AssetSemantic.model_validate(dict(doc['semantic_proposal'],asset_id=aid,version_id=version))
            signed=service.register_semantic(pid,sem,standardization_run_id=run_id,inference_target=plan.inference_target)
            with service.catalog._lock,service.catalog._db() as db:
                db.execute('''UPDATE df_standardization_runs SET semantic_sha256=?,status='published'
                    WHERE project_id=? AND run_id=?''',(signed['semantic_sha256'],pid,run_id))
            return get_run(service,pid,run_id)


def get_run(service,pid,run_id):
    row,doc=_record(service,pid,run_id)
    # Reads also verify ownership and immutable content of both visible assets.
    raw=service._source(pid,row['source_asset_id'],row['source_version_id'])
    if raw['manifest']['data_sha256']!=doc['source_sha256']:
        raise FoundationError('Original source hash differs from receipt')
    if row['output_asset_id']:
        src=service._source(pid,row['output_asset_id'],row['output_version_id'])
        if src['manifest']['data_sha256']!=doc['output_sha256']:
            raise FoundationError('Standardized output hash differs from receipt')
    return {**_public(doc),'run_id':run_id,'status':row['status'],'asset_id':row['output_asset_id'],
            'version_id':row['output_version_id'],'semantic_sha256':row['semantic_sha256']}


def list_runs(service,pid,asset_id,version_id):
    service._source(pid,asset_id,version_id)
    with service.catalog._db() as db:
        rows=db.execute('''SELECT run_id FROM df_standardization_runs WHERE project_id=? AND
            ((source_asset_id=? AND source_version_id=?) OR (output_asset_id=? AND output_version_id=?)) ORDER BY rowid DESC LIMIT 100''',
            (pid,asset_id,version_id,asset_id,version_id)).fetchall()
    return {'items':[get_run(service,pid,r['run_id']) for r in rows]}


def published_rows(service,pid,run_id,limit=50,offset=0):
    from .entity_mappings import actor
    actor(service,pid)
    if not 1<=limit<=200 or not 0<=offset<=MAX_ROWS:raise FoundationError('Standard data preview limit 1..200; offset 0..1000000')
    receipt=get_run(service,pid,run_id)
    if receipt['status']!='published':raise FoundationError('Standardization must be published first')
    service.semantic(pid,receipt['asset_id'],receipt['version_id'],receipt['semantic_sha256'])
    src=service._source(pid,receipt['asset_id'],receipt['version_id']);rows=[]
    with src['path'].open(encoding='utf-8-sig',newline='') as stream:
        reader=csv.DictReader(stream)
        if reader.fieldnames!=receipt['columns']:raise FoundationError('Standard asset header mismatch')
        for i,row in enumerate(reader):
            if i<offset:continue
            if i>=offset+limit:break
            if None in row or any(v is None for v in row.values()):raise FoundationError('Malformed standard CSV')
            rows.append(row)
    if hash_file(src['path'])!=receipt['output_sha256']:raise FoundationError('Standard asset changed during preview')
    return {'run_id':run_id,'data_sha256':receipt['output_sha256'],'columns':receipt['columns'],
            'total':receipt['row_count'],'offset':offset,'limit':limit,'rows':rows,'encoding':'exact_csv_text'}


def export_archive(service,pid,run_id):
    import io,hashlib,zipfile
    from .entity_mappings import actor
    actor(service,pid)
    receipt=get_run(service,pid,run_id)
    if receipt['status']!='published':raise FoundationError('Standardization must be published first')
    _,src,sem_doc=service.semantic(pid,receipt['asset_id'],receipt['version_id'],receipt['semantic_sha256'])
    _,document=_record(service,pid,run_id)
    # Bounded inline download; read at most cap+1 to reject growing files.
    cap=64*1024*1024
    with src['path'].open('rb') as f:raw=f.read(cap+1)
    if len(raw)>cap:raise FoundationError('Standard CSV exceeds 64 MiB inline export limit; partition or use a managed offline export')
    if hashlib.sha256(raw).hexdigest()!=receipt['output_sha256']:raise FoundationError('Standard data changed during export')
    buffer=io.BytesIO()
    with zipfile.ZipFile(buffer,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=5) as archive:
        archive.writestr('data.csv',raw)
        archive.writestr('receipt.json',json_text({'run_id':run_id,'document':document,'published_asset_id':receipt['asset_id'],
             'published_version_id':receipt['version_id'],'semantic_sha256':receipt['semantic_sha256'],'semantic_document':sem_doc})+'\n')
        archive.writestr('README.txt','Exact canonical CSV; verify SHA256 against receipt.json. Import identifier and decimal columns as text to preserve precision and leading zeros. Do not execute spreadsheet formulas from untrusted data. The receipt includes business contract and review evidence; distribute only to authorized recipients. Exported files are not automatically trusted if re-uploaded.\n')
    return buffer.getvalue()
