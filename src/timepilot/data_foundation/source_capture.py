"""Bind administrator-produced capture receipts to reviewed physical versions.

The receipt digest verifies content integrity, not origin authenticity. Only the
existing project publication and semantic review authorize use of a data bundle.
"""
from __future__ import annotations
import hashlib
from typing import Literal, Annotated
from pydantic import Field, model_validator
from .contracts import Strict, FoundationError

Digest=Annotated[str,Field(pattern=r'^[a-f0-9]{64}$')]

class CaptureReceipt(Strict):
    format: Literal['source-candidate-v1']
    configuration_sha256: Digest
    kind: Literal['directory','http','sqlite']
    state: dict=Field(max_length=1)
    previous_receipt_sha256: Digest|None
    data_sha256: Digest
    merge_receipt_sha256: Digest
    rows_received: int=Field(ge=0,le=1_000_000)
    output_rows: int=Field(ge=0,le=1_000_000)
    inserted_rows: int=Field(ge=0,le=1_000_000)
    identical_replays: int=Field(ge=0,le=1_000_000)
    status: Literal['awaiting_import_and_semantic_review']
    @model_validator(mode='after')
    def valid_state(self):
        import re
        if self.rows_received!=self.inserted_rows+self.identical_replays or self.inserted_rows>self.output_rows:
            raise ValueError('Capture receipt row accounting mismatch')
        if self.kind=='directory':
            files=self.state.get('files')
            if not isinstance(files,dict) or len(files)>1000 or any(not isinstance(k,str) or not 1<=len(k)<=255 or '/' in k or '\\' in k or not isinstance(v,str) or not re.fullmatch(r'[a-f0-9]{64}',v) for k,v in files.items()):
                raise ValueError('Invalid capture file ledger')
        elif type(self.state.get('cursor')) is not int or not -1<=self.state['cursor']<2**63:
            raise ValueError('Invalid capture integer watermark')
        return self

class CaptureEvidence(Strict):
    receipt: CaptureReceipt
    connector_receipt_sha256: Digest


def bind_capture_evidence(requested, reviewed, *, service=None, pid=None):
    import json
    if not set(requested)<=set(reviewed):raise FoundationError('Capture receipt alias not in reviewed data bundle')
    evidence={}
    for alias,claim in requested.items():
        doc=claim.receipt.model_dump(mode='json')
        # Exact canonical encoding used by scripts/prepare_source_snapshot.py.
        raw=(json.dumps(doc,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)+'\n').encode()
        if hashlib.sha256(raw).hexdigest()!=claim.connector_receipt_sha256:
            raise FoundationError('Connector receipt SHA256 mismatch')
        source=reviewed[alias]
        transformation=None
        if source['source_sha256']!=doc['data_sha256'] or source['rows']!=doc['output_rows']:
            # Follow only a server-owned, published standardization receipt,
            # never an arbitrary client assertion about transformed bytes.
            if service is not None:
                from .standardization import output_run,get_run
                run=output_run(service,pid,source['asset_id'],source['version_id'])
                if run:
                    standard=get_run(service,pid,run)
                    raw=service._source(pid,standard['source_asset_id'],standard['source_version_id'])
                    output=service._source(pid,source['asset_id'],source['version_id'])
                    from .service import hash_file
                    if (standard['status']=='published' and standard['asset_id']==source['asset_id'] and
                        standard['version_id']==source['version_id'] and standard['output_sha256']==source['source_sha256'] and
                        standard['row_count']==source['rows'] and standard['source_sha256']==doc['data_sha256'] and
                        raw['manifest']['data_sha256']==doc['data_sha256'] and raw['manifest']['row_count']==doc['output_rows'] and
                        hash_file(raw['path'])==doc['data_sha256'] and hash_file(output['path'])==source['source_sha256']):
                        transformation={'standardization_run_id':run,'source_asset_id':standard['source_asset_id'],
                                        'source_version_id':standard['source_version_id'],'output_asset_id':source['asset_id'],
                                        'output_version_id':source['version_id'],'output_sha256':source['source_sha256'],
                                        'output_rows':source['rows']}
            if transformation is None:
                raise FoundationError('Capture receipt does not bind exact reviewed source bytes and row count or published standardization ancestry')
        evidence[alias]={'connector_receipt_sha256':claim.connector_receipt_sha256,'configuration_sha256':doc['configuration_sha256'],
                         'data_sha256':doc['data_sha256'],'previous_receipt_sha256':doc['previous_receipt_sha256'],'kind':doc['kind'],
                         'rows_received':doc['rows_received'],'output_rows':doc['output_rows'],'inserted_rows':doc['inserted_rows'],
                         'scope':'administrator-provided content receipt; source authorization remains reviewed project version'}
        if transformation is not None:evidence[alias]['standardization']=transformation
    return evidence
