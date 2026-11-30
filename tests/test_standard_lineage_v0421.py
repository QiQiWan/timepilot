import pytest
from timepilot.data_foundation.standard_lineage import standardization_ancestry
from timepilot.data_foundation.contracts import FoundationError

class Projects:
    def get(self,pid):assert pid=='p'
    def require_generic(self,pid,aid):
        self.get(pid)
        if aid not in ('raw','standard'):raise KeyError(aid)
    def require_native(self,pid,aid):
        self.get(pid)
        if aid not in ('d1','d2','cycle','ordinary'):raise KeyError(aid)
class Native:
    def asset(self,aid):
        docs={'raw':{},'standard':{'standardization_run_id':'signed'},
              'd1':{'type':'bi_agent_derived','sources':[{'asset_id':'standard'},{'asset_id':'raw'}]},
              'd2':{'type':'bi_agent_derived','sources':[{'asset_id':'d1'}]},
              'ordinary':{'type':'bi_agent_derived','sources':[{'asset_id':'raw'}]},
              'cycle':{'type':'bi_agent_derived','sources':[{'asset_id':'cycle'}]}}
        return {'lineage':docs[aid]}
def test_transitive_standard_provenance():
    assert standardization_ancestry(Projects(),Native(),'p','d2')==['signed']
    assert standardization_ancestry(Projects(),Native(),'p','ordinary')==[]
    with pytest.raises(FoundationError,match='cycle'):standardization_ancestry(Projects(),Native(),'p','cycle')
    with pytest.raises(KeyError):standardization_ancestry(Projects(),Native(),'p','missing')
