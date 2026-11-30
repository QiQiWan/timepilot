"""Signed, point-in-time temporal analysis over one reviewed actual series."""
from __future__ import annotations
from typing import Literal
from pydantic import Field, model_validator
from scipy import __version__ as scipy_version
from .contracts import Strict, FoundationError, CalendarHorizon, content_sha
from .distributions import read_columns
from .temporal import parse_time, feature_clock, evidence_columns
from .forecast_calendar import calendar_target
from timepilot.statistical_analysis import _numbers, NotApplicable
from timepilot.temporal_statistics import (VERSION, METHODS, MAX_POINTS, MAX_LAG, TemporalMethod, analyze_series, backend_version)


class TemporalAnalysisRequest(Strict):
    semantic_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    column: str = Field(min_length=1,max_length=256)
    entity_value: str | None = Field(default=None,max_length=512)
    as_of: str = Field(min_length=10,max_length=80)
    start_at: str | None = Field(default=None,max_length=80)
    cadence: Literal['fixed_seconds','month_start','month_end'] = 'fixed_seconds'
    step_seconds: int | None = Field(default=None,ge=1,le=31536000)
    methods: list[TemporalMethod] = Field(default_factory=lambda:['acf','pacf','periodogram'],min_length=1,max_length=len(METHODS))
    max_lag: int = Field(default=12,ge=1,le=MAX_LAG)
    regression: Literal['c','ct'] = 'c'
    seasonal_period: int | None = Field(default=None,ge=2,le=365)
    block_length: int = Field(default=8,ge=2,le=256)
    alpha: float = Field(default=.05,gt=0,lt=1)

    @model_validator(mode='after')
    def valid_request(self):
        if (self.cadence=='fixed_seconds')!=(self.step_seconds is not None):
            raise ValueError('固定周期需明确秒数；自然月周期不使用秒数')
        if len(set(self.methods))!=len(self.methods):raise ValueError('统计方法不得重复')
        if 'stl' in self.methods and self.seasonal_period is None:raise ValueError('STL 需明确季节周期')
        return self


def methods(service,pid):
    service.catalog.get(pid)
    try: version=backend_version()
    except ValueError: version=None
    return {'schema_version':VERSION,'methods':[{'id':k,**v} for k,v in METHODS.items()],
            'backend_available':version is not None,'statsmodels_version':version,'max_points':MAX_POINTS,'max_lag':MAX_LAG,'scope':'exploratory_only'}


def _eligible_semantic(sem):
    return (sem.confirmed and bool(set(sem.shapes)&{'series','panel'}) and not set(sem.shapes)&{'event','edge','external','hierarchy','media_ref'}
            and sem.record_mode in ('observed','actual') and sem.event_time and sem.availability=='known_time' and sem.time_zone)


