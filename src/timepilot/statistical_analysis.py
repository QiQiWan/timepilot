"""Explicit, bounded statistical diagnostics. No automatic feature selection.

Tests are conditional on analyst-specified sampling assumptions. This module
never treats skewness as proof of a heavy tail or a p-value as model gain.
"""
from __future__ import annotations

from collections import Counter
from decimal import Decimal, InvalidOperation
import math
import warnings
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

VERSION = 'tp-statistics-1.0'
MAX_TEST_ROWS = 100000
MAX_TESTS = 12
MAX_CATEGORIES = 50

# One executable catalogue, also used by the browser, API and documentation.
def _method(title, design, inputs, hypothesis, assumptions, minimum):
    return dict(title=title, design=design, inputs=inputs, null_hypothesis=hypothesis,
                assumptions=assumptions, minimum=minimum, status='implemented',
                scope='exploratory_asset_inference_not_feature_selection')

METHODS = {
    'shapiro_wilk': _method('Shapiro–Wilk 正态性', 'iid_rows', ['numeric'], '总体服从正态分布', '独立连续观测；3–5000 个有效样本；测量值不能为常量', '3–5000'),
    'dagostino_k2': _method('D’Agostino–Pearson 正态性', 'iid_rows', ['numeric'], '总体服从正态分布', '独立连续观测；大样本近似；严重离散时不适用', '20'),
    'jarque_bera': _method('Jarque–Bera 正态性', 'iid_rows', ['numeric'], '总体偏度与超额峰度符合正态分布', '独立连续观测；渐近卡方近似，至少2000个有效样本；不能检出全部非正态形态', '2000'),
    'chi_square_gof': _method('卡方拟合优度', 'iid_rows', ['category', 'expected'], '类别概率等于预先指定的概率', '独立类别观测；固定互斥类别；概率不得从本次样本估计；每类期望频数≥5', '每类期望≥5'),
    'chi_square_independence': _method('卡方独立性', 'iid_rows', ['category', 'other_category'], '两个类别变量相互独立', '独立行；两字段构成列联表；全部期望频数≥5；不做 Yates 修正', '每格期望≥5'),
    'fisher_exact': _method('Fisher 精确检验', 'iid_rows', ['category', 'other_category'], '2×2 列联表的总体优势比为1', '独立行；两个字段各恰有两个类别；固定边际条件下双侧检验', '2×2'),
    'one_sample_t': _method('单样本 t 检验', 'iid_rows', ['numeric', 'reference'], '总体均值等于预先指定参考值', '独立数值观测；正态总体或足够大样本；参考值与字段同单位且预先指定', '3'),
    'welch_t': _method('Welch 两独立样本 t 检验', 'independent_groups', ['numeric', 'group', 'group_values'], '两个总体均值相等', '组内和组间独立；正态总体或足够大样本；允许方差不等；同一数值字段', '每组3'),
    'paired_t': _method('配对 t 检验', 'paired_rows', ['numeric', 'other_numeric'], '配对差值的总体均值为0', '同一行是真实配对，配对之间独立；差值近似正态或样本足够大；两个字段同单位', '3对'),
    'mann_whitney_u': _method('Mann–Whitney U 检验', 'independent_groups', ['numeric', 'group', 'group_values'], '两个总体分布相同', '组内与组间独立；有序数值；双侧渐近检验（含并列秩修正）；不能一般地解释为中位数检验', '每组10'),
    'wilcoxon_signed_rank': _method('Wilcoxon 配对符号秩检验', 'paired_rows', ['numeric', 'other_numeric'], '配对差值分布关于0对称', '真实配对且配对之间独立；差值近似对称；剔除零差值，近似 p 值；字段同单位', '20个非零差值'),
    'levene': _method('Brown–Forsythe 方差齐性检验', 'independent_groups', ['numeric', 'group', 'group_values'], '两个总体方差相等', '独立组；以中位数为中心的 Levene 检验；不把结果自动用作选择 t 检验的依据', '每组5'),
    'anova_oneway': _method('单因素方差分析', 'independent_groups', ['numeric', 'group'], '所有总体均值相等', '独立组；组内残差正态且方差齐；3–20组；显著不指出哪一组不同', '每组5'),
    'kruskal_wallis': _method('Kruskal–Wallis 检验', 'independent_groups', ['numeric', 'group'], '各组总体分布相同', '独立组；有序数值；3–20组，每组≥5；秩检验的渐近 p 值', '每组5'),
    'ks_two_sample': _method('双样本 Kolmogorov–Smirnov 检验', 'independent_groups', ['numeric', 'group', 'group_values'], '两个连续总体的分布函数相同', '独立连续样本；本实现拒绝合并样本的并列值；渐近或精确双侧检验', '每组10'),
    'pearson_r': _method('Pearson 相关检验', 'paired_rows', ['numeric', 'other_numeric'], '总体线性相关系数为0', '真实配对、行间独立；经典 p 值假设二元正态；非因果推断', '4对'),
    'spearman_rho': _method('Spearman 秩相关检验', 'paired_rows', ['numeric', 'other_numeric'], '总体秩相关系数为0', '真实配对、行间独立；采用 SciPy 渐近 p 值，至少500对；非因果推断', '500对'),
    'pareto_tail_fit': _method('固定阈值 Pareto 右尾拟合检验', 'iid_rows', ['numeric', 'threshold'], '预先指定阈值以上的条件连续分布服从 Pareto I 型', '独立连续观测；阈值大于0并在看本次样本前确定；50–10000个无并列尾部样本；参数自助法重估指数', '尾部50–10000'),
}


