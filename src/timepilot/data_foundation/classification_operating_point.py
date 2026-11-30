"""Optional development-only score calibration and cost-aware operating point.

Out-of-fold scores of the already-selected candidate provide development
information. Calibration/threshold are frozen before final refit and scoring;
raw scores and the historical fixed-.5 evaluation remain unchanged.
"""
from __future__ import annotations
from pydantic import Field
from .contracts import Strict, FoundationError, content_sha
from .domain_evaluation import binary_evidence


class OperatingPointPolicy(Strict):
    false_negative_cost: float = Field(default=1.,gt=0,le=1000)
    false_positive_cost: float = Field(default=1.,gt=0,le=1000)
    calibrate: bool = True


def _arrays(y,scores):
    import numpy as np
    y=np.asarray(y);scores=np.asarray(scores,float)
    if y.ndim!=1 or not len(y) or y.shape!=scores.shape or not np.isin(y,[0,1]).all() or not np.isfinite(scores).all() or np.any((scores<0)|(scores>1)):
        raise FoundationError('Operating point requires binary labels and finite scores in [0,1]')
    return y,scores


def _logit(scores):
    import numpy as np
    x=np.clip(scores,1e-6,1-1e-6)
    return np.log(x)-np.log1p(-x)


def apply_calibration(scores,calibration):
    import numpy as np
    from scipy.special import expit
    p=np.asarray(scores,float)
    if p.ndim!=1 or not np.isfinite(p).all() or np.any((p<0)|(p>1)):raise FoundationError('Invalid classification scores')
    if calibration is None:return p.copy()
    if calibration.get('method')!='logit_sigmoid_l2_v1':raise FoundationError('Unknown calibration method')
    slope,intercept=calibration['slope'],calibration['intercept']
    if not np.isfinite([slope,intercept]).all() or slope<=0:raise FoundationError('Invalid frozen calibrator')
    return expit(slope*_logit(p)+intercept)


def fit_operating_point(winner,policy):
    import numpy as np
    from sklearn.linear_model import LogisticRegression
    records=[r for fold in winner['folds'] for r in fold['predictions']]
    if len({r['sample_id'] for r in records})!=len(records):raise FoundationError('Operating-point development predictions must be out-of-fold and disjoint')
    y,scores=_arrays([r['actual'] for r in records],[r['prediction'] for r in records]);positive=int(y.sum());negative=len(y)-positive
    doc={'format':'classification-operating-point-v1','winner':winner['id'],'policy':policy.model_dump(mode='json'),
         'development_prediction_sha256':content_sha(records),'rows':len(y),'positive_rows':positive,'negative_rows':negative,
         'scope':'selected candidate out-of-fold development scores; reused for calibration and threshold tuning; optimistic development evidence, not a second validation or production approval'}
    if min(positive,negative)<20:
        return {**doc,'status':'insufficient_class_support','calibration':None,'threshold':None,'reason':'At least 20 positives and 20 negatives are required'}
    calibration=None;status='disabled_by_policy'
    if policy.calibrate:
        if np.unique(scores).size>=2:
            lr=LogisticRegression(C=1.,solver='lbfgs',max_iter=1000,random_state=42).fit(_logit(scores).reshape(-1,1),y)
            slope=float(lr.coef_[0,0]);intercept=float(lr.intercept_[0])
            if np.isfinite([slope,intercept]).all() and slope>0:
                calibration={'method':'logit_sigmoid_l2_v1','slope':slope,'intercept':intercept,'clip':1e-6,'C':1.};status='fitted'
            else:status='nonmonotonic_or_invalid_slope'
        else:status='constant_scores'
    adjusted=apply_calibration(scores,calibration)
    # Fixed, bounded grid includes the old .5 threshold and both endpoints.
    # A tied cost prefers proximity to .5, then the smaller threshold.
    def cost(i):
        p=adjusted>=i/100.;return (policy.false_negative_cost*int(((y==1)&~p).sum())+policy.false_positive_cost*int(((y==0)&p).sum()),abs(i-50),i)
    best=min(range(101),key=cost);chosen=best/100.
    return {**doc,'status':'ready','calibration_status':status,'calibration':calibration,'threshold':chosen,'threshold_grid':'0 to 1 in increments of 0.01; minimize declared FN/FP cost; ties closest to .5 then lower',
            'development':{'fixed_raw':binary_evidence(y,scores),'selected_adjusted':binary_evidence(y,adjusted,threshold=chosen),
                           'raw_brier':float(np.mean((scores-y)**2)),'adjusted_brier':float(np.mean((adjusted-y)**2)),
                           'selected_cost_per_row':float(cost(best)[0]/len(y))}}


