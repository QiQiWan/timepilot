"""Read-only distribution evidence; observed shape is not a business role.

Population moments, linear empirical quartiles and Tukey fences are descriptive.
Binary, categorical, technical and degenerate distributions never receive a
continuous-distribution outlier diagnosis. No row removal or model selection.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from decimal import Decimal, InvalidOperation

import numpy as np
from timepilot.statistical_features import population_shape

PROFILE_VERSION = 'tp-distribution-1.1'
NON_MEASURE = {'identifier','time','category','status','event','text','geospatial','vector','technical'}
NUMERIC = {'number','integer','float','decimal','boolean','duration'}

TECHNICAL_ROLES = NON_MEASURE | {'label','boolean','datetime','entity_key','record_id','order_index','event_time','available_at','ingested_at','prediction_time','batch_key','regime','flag','id','target'}

def low_cardinality(count, distinct):
    return distinct <= 2 or (distinct <= 12 and distinct <= count / 2)

def tukey_reason(*, role, count, distinct, invalid, iqr):
    if role in TECHNICAL_ROLES: return 'not_continuous_measurement'
    if low_cardinality(count,distinct): return 'constant_or_discrete_distribution'
    if count < 4 or invalid: return 'insufficient_or_invalid_numeric_data'
    if iqr is None or not math.isfinite(iqr): return 'unsupported_numeric_range'
    if iqr <= 0: return 'zero_iqr'
    return None



def _finite(value):
    return float(value) if math.isfinite(float(value)) else None


def _frequency_summary(counts, *, max_display=20):
    # Full counts, bounded presentation; singleton share is descriptive only.
    n=sum(counts.values())
    if not n or any(len(str(v))>256 for v in counts):return None
    ranked=sorted(counts.items(),key=lambda item:(-item[1],str(item[0])))
    shown=ranked[:max_display]; rest=n-sum(c for _,c in shown)
    return {'distinct':len(counts),'n':n,'top_values':[{'value':str(v),'count':c,'rate':c/n} for v,c in shown],
            'other_count':rest,'other_distinct':max(0,len(counts)-len(shown)),
            'singleton_categories':sum(c==1 for c in counts.values()),
            'rare_category_count_le_5':sum(c<=5 for c in counts.values()),
            'rare_observation_share_le_5':sum(c for c in counts.values() if c<=5)/n,
            'largest_category_share':ranked[0][1]/n,
            'entropy_bits':-sum((c/n)*math.log2(c/n) for c in counts.values()),
            'interpretation':'Descriptive category concentration; rare categories are not errors.'}


def _distribution_details(a, scale, distinct, *, discrete):
    # Calculations are performed on scaled values to avoid overflow. No fitted
    # distribution is asserted; top fractions have a documented ceil(n*p) rule.
    n=len(a)
    probs=[.01,.05,.25,.5,.75,.90,.95,.99]
    quantiles={f'p{int(p*100):02}':_finite(float(v)*scale) for p,v in zip(probs,np.quantile(a,probs,method='linear'))}
    result={'quantiles':quantiles,'tail':None,'histogram':None}
    if not discrete and distinct>1:
        bins=min(40,max(5,int(math.ceil(math.sqrt(n)))))
        edges=np.linspace(float(a.min()),float(a.max()),bins+1)
        raw_edges=[_finite(float(e)*scale) for e in edges]
        if all(v is not None for v in raw_edges) and all(x<y for x,y in zip(raw_edges,raw_edges[1:])) and np.all(np.diff(edges)>0):
            counts,_=np.histogram(a,bins=edges)
            result['histogram']={'edges':raw_edges,'counts':counts.tolist(),'method':'equal_width_bounded','n':n}
        # Tail concentration is meaningful for nonnegative measurements only.
        # It is not a hypothesis test for long-tail distributions.
        if float(a.min())>=0 and float(a.sum())>0:
            ordered=np.sort(a);den=float(ordered.sum()); k1=max(1,math.ceil(n*.01));k5=max(1,math.ceil(n*.05));median=float(np.median(a))
            result['tail']={'top_1pct_count':k1,'top_1pct_sum_share':float(ordered[-k1:].sum()/den),
                'top_5pct_count':k5,'top_5pct_sum_share':float(ordered[-k5:].sum()/den),
                'p99_to_median_ratio':_finite(float(np.quantile(a,.99))/median) if median>0 else None,
                'positive_count':int(np.count_nonzero(a>0)),
                'interpretation':'Descriptive right-tail concentration, not evidence of a Pareto or heavy-tailed model.'}
    return result


def profile_values(values, *, role='unknown', physical_type='unknown', reviewed=False):
    """Exact counts; float64 statistics (no inferred one-hot/label/business meaning)."""
    missing = invalid = 0
    texts = Counter()
    numbers = []
    leading_zero = False
    for value in values:
        if value is None or not str(value).strip():
            missing += 1
            continue
        text = str(value)
        texts[text] += 1
        leading_zero |= bool(re.fullmatch(r'0\d+', text))
        try:
            n = Decimal({'true':'1','false':'0'}.get(text.strip().lower(),text.strip()) if physical_type=='boolean' else text.strip())
            f = float(n)
            if not n.is_finite() or not math.isfinite(f) or (n != 0 and f == 0):
                raise ValueError()
        except (InvalidOperation, ValueError, OverflowError):
            invalid += 1
        else:
            numbers.append(n)
    total = len(values)
    nonmissing = total - missing
    declared_numeric = physical_type in NUMERIC
    numeric_like = bool(nonmissing and len(numbers) == nonmissing)
    # Do not treat lexical codes such as 001 and 0001 as the same measurement.
    technical = role in NON_MEASURE or (leading_zero and not reviewed)
    numeric = (declared_numeric or (numeric_like and (not reviewed or physical_type=='unknown'))) and not technical
    base = {'profile_version': PROFILE_VERSION, 'rows': total, 'missing': missing,
            'missing_rate': missing/total if total else None, 'nonmissing': nonmissing,
            'semantic_role':role,'physical_type':physical_type,'semantic_reviewed':reviewed,
            'lexical_distinct_count':len(texts),'numeric_count':len(numbers) if numeric else None,
            'invalid_numeric_count':invalid if numeric else None,
            'shape':'empty','diagnostics':[], 'statistics':None,
            'tukey':{'status':'not_applicable','reason':'not_continuous_measurement'},
            'actions':'review_only_no_automatic_cleaning','frequency':None,'distribution_details':None}
    flags=base['diagnostics']
    def flag(code, **details): flags.append({'code':code,**details})
    if missing: flag('missing_values',count=missing)
    elif total: flag('no_missing_values')
    if not nonmissing:
        flag('empty_field'); return base
    # Preserve lexical business labels (including SCDC string labels) as labels,
    # while still identifying their exact 0/1 frequency. No continuous moments.
    if set(texts)=={'0','1'} and role in {'label','category','status','boolean','flag','target'} and (technical or not numeric):
        base.update(shape='binary_01',binary_counts={'0':texts['0'],'1':texts['1']},
                    zero_count=texts['0'],zero_rate=texts['0']/nonmissing,count_basis='nonmissing_lexical_binary')
        flag('binary_01',zeros=texts['0'],ones=texts['1'])
        if min(texts.values())/nonmissing<.15:flag('rare_binary_value',minority_rate=min(texts.values())/nonmissing)
        if texts['0']/nonmissing>=.8:flag('high_zero_fraction',rate=texts['0']/nonmissing)
        base['tukey']={'status':'not_applicable','reason':'constant_or_discrete_distribution'}
        base['frequency']=_frequency_summary(texts)
        return base
    if technical:
        base['shape'] = 'identity_or_time' if role in ('identifier','technical','time') or leading_zero else 'categorical_or_text'
        if role in ('category','status','event','label','boolean') and base['shape']!='identity_or_time':base['frequency']=_frequency_summary(texts)
        if leading_zero and not reviewed: flag('possible_zero_padded_code')
        if len(texts)==1: flag('constant_field')
        return base
    if not numeric:
        base['shape']='categorical_or_text' if len(texts)>1 else 'constant'
        if role in ('category','status','event','label','boolean') or (not reviewed and len(texts)<=50):base['frequency']=_frequency_summary(texts)
        if len(texts)==1: flag('constant_field')
        return base
    if invalid: flag('invalid_numeric',count=invalid)
    if not numbers:
        base['shape']='invalid_numeric'; return base
    counts=Counter(numbers); n=len(numbers); distinct=len(counts); zeros=counts.get(Decimal(0),0)
    binary = distinct==2 and set(counts)=={Decimal(0),Decimal(1)}
    zero_fraction=zeros/n
    discrete=low_cardinality(n,distinct) or (reviewed and role in ('boolean','label'))
    base.update(numeric_distinct_count=distinct,zero_count=zeros,zero_rate=zero_fraction,
                shape=('constant' if distinct==1 else 'binary_01' if binary else
                       'two_valued' if distinct==2 else 'discrete_numeric' if discrete else
                       'sparse_numeric' if zero_fraction>=.8 else 'numeric_distribution'))
    if distinct==1: flag('constant_field')
    if binary:
        base['binary_counts']={'0':zeros,'1':counts[Decimal(1)]}
        flag('binary_01',zeros=zeros,ones=counts[Decimal(1)])
        if min(base['binary_counts'].values())/n<.15: flag('rare_binary_value',minority_rate=min(base['binary_counts'].values())/n)
    elif distinct==2: flag('two_distinct_values')
    elif discrete: flag('discrete_numeric')
    if zero_fraction>=.8 and distinct>1: flag('high_zero_fraction',rate=zero_fraction)
    # For exact decimal counts but insufficient float precision, suppress
    # numerical summaries rather than report a spurious constant or binary.
    arr=np.asarray([float(x) for x in numbers],dtype=np.float64)
    if len(set(float(x) for x in counts)) != distinct:
        flag('float_precision_loss'); return base
    scale=float(np.max(np.abs(arr))) or 1.0
    a=arr/scale
    if len(np.unique(a)) != distinct:
        flag('float_precision_loss'); return base
    mean=float(a.mean()); std=float(a.std(ddof=0)); q1,median,q3=map(float,np.quantile(a,[.25,.5,.75],method='linear'))
    stats={'min':float(arr.min()),'max':float(arr.max()),'mean':_finite(mean*scale),
           'std_population':_finite(std*scale),'median':_finite(median*scale),
           'q1':_finite(q1*scale),'q3':_finite(q3*scale),'iqr':_finite((q3-q1)*scale),
           'standard_error_iid':_finite(float(a.std(ddof=1))*scale/math.sqrt(n)) if n>1 else None,
           'skewness_population':None,'excess_kurtosis_population':None}
    base['statistics']=stats
    if discrete:base['frequency']=_frequency_summary(counts)
    base['distribution_details']=_distribution_details(a,scale,distinct,discrete=discrete or role in TECHNICAL_ROLES)
    if distinct>1 and std>0:
        skew,kurt=population_shape(a)
        if skew is not None:stats['skewness_population']=_finite(skew)
        if kurt is not None:stats['excess_kurtosis_population']=_finite(kurt)
    if n<20 and not discrete: flag('small_numeric_sample',count=n)
    reason=tukey_reason(role=role,count=n,distinct=distinct,invalid=invalid,iqr=stats['iqr'])
    if reason:
        base['tukey']={'status':'not_applicable','reason':reason}
        if reason=='zero_iqr': flag('zero_iqr')
        return base
    if stats['skewness_population'] is not None and abs(stats['skewness_population'])>1:
        flag('right_skew' if stats['skewness_population']>0 else 'left_skew')
    if stats['excess_kurtosis_population'] is not None and stats['excess_kurtosis_population']>3:
        flag('high_excess_kurtosis')
    iqr=q3-q1
    # Count-like integer observations can have valid extremes; use review flags only.
    lo=q1-1.5*iqr; hi=q3+1.5*iqr
    lower,upper=_finite(lo*scale),_finite(hi*scale)
    if lower is None or upper is None:
        base['tukey']={'status':'not_applicable','reason':'unsupported_numeric_range'}
        return base
    outside=int(np.count_nonzero((a<lo)|(a>hi)))
    base['tukey']={'status':'computed','lower':lower,'upper':upper,
                   'candidate_count':outside,'candidate_rate':outside/n,
                   'interpretation':'statistical_candidates_not_quality_errors'}
    if outside: flag('tukey_candidates',count=outside)
    return base
