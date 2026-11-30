"""Explicit future-and-domain holdout, and fixed-threshold binary evidence.

No new estimator, and no label-driven choice of test membership or threshold.
The condition field must be a reviewed, directly observed numeric group code.
"""
from __future__ import annotations
import math
from typing import Literal
from pydantic import Field, model_validator
from .contracts import Strict, FoundationError


class DomainHoldout(Strict):
    kind: Literal['entity', 'condition']
    entities: list[str] = Field(default_factory=list, max_length=64)
    condition_feature: str | None = Field(default=None, max_length=200)
    condition_values: list[float] = Field(default_factory=list, max_length=16)

    @model_validator(mode='after')
    def validate_domain(self):
        if self.kind == 'entity':
            if (not self.entities or any(not e.strip() or len(e)>512 for e in self.entities)
                    or len(set(self.entities))!=len(self.entities) or self.condition_feature or self.condition_values):
                raise ValueError('Specify distinct held-out entity IDs only')
        elif (self.entities or not self.condition_feature or not self.condition_feature.strip()
              or not self.condition_values or any(not math.isfinite(v) for v in self.condition_values) or len(set(self.condition_values))!=len(self.condition_values)):
            raise ValueError('Specify a condition feature and distinct numeric group codes only')
        return self


def domain_members(view, rows, config):
    if view.get('anchor_kind')=='row_independent':
        raise FoundationError('Future domain holdout requires a temporal TaskView')
    if config.kind=='entity':
        if not view.get('group_key_confirmed'):
            raise FoundationError('Domain holdout requires reviewed entity keys')
        groups=[r['entity_id'] for r in rows]
        if any(not g.strip() for g in groups):raise FoundationError('Empty entity group')
        wanted=set(config.entities)
    else:
        if config.condition_feature not in view['columns']:
            raise FoundationError('Condition feature is absent from signed TaskView')
        groups=[]
        for r in rows:
            try:v=float(r[config.condition_feature])
            except (TypeError,ValueError,KeyError):raise FoundationError('Condition codes must be complete numeric values') from None
            if not math.isfinite(v):raise FoundationError('Condition codes must be finite')
            groups.append(v)
        if len(set(groups))>64:raise FoundationError('Condition feature must be a discrete group code (<=64 distinct values)')
        wanted=set(config.condition_values)
    if not wanted<=set(groups) or not set(groups)-wanted:
        raise FoundationError('Unknown held-out domain or no remaining training domains')
    return [g in wanted for g in groups],groups


def binary_evidence(y, scores, threshold=.5):
    """Fixed operating point (default .5); AP and trapezoidal PR AUC are distinct."""
    import numpy as np
    from sklearn.metrics import average_precision_score, precision_recall_curve, auc
    y=np.asarray(y);scores=np.asarray(scores,dtype=float)
    if y.ndim!=1 or scores.shape!=y.shape or not len(y) or not np.isin(y,[0,1]).all() or not np.isfinite(scores).all() or np.any((scores<0)|(scores>1)):
        raise FoundationError('Binary evidence requires binary labels and finite probabilities')
    if not math.isfinite(threshold) or not 0<=threshold<=1:raise FoundationError('Invalid classification threshold')
    pred=scores>=threshold;pos=y==1;neg=~pos
    tp=int((pred&pos).sum());fp=int((pred&neg).sum());tn=int((~pred&neg).sum());fn=int((~pred&pos).sum())
    both=bool(pos.any() and neg.any())
    pr=precision_recall_curve(y,scores) if both else None
    return {'rows':len(y),'positive_rows':tp+fn,'negative_rows':tn+fp,'prevalence':float(pos.mean()),
            'threshold':threshold,'tp':tp,'fp':fp,'tn':tn,'fn':fn,
            'false_positive_rate':fp/(fp+tn) if fp+tn else None,
            'false_negative_rate':fn/(fn+tp) if fn+tp else None,
            'average_precision':min(1.0,max(0.0,float(average_precision_score(y,scores)))) if both else None,
            'pr_auc_trapezoid':min(1.0,max(0.0,float(auc(pr[1],pr[0])))) if both else None}