def evaluate_operating_point(y,scores,frozen):
    import numpy as np
    y,scores=_arrays(y,scores)
    if frozen['status']!='ready':return {'status':frozen['status'],'development_policy_sha256':content_sha(frozen),'scope':'no calibrated operating point; original fixed threshold unchanged'}
    adjusted=apply_calibration(scores,frozen['calibration']);point=binary_evidence(y,adjusted,threshold=frozen['threshold']);base=binary_evidence(y,scores)
    p=frozen['policy'];cost=lambda e:float((e['fn']*p['false_negative_cost']+e['fp']*p['false_positive_cost'])/len(y))
    return {'status':'evaluated','development_policy_sha256':content_sha(frozen),'threshold':frozen['threshold'],'calibration':frozen['calibration'],
            'selected_adjusted':point,'raw_brier':float(np.mean((scores-y)**2)),'adjusted_brier':float(np.mean((adjusted-y)**2)),
            'fixed_raw_cost_per_row':cost(base),'selected_cost_per_row':cost(point),'scope':'frozen development-only calibration and threshold, one final scoring pass; raw model predictions remain original; no automatic deployment'}


def verified_inference_policy(final, development, state):
    """The evaluated policy must bind the exact development receipt and final state.

    No new fit, calibration or threshold search is performed during inference.
    Historical studies without a ready policy remain raw-score-only.
    """
    import math
    op = development.get('classification_operating_point')
    ev = final.get('classification_operating_point')
    if state['task'] != 'binary_classification' or not op or op.get('status') != 'ready':
        return None
    if (not ev or ev.get('status') != 'evaluated' or op.get('format') != 'classification-operating-point-v1'
            or op.get('winner') != final['winner'] or ev.get('development_policy_sha256') != content_sha(op)
            or ev.get('threshold') != op.get('threshold') or ev.get('calibration') != op.get('calibration')
            or not isinstance(op.get('threshold'), (float, int)) or not math.isfinite(op['threshold'])
            or not 0 <= op['threshold'] <= 1):
        raise FoundationError('Frozen classification policy evidence mismatch')
    # Validate the calibrator even before a caller selects it.
    apply_calibration([.5], op['calibration'])
    policy = {'format': 'frozen-classification-inference-v1', 'state_sha256': final['model_state_sha256'],
              'development_policy_sha256': content_sha(op), 'calibration': op['calibration'],
              'threshold': op['threshold'], 'policy': op['policy'],
              'scope': 'evaluated_frozen_policy_internal_inference_not_production_approval'}
    return {**policy, 'policy_sha256': content_sha(policy)}


def inference_outputs(scores, policy, expected_sha256, positive_label, negative_label):
    """Opt-in only; original numeric scores remain unchanged for existing clients."""
    if expected_sha256 is None:
        return None
    if not policy or expected_sha256 != policy['policy_sha256']:
        raise FoundationError('Frozen classification policy unavailable or changed; refresh evaluated model')
    adjusted = apply_calibration(scores, policy['calibration'])
    return {'classification_policy': policy,
            'adjusted_scores': adjusted.tolist(),
            'predicted_labels': [positive_label if p >= policy['threshold'] else negative_label for p in adjusted]}
