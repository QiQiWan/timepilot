"""Deterministic, row-local transforms for signed TaskViews.

No fitted parameters, no whole-dataset scaling or clipping, no silent domain
repair. Time eligibility and target/identity exclusion remain the compiler's
responsibility, before a value is transformed.
"""
from __future__ import annotations
import math
from decimal import Decimal, InvalidOperation
from .contracts import FoundationError, TRANSFORM_OPERATIONS


def validate_transform(feature, field):
    if feature.operation not in TRANSFORM_OPERATIONS:
        return
    if (field is None or field.status != 'confirmed' or field.physical_type not in ('number','float','integer','decimal')
            or field.semantic_type not in ('measurement','currency','percentage')):
        raise FoundationError('Pointwise transforms require a confirmed numeric measurement field')
    if feature.operation in ('direct_log1p','direct_sqrt') and (field.unit or '').strip() not in ('1','dimensionless'):
        raise FoundationError('Log/sqrt transforms require explicitly dimensionless input (unit 1)')


def output_unit(operation, field_unit):
    from timepilot.statistical_features import WINDOW_STATISTICS
    if operation in WINDOW_STATISTICS:
        return field_unit if WINDOW_STATISTICS[operation]['unit']=='source' else WINDOW_STATISTICS[operation]['unit']
    if operation in ('direct_zero_indicator','direct_log1p','direct_sqrt'):
        return '1'
    return field_unit


def transform_value(feature, value):
    if feature.operation not in TRANSFORM_OPERATIONS:
        return value
    if value is None or not str(value).strip():
        return None  # Missing is distinct from zero; fold-local imputation later.
    try:
        number = Decimal(str(value))
        if not number.is_finite():
            raise ValueError('nonfinite')
        if feature.operation == 'direct_zero_indicator':
            return int(number.is_zero())
        if feature.operation == 'direct_abs':
            return str(number.copy_abs())
        if feature.operation == 'direct_log1p' and number <= -1:
            raise ValueError('log1p requires x > -1')
        if feature.operation == 'direct_sqrt' and number < 0:
            raise ValueError('sqrt requires x >= 0')
        x = float(number)
        if not math.isfinite(x) or (x == 0 and not number.is_zero()):
            raise ValueError('unsupported floating-point range')
        y = math.log1p(x) if feature.operation == 'direct_log1p' else math.sqrt(x)
        if not math.isfinite(y):
            raise ValueError('nonfinite result')
        return y
    except (ValueError, OverflowError, InvalidOperation) as exc:
        raise FoundationError(f'{feature.name}: invalid numeric transform input/domain: {exc}') from exc
