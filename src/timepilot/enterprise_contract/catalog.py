"""Bundled read-only SCDC v1.2 template registry and safe deterministic matching.

The catalog is public draft metadata only. Recommendations are unapproved
business hypotheses; the model pipeline never consumes them automatically.
"""
from __future__ import annotations
import json
import re
from pathlib import Path
from functools import lru_cache

ROOT=Path(__file__).resolve().parent
_TEMPLATE_ID=re.compile(r'^[a-z][a-z0-9_]{1,80}$')
# Convenience suggestions only. Mapping always needs explicit human confirmation.
ALIASES={
    'material_id':('material_code','part_no','part_number','mat_id','sku'),
    'supplier_id':('vendor_id','vendor_code','supplier_code'),
    'product_id':('model_id','product_code','sku'),
    'equipment_id':('device_id','machine_id'),
    'plant_id':('factory_id','site_id'),
    'warehouse_id':('storehouse_id','wh_id'),
    'quantity':('qty','order_qty','actual_qty'),
    'unit_price':('price','price_per_unit','purchase_price'),
    'published_at':('publish_time','release_time','known_at'),
    'ingested_at':('receive_time','ingest_time'),
    'event_at':('event_time','occurred_at','timestamp'),
    'source_record_id':('record_id','row_id','uid'),
    'target_at':('forecast_target_at','target_time'),
    'issued_at':('issue_time','forecast_issued_at'),
    'snapshot_at':('snapshot_time','as_of_time'),
    'work_order_id':('wo_id','job_id'),
    'order_id':('po_id','purchase_order_id'),
    'line_no':('order_line','line_number'),
}


@lru_cache(maxsize=1)
def _entries():
    root=ROOT/'templates'
    items={}
    for path in sorted(root.glob('*.contract.json')):
        name=path.name.removesuffix('.contract.json')
        if not _TEMPLATE_ID.fullmatch(name):continue
        c=json.loads(path.read_text(encoding='utf-8'))
        if c.get('schema_version')!='scdc-1.2' or c.get('status')!='draft':
            raise ValueError('Bundled catalog may only contain unapproved SCDC v1.2 templates')
        if name in items:raise ValueError('Duplicate bundled template name')
        items[name]=c
    return items


def get_template(template_id):
    if not isinstance(template_id,str) or not _TEMPLATE_ID.fullmatch(template_id):
        raise KeyError('Invalid template ID')
    value=_entries().get(template_id)
    if value is None:raise KeyError('Unknown protocol template')
    # Never return mutable cached objects to callers.
    return json.loads(json.dumps(value,ensure_ascii=False))


def list_templates(*,domain=None,q=None,limit=100):
    if limit<1 or limit>100:raise ValueError('Template limit must be 1..100')
    query=(q or '').strip().casefold()
    result=[]
    for template_id,contract in _entries().items():
        if domain and contract['domain']!=domain:continue
        if query and not any(query in str(contract.get(k,'')).casefold() for k in
                             ('contract_id','name','description','domain','grain')):continue
        result.append({'template_id':template_id,'contract_id':contract['contract_id'],
                       'domain':contract['domain'],'kind':contract['record_kind'],
                       'name':contract['name'],'grain':contract['grain'],
                       'field_count':len(contract['fields']),'status':'draft'})
    return {'total':len(result),'items':result[:limit],'catalog_version':'scdc-1.2',
            'approval_state':'all_templates_unapproved','auto_confirm':False}


def recommend_templates(source_columns,*,domain=None,limit=8):
    if limit<1 or limit>20:raise ValueError('Recommendation limit must be 1..20')
    source={str(x).casefold():str(x) for x in source_columns}
    ranked=[]
    for template_id,contract in _entries().items():
        if domain and contract['domain']!=domain:continue
        matched={}; unmatched=[]
        for f in contract['fields']:
            name=f['name'];choices=[name,*ALIASES.get(name,())]
            chosen=next((source[alias] for alias in choices if alias in source),None)
            if chosen and chosen not in matched.values():matched[name]=chosen
            else:unmatched.append(name)
        distinctive=[f['name'] for f in contract['fields'] if f['name'] not in
                     {'source_record_id','source_system','published_at','ingested_at'}]
        distinctive_matches=sum(x in matched for x in distinctive)
        if distinctive_matches<1:continue
        quality=round(distinctive_matches/max(len(distinctive),1),4)
        missing_clocks=[x for x in ('published_at','ingested_at') if x not in matched]
        ranked.append({'template_id':template_id,'contract_id':contract['contract_id'],
                       'domain':contract['domain'],'name':contract['name'],'score':quality,
                       'matched_fields':matched,'unmatched_fields':unmatched,
                       'missing_clock_fields':missing_clocks,
                       'matched_distinctive_fields':distinctive_matches,
                       'human_review_required':True,'status':'suggested_draft'})
    ranked.sort(key=lambda x:(-x['matched_distinctive_fields'],-x['score'],x['template_id']))
    return {'catalog_version':'scdc-1.2','source_column_count':len(source_columns),
            'available_source_columns':sorted(source_columns),
            'items':ranked[:limit], 'recommendation_method':'field_name_and_reviewed_aliases_only',
            'auto_confirm':False,'note':'名称匹配仅用于候选排序；不代表业务语义、单位、主数据映射和时间可用性已经审核'}
