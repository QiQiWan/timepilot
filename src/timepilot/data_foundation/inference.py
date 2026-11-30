"""Non-authoritative multidimensional shape/field suggestions from real CSV samples."""
from __future__ import annotations

import csv
import re
from collections import Counter
from pathlib import Path

from timepilot.data_schema import summarize_schema

TIME = re.compile(r'(?:time|date|时间|日期|时刻|timestamp)', re.I)
EVENT = re.compile(r'(?:event|repair|maintenance|fault|failure|故障|维修|事件|停机|告警)', re.I)
EDGE_SRC = re.compile(r'^(?:src|source|from|upstream|上游|源节点|起点)(?:_id)?$', re.I)
EDGE_DST = re.compile(r'^(?:dst|dest|destination|target_node|to|downstream|下游|终点)(?:_id)?$', re.I)
EXTERNAL = re.compile(r'(?:holiday|weather|price_index|外生|节假日|天气|促销|政策|市场价)',re.I)
LABEL = re.compile(r'(?:label|outcome|defect|quality_result|target_y|标签|质量判定|不良结果)',re.I)
ENTITY = re.compile(r'(?:device|machine|equipment|sensor|sku|item|store|vehicle|batch|设备|产线|车型|批次|工单)',re.I)


def propose_shape(columns: list[str], fields: list[dict]) -> dict:
    """Multiple possible shapes, never a forced data class or Y/X assignment."""
    names={c.lower() for c in columns}
    timers=[f['name'] for f in fields if f['suggested_role']=='time' or TIME.search(f['name'])]
    ids=[f['name'] for f in fields if f['suggested_role']=='identifier']
    ev=[c for c in columns if EVENT.search(c)]
    es=[c for c in columns if ENTITY.search(c) and any(x in c.lower() for x in ('id','编号','编码','号'))]
    src=[c for c in columns if EDGE_SRC.match(c)]
    dst=[c for c in columns if EDGE_DST.match(c)]
    proposals=[{'shape':'table','confidence':'high','evidence':['有可分析的行列结构']}]
    if src and dst:
        proposals.append({'shape':'edge','confidence':'review', 'evidence':['同时存在源节点和目标节点候选']})
    if timers:
        proposals.append({'shape':'panel' if es else 'series', 'confidence':'review',
                          'evidence':['存在时间轴候选'+('与实体标识候选' if es else '')]})
    if ev and timers:
        proposals.append({'shape':'event','confidence':'review','evidence':['事件语义和时间字段共同出现']})
    if any(EXTERNAL.search(c) for c in columns):
        proposals.append({'shape':'external','confidence':'review','evidence':['出现外部影响因素字段名']})
    if any(LABEL.search(c) for c in columns):
        proposals.append({'shape':'label','confidence':'review','evidence':['存在结果/标签候选字段名']})
    if ids and not timers and len(columns)>1:
        proposals.append({'shape':'entity','confidence':'low','evidence':['可能有实体标识；唯一性尚未审计']})
    return {'proposals':proposals,'review_required':True,'time_candidates':timers[:12],
            'entity_candidates':(es or ids)[:12], 'source':'header_and_sample_only'}


def preview_csv(path: Path, *, max_rows: int = 200) -> dict:
    with path.open(newline='',encoding='utf-8-sig') as f:
        reader=csv.DictReader(f)
        columns=list(reader.fieldnames or [])
        if not columns or len(set(columns))!=len(columns):
            raise ValueError('Cannot infer fields from empty or duplicated CSV headers')
        samples=[]
        for index,row in enumerate(reader):
            if index>=max_rows:break
            samples.append([row.get(c) for c in columns])
    fields=summarize_schema(columns,samples,header_row=1)
    return {'fields':fields,'shapes':propose_shape(columns,fields),
            'sampled_rows':len(samples),'scope':'sample_only','raw_columns':columns}