def suggest_analysis(profile, metadata):
    """Read-only type/shape hints, never a test result or feature selection.

    Data-dependent hints on a full asset belong to exploration, not a final
    test set. A confirmatory hypothesis must be fixed using independent data.
    """
    hints=[]
    def add(method,reason):hints.append({'method':method,'title':METHODS[method]['title'],'reason':reason})
    shape=profile['shape'];n=profile.get('numeric_count') or 0
    if metadata['technical']:return hints
    if metadata['category_allowed'] and (profile.get('lexical_distinct_count') or 0)>=2 and (profile.get('lexical_distinct_count') or 0)<=MAX_CATEGORIES:
        add('chi_square_gof','如已有外部预设类别比例，可以检验分布差异；不自动采用均匀比例。')
        add('chi_square_independence','如另有业务类别字段，可检查类别关联；小期望频数需换用适当方法。')
    if metadata['numeric_allowed'] and shape in ('numeric_distribution','sparse_numeric') and profile.get('statistics') and not profile.get('invalid_numeric_count'):
        if 3<=n<=5000:add('shapiro_wilk','如确为独立连续样本，可进行正态性诊断。')
        if n>=20:add('dagostino_k2','如确为独立连续样本，可核实偏度与峰度的联合偏离。')
        if n>=2000:add('jarque_bera','大样本可补充矩检验；不能覆盖全部非正态形态。')
        if (profile.get('distribution_details') or {}).get('tail') and n>=50:
            add('pareto_tail_fit','若已有独立依据确定正阈值，可检验其以上的条件尾部；集中度本身不能证明长尾。')
    return hints


