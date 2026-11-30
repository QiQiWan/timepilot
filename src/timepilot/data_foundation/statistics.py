"""Project-scoped statistical evidence over the exact signed source bytes."""
from timepilot.statistical_analysis import (METHODS, VERSION, MAX_TEST_ROWS, StatisticalRequest, run_test, adjust_family)
from .contracts import content_sha, FoundationError
from .distributions import read_columns, field_metadata
from timepilot.data_schema import TIME_NAME
from .standardization import output_run, get_run


def methods(service,pid):
    service.catalog.get(pid)
    return {'schema_version':VERSION,'methods':[{'id':k,**v} for k,v in METHODS.items()],
            'max_tests':12,'max_rows':MAX_TEST_ROWS,'multiple_testing':'holm','scope':'exploratory_only'}


def context(service,pid,aid,vid):
    source=service._source(pid,aid,vid)
    own=output_run(service,pid,aid,vid)
    if own:
        run=get_run(service,pid,own)
        if run['status']!='published':raise FoundationError('Standard asset is not published')
        digests=[run['semantic_sha256']]
    else:
        with service.catalog._db() as db:
            rows=db.execute('SELECT semantic_sha256 FROM df_asset_semantics WHERE project_id=? AND asset_id=? AND version_id=? ORDER BY created_at DESC LIMIT 51',(pid,aid,vid)).fetchall()
        if len(rows)>50:raise FoundationError('Too many semantic revisions; select an explicit signature through the API')
        digests=[r['semantic_sha256'] for r in rows]
    # Validate stored identity using the same source hash and semantic service.
    revisions=[]
    for digest in digests:
        sem,_,_=service.semantic(pid,aid,vid,digest)
        revisions.append({'semantic_sha256':digest,'shapes':sem.shapes,'grain':sem.grain,'review_note':sem.review_note,'event_time':sem.event_time,'record_mode':sem.record_mode,'entity_key':sem.entity_key,'time_zone':sem.time_zone,'availability':sem.availability,'confirmed':sem.confirmed})
    return {'asset_id':aid,'version_id':vid,'source_sha256':source['version']['data_sha256'],'revisions':revisions,'standardized':bool(own)}


def analyze(service,pid,aid,vid,request:StatisticalRequest):
    columns=list(dict.fromkeys(c for t in request.tests for c in (t.column,t.other_column) if c is not None))
    source,sem,digest,values,count=read_columns(service,pid,aid,vid,columns,request.semantic_sha256,
        max_rows=MAX_TEST_ROWS,max_cells=1200000,max_bytes=64*1024*1024,resolve_reviewed=True)
    meta={col:field_metadata(col,items,sem) for col,items in values.items()}
    # Ordinary IID tests are not the right inferential model for a reviewed
    # temporal panel, event stream, graph, or correlated entity histories.
    if sem and (set(sem.shapes)&{'series','panel','event','edge','external','hierarchy','media_ref'} or sem.event_time or sem.record_mode in ('forecast','planned','scenario')):
        raise FoundationError('Reviewed time-dependent, graph, event or scenario data require a suitable sampling design; use descriptive diagnostics or publish an independently sampled analysis table')
    if sem and sem.entity_key and list(sem.primary_key) != [sem.entity_key]:
        raise FoundationError('Reviewed entity histories may contain repeated observations; use an independently sampled analysis table')
    warnings=[]
    if not sem:
        warnings.append('未登记业务语义；抽样识别的类型仅供参考，样本独立性、配对关系和单位由分析人员确认。')
        if any(TIME_NAME.search(c) for c in source['columns']):
            warnings.append('源表包含可能的时间字段；若存在自相关或重复测量，普通 p 值无效。')
    out={'schema_version':VERSION,'asset_id':aid,'version_id':vid,'source_sha256':source['version']['data_sha256'],
         'semantic_sha256':digest,'request':request.model_dump(mode='json'),'rows_scanned':count,'selected_columns':columns,
         'scope':'exploratory_signed_asset_not_training_fold','multiplicity':'holm','family_size':len(request.tests),
         'warnings':warnings,'notice':'仅在所声明抽样假设下解释；p 值不代表效应大小、因果、质量问题或预测收益。多次分开提交不构成同一校正族。',
         'results':adjust_family([run_test(t,values,meta) for t in request.tests],request.alpha)}
    out['analysis_sha256']=content_sha(out)
    return out
