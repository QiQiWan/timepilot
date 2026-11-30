"""Shared full-column reader for signed descriptive and statistical evidence."""
from __future__ import annotations

import csv
import hashlib
import io
import re
from pydantic import Field
from timepilot.distribution_profile import PROFILE_VERSION, profile_values
from timepilot.data_schema import infer_field, TIME_NAME
from timepilot.statistical_analysis import suggest_analysis
from .contracts import Strict, FoundationError, content_sha
from .temporal import evidence_columns


class DistributionRequest(Strict):
    columns: list[str] = Field(min_length=1,max_length=12)
    semantic_sha256: str | None = Field(default=None,pattern=r'^[a-f0-9]{64}$')


def read_columns(service,pid,aid,vid,columns,semantic_sha256,*,max_rows=300000,max_cells=1200000,max_bytes=128*1024*1024,resolve_reviewed=False):
    source=service._source(pid,aid,vid)
    expected=source['version']['data_sha256']
    rows_expected=int(source['manifest']['row_count'])
    if len(set(source['columns']))!=len(source['columns']):raise FoundationError('Signed source contains duplicate column names')
    if not columns or len(set(columns))!=len(columns) or set(columns)-set(source['columns']):
        raise FoundationError('Choose unique source columns from this asset version')
    if rows_expected>max_rows or rows_expected*len(columns)>max_cells or source['path'].stat().st_size>max_bytes:
        raise FoundationError(f'Full analysis budget: {max_rows} rows, {max_cells} selected cells and {max_bytes//(1024*1024)} MiB source; select fewer columns or publish a partition')
    sem=None;digest=semantic_sha256
    from .standardization import output_run,get_run
    own=output_run(service,pid,aid,vid)
    if own:
        run=get_run(service,pid,own)
        if run['status']!='published': raise FoundationError('Standard asset is not published')
        if digest and digest!=run['semantic_sha256']: raise FoundationError('Standard asset semantic signature differs')
        digest=run['semantic_sha256']
    elif resolve_reviewed and not digest:
        # A known reviewed temporal source must not be analysed as anonymous IID
        # data merely by omitting its signature. Ambiguous versions need review.
        with service.catalog._db() as db:
            revisions=db.execute('SELECT semantic_sha256 FROM df_asset_semantics WHERE project_id=? AND asset_id=? AND version_id=?',(pid,aid,vid)).fetchall()
        if len(revisions)>1:raise FoundationError('Multiple semantic revisions: select an explicit reviewed semantic signature')
        if revisions:digest=revisions[0]['semantic_sha256']
    if digest:sem,_,_=service.semantic(pid,aid,vid,digest)
    # Hash the bytes actually analysed, not a second read after the calculation.
    with source['path'].open('rb') as stream:
        raw=stream.read(max_bytes+1)
    if len(raw)>max_bytes or hashlib.sha256(raw).hexdigest()!=expected:
        raise FoundationError('Source bytes changed or exceed analysis budget')
    try: text=raw.decode('utf-8-sig')
    except UnicodeDecodeError as exc:raise FoundationError('Signed CSV must use UTF-8') from exc
    del raw
    values={c:[] for c in columns}
    with io.StringIO(text,newline='') as stream:
        reader=csv.reader(stream)
        header=next(reader,None)
        if header!=source['columns']:raise FoundationError('Source column order mismatch')
        positions=[header.index(c) for c in columns];count=0
        for row in reader:
            count+=1
            if count>rows_expected or len(row)!=len(header):raise FoundationError('Source row structure or count mismatch')
            for col,pos in zip(columns,positions):values[col].append(row[pos])
    if count!=rows_expected:raise FoundationError('Source row count changed during full analysis')
    return source,sem,digest,values,count