class StatisticalTest(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    method: Literal[tuple(METHODS)]
    column: str = Field(min_length=1, max_length=256)
    other_column: str | None = Field(default=None, max_length=256)
    group_a: str | None = Field(default=None, max_length=512)
    group_b: str | None = Field(default=None, max_length=512)
    reference_mean: float | None = None
    expected_probabilities: dict[str, float] | None = Field(default=None, max_length=MAX_CATEGORIES)
    threshold: float | None = None
    design: Literal['iid_rows', 'paired_rows', 'independent_groups']
    design_confirmed: bool
    design_note: str = Field(min_length=8, max_length=800)
    @model_validator(mode='after')
    def check(self):
        method = METHODS[self.method]
        if not self.design_confirmed or len(self.design_note.strip())<8 or self.design != method['design']:
            raise ValueError('Confirm the required sampling design and record the basis before inference')
        inputs = method['inputs']
        other = any(x in inputs for x in ('other_numeric','other_category','group'))
        if other != bool(self.other_column) or self.other_column == self.column:
            raise ValueError('Select distinct columns matching the test inputs')
        pair = 'group_values' in inputs
        if pair != (self.group_a is not None and self.group_b is not None) or (not pair and (self.group_a is not None or self.group_b is not None)):
            raise ValueError('Provide exactly two explicit group values for this test')
        if pair and (not self.group_a.strip() or not self.group_b.strip() or self.group_a == self.group_b):
            raise ValueError('Group values must be distinct and nonempty')
        for token, value in [('reference',self.reference_mean),('expected',self.expected_probabilities),('threshold',self.threshold)]:
            if (token in inputs) != (value is not None):
                raise ValueError('Test parameters must exactly match the selected method')
        if self.threshold is not None and not 1e-100 <= self.threshold <= 1e100:
            raise ValueError('Tail threshold must be positive and in supported numeric range')
        if self.reference_mean is not None and abs(self.reference_mean)>1e100:
            raise ValueError('Reference value exceeds supported numerical range')
        if self.expected_probabilities is not None:
            p=self.expected_probabilities
            if not 2<=len(p)<=MAX_CATEGORIES or any(not k.strip() or len(k)>512 or not 0<v<1 for k,v in p.items()) or not math.isclose(sum(p.values()),1,abs_tol=1e-10,rel_tol=0):
                raise ValueError('Supply explicit positive category probabilities summing to 1')
        return self


class StatisticalRequest(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    tests: list[StatisticalTest] = Field(min_length=1,max_length=MAX_TESTS)
    semantic_sha256: str | None = Field(default=None,pattern=r'^[a-f0-9]{64}$')
    alpha: float = Field(default=.05,gt=0,lt=1)
    @model_validator(mode='after')
    def no_duplicate(self):
        # A family is submitted together; the backend always applies Holm.
        keys=[(t.method,t.column,t.other_column,t.group_a,t.group_b,t.reference_mean,t.threshold,
               tuple(sorted((t.expected_probabilities or {}).items()))) for t in self.tests]
        if len(set(keys))!=len(keys): raise ValueError('Duplicate statistical hypotheses')
        return self


class NotApplicable(ValueError):
    pass


def _missing(v):
    return v is None or not str(v).strip()


def _numbers(values):
    exact=[]; floats=[]
    for v in values:
        try:
            d=Decimal(str(v).strip()); f=float(d)
            if not d.is_finite() or not math.isfinite(f) or abs(f)>1e100 or (d!=0 and abs(f)<1e-100):
                raise ValueError('numeric range')
        except (InvalidOperation,ValueError,OverflowError):
            raise NotApplicable('无效数值或超出数值范围；请先复核数据，不静默丢弃') from None
        exact.append(d);floats.append(f)
    if len(set(exact)) != len(set(floats)):
        raise NotApplicable('浮点精度会合并不同的原始数值')
    return np.asarray(floats,dtype=float)


def _require(condition, message):
    if not condition: raise NotApplicable(message)


def _vary(x):
    # A near-constant signal can yield misleading numerical statistics.
    if len(x)<2: return False
    return np.ptp(x)>max(abs(x).max()*1e-13,0.)


def _categories(values):
    counts=Counter(str(v) for v in values)
    _require(2<=len(counts)<=MAX_CATEGORIES,'类别数需在2–50之间；标识符不宜作为类别变量')
    _require(all(len(k)<=512 for k in counts),'类别文本过长；请先定义业务类别')
    return counts


def _mean(x):return float(np.mean(x))


def _t_effect(res, effect):
    ci=res.confidence_interval(confidence_level=.95)
    return {'effect':{'name':'mean_difference','value':float(effect),'confidence_interval_95':[float(ci.low),float(ci.high)]},'degrees_of_freedom':float(res.df), 'ci_scope':'unadjusted_95_percent'}


def _pareto(x, threshold):
    tail=x[x>=threshold]; n=len(tail)
    _require(50<=n<=10000,'固定阈值以上需有50–10000个观测')
    _require(len(np.unique(tail))==n,'连续 Pareto 检验不适用于有并列值的离散/舍入尾部')
    z=np.sort(np.log(tail)-math.log(threshold))
    _require(z.mean()>0 and _vary(z) and len(np.unique(z))==n,'尾部无足够变异或对数精度不足')
    def distance(v):
        v=np.sort(v); avg=float(v.mean())
        fitted=-np.expm1(-v/avg)
        i=np.arange(1,len(v)+1)/len(v)
        return float(max(np.max(i-fitted),np.max(fitted-(i-1/len(v)))))
    observed=distance(z); rng=np.random.default_rng(20261126); reps=399
    greater=sum(distance(rng.exponential(1.,size=n))>=observed for _ in range(reps))
    p=(greater+1)/(reps+1)
    return observed,p,{'tail_count':n,'tail_fraction':n/len(x),'threshold':threshold,
        'survival_exponent':1/_mean(z),'pdf_exponent':1+1/_mean(z),'bootstrap_replicates':reps,
        'bootstrap_seed':20261126,'p_value_resolution':1/(reps+1),
        'interpretation':'仅检验固定阈值以上的连续 Pareto 条件模型；未拒绝不能证明长尾、幂律或优于对数正态。阈值事后选择会使检验失效。'}


def run_test(test: StatisticalTest, values: dict[str,list], metadata: dict[str,dict]):
    """All missingness exclusions are explicit; no imputation or fitted selection."""
    from scipy import stats
    from scipy import __version__ as scipy_version
    m=test.method; method=METHODS[m]; a=values[test.column]; b=values[test.other_column] if test.other_column else None
    # Complete cases within explicitly selected groups. A row with missing
    # grouping key is excluded; rows in other groups are separately accounted.
    n_total=len(a); other_groups=missing=0; aa=[];bb=[]
    for i,av in enumerate(a):
        bv=b[i] if b is not None else None
        if 'group_values' in method['inputs'] and not _missing(bv) and str(bv) not in (test.group_a,test.group_b):
            other_groups+=1;continue
        if _missing(av) or (b is not None and _missing(bv)):
            missing+=1;continue
        aa.append(av)
        if b is not None:bb.append(bv)
    base={'method':m,'title':method['title'],'request':test.model_dump(mode='json'),
          'null_hypothesis':method['null_hypothesis'],'assumptions':method['assumptions'],
          'sampling_design_status':'user_attested_not_proven','n_total':n_total,'n_used':len(aa),
          'excluded_missing':missing,'excluded_other_groups':other_groups,'scipy_version':scipy_version,
          'missing_policy':'complete_case_no_imputation','scope':'exploratory_not_model_gain',
          'field_metadata':{k:metadata[k] for k in (test.column,test.other_column) if k is not None}}
    try:
        _require(n_total<=MAX_TEST_ROWS and len(aa)>=2,'有效样本不足或超过统计预算')
        roles=method['inputs']; numeric='numeric' in roles
        for col,kind in ((test.column,'numeric' if numeric else 'category'),(test.other_column,'numeric' if 'other_numeric' in roles else 'category')):
            if col is None:continue
            meta=metadata[col]
            _require(not meta.get('technical'),f'{col} 是技术标识或时间证据，不适用本检验')
            _require(not meta.get('reviewed') or meta.get('role')!='unknown',f'{col} 已登记但业务语义未明确')
            if kind=='numeric':
                _require(meta.get('numeric_allowed'),f'{col} 未识别为适用的数值测量字段')
            else:
                _require(meta.get('category_allowed'),f'{col} 未识别为适用的类别字段')
        x=_numbers(aa) if numeric else None
        y=_numbers(bb) if 'other_numeric' in roles else None
        if m in ('paired_t','wilcoxon_signed_rank'):
            u=metadata[test.column].get('unit'); v=metadata[test.other_column].get('unit')
            _require((u is not None and u==v) or (u is None and v is None and not metadata[test.column].get('reviewed') and not metadata[test.other_column].get('reviewed')),
                     '配对差值需要一致且明确的单位；未审核原始字段需在设计说明中确认单位')
        details={}
        if 'group' in roles:
            counts=_categories(bb); order=[test.group_a,test.group_b] if 'group_values' in roles else sorted(counts)
            _require(all(k in counts for k in order),'所选组无有效数据')
            labels=np.asarray(bb,dtype=object)
            g=[x[labels==k] for k in order]
            details['groups']=[{'value':k,'n':len(v),'mean':_mean(v),'median':float(np.median(v)), 'std_sample':float(v.std(ddof=1)) if len(v)>1 else None} for k,v in zip(order,g)]
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            if m in ('shapiro_wilk','dagostino_k2','jarque_bera'):
                low,high={'shapiro_wilk':(3,5000),'dagostino_k2':(20,MAX_TEST_ROWS),'jarque_bera':(2000,MAX_TEST_ROWS)}[m]
                _require(low<=len(x)<=high and _vary(x) and len(np.unique(x))>=min(13,len(x)), '连续非恒定样本数/基数不满足该正态性检验条件')
                res={'shapiro_wilk':stats.shapiro,'dagostino_k2':stats.normaltest,'jarque_bera':stats.jarque_bera}[m](x)
            elif m=='chi_square_gof':
                counts=Counter(str(v) for v in aa);p=test.expected_probabilities
                _require(set(counts)<=set(p),'实际类别未包含在预设概率中')
                keys=sorted(p); obs=[counts.get(k,0) for k in keys]; exp=[len(aa)*p[k] for k in keys]
                _require(min(exp)>=5,'至少一个期望频数小于5；需预先合并业务类别或采用合适的精确方法')
                res=stats.chisquare(obs,exp);details.update(categories=keys,observed=obs,expected=exp,degrees_of_freedom=len(keys)-1)
            elif m in ('chi_square_independence','fisher_exact'):
                ca,cb=_categories(aa),_categories(bb); ka,kb=sorted(ca),sorted(cb)
                _require(len(ka)*len(kb)<=400,'列联表最多400格')
                tab=np.zeros((len(ka),len(kb)),dtype=int);ia={k:i for i,k in enumerate(ka)};ib={k:i for i,k in enumerate(kb)}
                for av,bv in zip(aa,bb):tab[ia[str(av)],ib[str(bv)]]+=1
                details.update(row_categories=ka,column_categories=kb,observed=tab.tolist())
                if m=='fisher_exact':
                    _require(tab.shape==(2,2),'Fisher 精确检验仅开放2×2列联表')
                    res=stats.fisher_exact(tab,alternative='two-sided');odds=float(res.statistic)
                    details['effect']={'name':'odds_ratio','value':odds if math.isfinite(odds) else None,'note':'零格导致无穷优势比' if not math.isfinite(odds) else ''}
                else:
                    res=stats.chi2_contingency(tab,correction=False)
                    _require(float(res.expected_freq.min())>=5,'至少一个期望频数小于5；2×2可使用 Fisher 精确检验')
                    details.update(expected=res.expected_freq.tolist(),degrees_of_freedom=int(res.dof),effect={'name':'cramers_v','value':math.sqrt(float(res.statistic)/(tab.sum()*min(tab.shape[0]-1,tab.shape[1]-1)))})
            elif m=='one_sample_t':
                _require(len(x)>=3 and _vary(x),'t 检验需至少3个非恒定观测')
                res=stats.ttest_1samp(x,test.reference_mean);details.update(_t_effect(res,_mean(x)-test.reference_mean))
            elif m=='welch_t':
                _require(min(map(len,g))>=3 and all(_vary(v) for v in g),'Welch 检验要求每组至少3个非恒定观测')
                res=stats.ttest_ind(*g,equal_var=False);details.update(_t_effect(res,_mean(g[0])-_mean(g[1])))
            elif m=='paired_t':
                _require(len(x)>=3 and _vary(x-y),'配对 t 检验需至少3对且差值非恒定')
                res=stats.ttest_rel(x,y);details.update(_t_effect(res,_mean(x-y)))
            elif m=='mann_whitney_u':
                _require(min(map(len,g))>=10 and _vary(x),'秩检验需要每组至少10个观测及非恒定合并样本')
                res=stats.mannwhitneyu(*g,alternative='two-sided',method='asymptotic')
                details['effect']={'name':'rank_biserial','value':float(2*res.statistic/(len(g[0])*len(g[1]))-1)}
            elif m=='wilcoxon_signed_rank':
                d=x-y;_require(np.count_nonzero(d)>=20,'配对秩检验需至少20个非零差值')
                res=stats.wilcoxon(d,zero_method='wilcox',alternative='two-sided',method='approx');details['nonzero_pairs']=int(np.count_nonzero(d))
            elif m=='levene':
                _require(min(map(len,g))>=5 and all(_vary(v) for v in g),'方差检验需每组至少5个非恒定观测')
                res=stats.levene(*g,center='median')
            elif m in ('anova_oneway','kruskal_wallis'):
                _require(3<=len(g)<=20 and min(map(len,g))>=5 and all(_vary(v) for v in g),'需3–20组，每组至少5个非恒定观测')
                res=stats.f_oneway(*g) if m=='anova_oneway' else stats.kruskal(*g)
            elif m=='ks_two_sample':
                _require(min(map(len,g))>=10 and len(np.unique(x))==len(x),'连续双样本 KS 需每组至少10个观测且无合并并列值')
                res=stats.ks_2samp(*g,alternative='two-sided',method='auto');details['effect']={'name':'cdf_max_distance','value':float(res.statistic)}
            elif m in ('pearson_r','spearman_rho'):
                _require(len(x)>=(4 if m=='pearson_r' else 500) and _vary(x) and _vary(y),'相关检验样本不足或字段恒定')
                res=stats.pearsonr(x,y) if m=='pearson_r' else stats.spearmanr(x,y)
                details['effect']={'name':m,'value':float(res.statistic)}
                if m=='pearson_r':
                    ci=res.confidence_interval(.95);details['effect']['confidence_interval_95']=[float(ci.low),float(ci.high)];details['ci_scope']='unadjusted_95_percent'
            elif m=='pareto_tail_fit':
                statistic,pvalue,tail=_pareto(x,test.threshold);details.update(tail);res=(statistic,pvalue)
            else:raise NotApplicable('未实现的检验')
        _require(not caught,'统计计算产生数值或适用性警告：'+str(caught[0].message)[:250] if caught else '')
        statistic,pvalue=float(res[0]),float(res[1]);_require(math.isfinite(pvalue) and 0<=pvalue<=1,'未得到有效的 p 值')
        _require(math.isfinite(statistic) or m=='fisher_exact','未得到有效统计量')
        return {**base,'status':'computed','statistic':statistic if math.isfinite(statistic) else None,'p_value':pvalue,**details}
    except NotApplicable as exc:
        return {**base,'status':'not_applicable','reason':str(exc),'statistic':None,'p_value':None}


def adjust_family(results, alpha):
    # Holm controls FWER under arbitrary dependence, when individual p values
    # are valid. Inapplicable tests count toward planned family size (p=1).
    valid=sorted((r['p_value'],i) for i,r in enumerate(results) if r['status']=='computed')
    prev=0.; m=len(results)
    for rank,(p,i) in enumerate(valid):
        prev=max(prev,min(1.,(m-rank)*p));r=results[i];r['p_holm']=prev;r['reject_null']=prev<=alpha
        r['decision']='reject_null_under_assumptions' if r['reject_null'] else 'insufficient_evidence_to_reject'
    return results
