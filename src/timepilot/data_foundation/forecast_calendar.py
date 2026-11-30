"""Natural monthly targets and bounded, read-only multi-horizon plans."""
from __future__ import annotations

from calendar import monthrange
from datetime import timezone
from zoneinfo import ZoneInfo
from pydantic import Field, model_validator
from .contracts import CalendarHorizon, FoundationError, Strict, TaskViewInput, content_sha


def calendar_target(decision, time_zone, horizon: CalendarHorizon):
    """Match the same local wall-clock at an explicit month boundary.

    Reject off-grid anchors and ambiguous/nonexistent target wall clocks. Never
    silently round, interpolate, or treat a calendar month as 30 elapsed days.
    """
    zone = ZoneInfo(time_zone)
    local = decision.astimezone(zone)
    end = horizon.alignment == 'month_end'
    expected = monthrange(local.year, local.month)[1] if end else 1
    if local.day != expected:
        raise FoundationError('Calendar horizon requires each decision at the reviewed month boundary')
    year, month = divmod(local.year * 12 + local.month - 1 + horizon.months, 12)
    month += 1
    day = monthrange(year, month)[1] if end else 1
    naive = local.replace(tzinfo=None, year=year, month=month, day=day)
    candidates = set()
    for fold in (0, 1):
        instant = naive.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
        if instant.astimezone(zone).replace(tzinfo=None) == naive:
            candidates.add(instant)
    if len(candidates) != 1:
        raise FoundationError('Calendar target wall clock is ambiguous or nonexistent; choose an unambiguous monthly observation time')
    return candidates.pop()


class CalendarPlanInput(Strict):
    template: TaskViewInput
    months: list[int] = Field(min_length=1, max_length=12)

    @model_validator(mode='after')
    def validate_plan(self):
        if not self.template.calendar_horizon or self.template.confirm:
            raise ValueError('Plan needs an unconfirmed calendar TaskView template')
        if len(set(self.months)) != len(self.months) or any(not 1 <= x <= 12 for x in self.months):
            raise ValueError('Choose distinct monthly horizons between 1 and 12')
        return self


def plan(service, pid, request: CalendarPlanInput):
    bundle = service.bundle(pid, request.template.bundle_id)
    binding = next((b for b in bundle['assets'] if b['alias'] == request.template.anchor_alias), None)
    if not binding:
        raise FoundationError('Calendar plan anchor is absent from reviewed bundle')
    specs = []
    for months in sorted(request.months):
        spec = TaskViewInput.model_validate({**request.template.model_dump(mode='json'),
            'calendar_horizon': {'months': months, 'alignment': request.template.calendar_horizon.alignment}, 'confirm': False})
        document = spec.model_dump(mode='json')
        specs.append({'months': months, 'spec': document, 'spec_sha256': content_sha(document)})
    result = {'bundle_id': request.template.bundle_id, 'mode': 'independent_direct_horizon_views', 'views': specs,
        'notice': 'Plan only. Preview and confirm each signed view separately; no joint model, no inferred future values, no training or publication.'}
    result['plan_sha256'] = content_sha(result)
    return result
