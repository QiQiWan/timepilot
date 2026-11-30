"""Independent numeric and maturity-clock oracle for advanced window features."""
import pytest
from timepilot.data_foundation.contracts import AssetSemantic, FieldRule, FeatureRule, TaskViewInput, FoundationError
from timepilot.data_foundation.task_views import compile_task_view


def test_windows_use_only_visible_rows_and_each_label_maturity():
    names=['id','device','when','published','mature','y']
    sem=AssetSemantic(asset_id='signed',version_id='v1',shapes=['panel'],grain='device observation',
        fields=[FieldRule(source_column=c,status='confirmed',semantic_type='label' if c=='y' else 'unknown',physical_type='decimal' if c=='y' else 'text') for c in names],
        entity_key='device',entity_namespace='device',event_time='when',known_at='published',label_mature_at='mature',
        time_zone='UTC',availability='known_time',confirmed=True,review_note='Independent timing review')
    def row(i,day,pub,mat,y):
        at=lambda d:f'2026-01-{d:02d}T00:00:00Z'
        return dict(id=str(i),device='A',when=at(day),published=at(pub),mature=at(mat),y=str(y))
    rows=[row(1,1,1,3,2),row(2,2,2,8,4),row(3,3,10,10,999),row(4,9,9,10,12)]
    ops=['history_min','history_max','history_sum','history_mean','history_std','history_last']
    spec=TaskViewInput(bundle_id='a'*24,anchor_alias='panel',anchor_id='id',decision_at='when',target_column='y',
        training_cutoff='2026-02-01T00:00:00Z',confirm=True,features=[FeatureRule(name=op,source_alias='panel',operation=op,column='y',lookback_seconds=14*86400) for op in ops])
    out=compile_task_view(specification=spec,bundle={'bundle_id':'a'*24,'relations':[]},assets={'panel':{'semantic':sem,'data_sha256':'b'*64}},rows={'panel':list(enumerate(rows,1))})
    final=out['rows'][-1]
    assert [final[op] for op in ops]==[2,4,6,3,1,4]
    assert final['feature_available_at']=='2026-01-08T00:00:00+00:00'
    # Earlier mature label must not inherit the later label's clock or vice versa.
    e=out['lineage'][-1]['feature_evidence'];assert next(x for x in e if x['feature']=='history_mean')['effective_known_at']=='2026-01-08T00:00:00+00:00'
    assert out['issues']['future_history_excluded']>=1
    assert out['rows'][0]['history_std'] is None
    with pytest.raises(ValueError):FeatureRule(name='bad',source_alias='panel',operation='history_std',column='y')