def field_metadata(col,items,sem):
    if sem:
        field=next(f for f in sem.fields if f.source_column==col)
        reviewed=field.status=='confirmed';role=field.semantic_type if reviewed else 'unknown'
        if col in evidence_columns(sem):role='technical'
        physical=field.physical_type;unit=field.unit
    else:
        infer=infer_field(col,items[:200],source_header_row=1)
        role={'measure':'measurement','flag':'boolean'}.get(infer['suggested_role'],infer['suggested_role'])
        physical=infer['physical_type'];unit=None;reviewed=False
    technical=role in ('identifier','time','technical','geospatial','vector') or physical in ('datetime','date','binary','list','struct')
    if not reviewed and any(re.fullmatch(r'0\d+',str(x)) for x in items):technical=True
    distinct=set()
    # Low-cardinality raw numeric codes may be investigated as explicit categories;
    # never change an already reviewed measurement into a category.
    if not reviewed:
        for x in items:
            if x is not None and str(x).strip():distinct.add(str(x))
            if len(distinct)>50:break
    numeric=physical in ('number','float','integer','decimal','duration') and role in ('measurement','currency','percentage')
    categorical=role in ('category','status','boolean','label','event') or (not reviewed and 1<=len(distinct)<=50)
    if sem and not reviewed:numeric=categorical=False
    return {'role':role,'physical_type':physical,'unit':unit,'reviewed':reviewed,'technical':technical,
            'numeric_allowed':numeric and not technical,'category_allowed':categorical and not technical}


def asset_distribution(service,pid,aid,vid,request):
    # Ordinary data assets must not silently lose a unique reviewed semantic
    # revision. Multiple revisions remain descriptive until explicitly selected.
    digest=request.semantic_sha256; ambiguous=False
    if not digest:
        service.catalog.get(pid)
        with service.catalog._db() as db:
            revisions=db.execute('SELECT semantic_sha256 FROM df_asset_semantics WHERE project_id=? AND asset_id=? AND version_id=? LIMIT 2',(pid,aid,vid)).fetchall()
        if len(revisions)==1:digest=revisions[0]['semantic_sha256']
        elif len(revisions)>1:ambiguous=True
    # Standard publication always supplies its one bound semantic, regardless
    # of generic review ambiguity. read_columns validates the actual binding.
    source,sem,digest,values,count=read_columns(service,pid,aid,vid,request.columns,digest)
    if sem:ambiguous=False
    dependent=bool(sem and (set(sem.shapes)&{'series','panel','event','edge','external','hierarchy','media_ref'} or sem.event_time or sem.record_mode in ('forecast','planned','scenario') or (sem.entity_key and list(sem.primary_key)!=[sem.entity_key])))
    suspected=bool(not sem and any(TIME_NAME.search(c) for c in source['columns']))
    scope='reviewed_dependent' if dependent else 'ambiguous_semantics' if ambiguous else 'unreviewed_time_structure' if suspected else 'independence_unverified'
    fields=[]
    for col,items in values.items():
        meta=field_metadata(col,items,sem)
        profile=profile_values(items,role=meta['role'],physical_type=meta['physical_type'],reviewed=meta['reviewed'])
        if dependent or ambiguous or suspected:
            hints=[]
            if profile.get('statistics'):
                profile['statistics']['standard_error_iid']=None
            if sem and bool(set(sem.shapes)&{'series','panel'}) and sem.event_time and meta['numeric_allowed']:
                hints.append({'method':'temporal_analysis','title':'时序统计分析','reason':'请按已审核实体、实际观测与获知时间，确认等间隔或自然月周期后进行 ACF、周期及平稳性诊断。'})
        else:hints=suggest_analysis(profile,meta)
        fields.append({'name':col,'unit':meta['unit'],**profile,'analysis_hints':hints})
    out={'schema_version':PROFILE_VERSION,'asset_id':aid,'version_id':vid,'source_sha256':source['version']['data_sha256'],
         'semantic_sha256':digest,'scope':'full_selected_columns','rows_scanned':count,
         'selected_columns':request.columns,'fields':fields,'requires_review':True,'inference_scope':scope,
         'notice':'Descriptive evidence; no automatic business role, cleaning, approval or model gain.'}
    out['profile_sha256']=content_sha(out)
    return out