def analyze(service,pid,aid,vid,request:TemporalAnalysisRequest,*,target_maturity=False):
    sem,_,_=service.semantic(pid,aid,vid,request.semantic_sha256)
    if not _eligible_semantic(sem):raise FoundationError('需要已审核的实际观测时序/面板数据、业务时间和获知时间；不支持预测/情景/事件流')
    if bool(sem.entity_key)!=(request.entity_value is not None and bool(request.entity_value.strip())):
        raise FoundationError('面板必须明确选择一个实体；单序列无需实体值')
    field=next((f for f in sem.fields if f.source_column==request.column),None)
    if field is None or field.status!='confirmed' or request.column in evidence_columns(sem) or field.physical_type not in ('number','float','integer','decimal','duration') or field.semantic_type not in ('measurement','currency','percentage','label'):
        raise FoundationError('请选择已审核的数值测量或数值标签字段，不能使用技术标识或时钟')
    label=field.semantic_type=='label' or bool(target_maturity and sem.label_mature_at)
    if (label and not sem.label_mature_at) or field.availability_role=='future_known' or (field.availability_role=='postfact' and not label):
        raise FoundationError('不支持未来已知、未明确成熟时间的标签或事后测量字段')
    cutoff=parse_time(request.as_of,sem.time_zone,name='as_of')
    start=parse_time(request.start_at,sem.time_zone,name='start_at') if request.start_at else None
    if start and start>cutoff:raise FoundationError('分析起点晚于截止时刻')
    columns=list(dict.fromkeys(c for c in [request.column,sem.event_time,sem.entity_key,sem.known_at,
            sem.consumer_received_at if sem.availability_clock=='consumer_visible' else None,sem.revision_known_at,
            field.available_at_column,sem.label_mature_at if label else None] if c))
    source,sem,digest,values,count=read_columns(service,pid,aid,vid,columns,request.semantic_sha256,
              max_rows=100000,max_cells=1200000,max_bytes=64*1024*1024,resolve_reviewed=True)
    rows=[];excluded={'other_entity':0,'outside_interval':0,'not_yet_visible':0,'immature_label':0}
    for i,items in enumerate(zip(*(values[c] for c in columns)),1):
        row=dict(zip(columns,items))
        if sem.entity_key and not str(row[sem.entity_key]).strip():raise FoundationError('实体字段包含缺失编码；先修正源数据')
        if sem.entity_key and row[sem.entity_key]!=request.entity_value:excluded['other_entity']+=1;continue
        event=parse_time(row[sem.event_time],sem.time_zone,name=f'row {i} event')
        if event>cutoff or (start and event<start):excluded['outside_interval']+=1;continue
        visible,reason,stamp=feature_clock(row,semantic=sem,column=request.column,decision=cutoff,row_id=f'row {i}',allow_historical_label=label)
        if label:
            mature=parse_time(row[sem.label_mature_at],sem.time_zone,name=f'row {i} maturity')
            if mature<event:raise FoundationError('标签成熟时间早于业务观测')
            if mature>cutoff or event>=cutoff:excluded['immature_label']+=1;continue
            stamp=max(t for t in (stamp,mature) if t is not None)
        if not visible:excluded['not_yet_visible']+=1;continue
        rows.append((event,row[request.column],i,max(t for t in (stamp,event) if t is not None)))
        if len(rows)>MAX_POINTS:raise FoundationError(f'单实体分析最多 {MAX_POINTS} 个可用观测；请选择明确起止区间')
    if len(rows)<8:raise FoundationError('所选实体及截止时间内不足8个可用观测')
    rows.sort(key=lambda r:r[0]);times=[r[0] for r in rows];gaps=[];duplicates=0
    for a,b in zip(times,times[1:]):
        if a==b:duplicates+=1;continue
        if request.cadence=='fixed_seconds':regular=(b-a).total_seconds()==request.step_seconds
        else:
            try:regular=calendar_target(a,sem.time_zone,CalendarHorizon(months=1,alignment=request.cadence))==b
            except FoundationError:regular=False
        if not regular and len(gaps)<20:gaps.append({'previous':a.isoformat(),'next':b.isoformat(),'elapsed_seconds':(b-a).total_seconds()})
    if duplicates or gaps:raise FoundationError(f'时间轴不满足明确的等间隔/自然月规则；重复时点 {duplicates}，间隔问题样例 {gaps[:3]}；不会自动聚合、插值或压缩时间')
    try: x=_numbers([r[1] for r in rows])
    except NotApplicable as exc:raise FoundationError(str(exc)) from exc
    result=analyze_series(x,request.methods,max_lag=request.max_lag,regression=request.regression,seasonal_period=request.seasonal_period,alpha=request.alpha,block_length=request.block_length)
    times_json=[t.isoformat() for t in times]
    used=[{'source_row':r[2],'event_at':r[0].isoformat(),'available_at':r[3].isoformat() if r[3] else None} for r in rows]
    out={'schema_version':VERSION,'asset_id':aid,'version_id':vid,'source_sha256':source['version']['data_sha256'],'semantic_sha256':digest,
         'scope':'exploratory_as_of_single_series_not_training_fold','target_maturity_required':target_maturity,'request':request.model_dump(mode='json'),
         'backend':{'statsmodels':backend_version(),'scipy':scipy_version},'unit':field.unit,'rows_scanned':count,'rows_used':len(rows),
         'excluded':excluded,'time_zone':sem.time_zone,'first_event_at':times_json[0],'last_event_at':times_json[-1],
         'time_axis':times_json,'source_rows':used,'series_sha256':content_sha({'rows':used,'values':x.tolist()}),
         'observed_values':x.tolist(),'results':result,'notice':'单实体、已获知观测的探索性统计。p 值为边际诊断，未经联合校正；STL 使用完整所选区间的双侧平滑，不得作为预测特征。没有自动选择滞后、差分或季节周期。'}
    out['analysis_sha256']=content_sha(out)
    return out
