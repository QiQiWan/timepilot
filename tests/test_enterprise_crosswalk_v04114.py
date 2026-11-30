"""Signed crosswalk application in TimePilot; no business-ID auto mapping."""
import tempfile
from pathlib import Path
from fastapi import FastAPI
from fastapi.testclient import TestClient
from timepilot.data_foundation.api import create_data_foundation_router
from timepilot.data_foundation.service import DataFoundationService
from test_data_foundation_v0410 import Sources,Project,iso


def mapping(src,namespace,source_id,canonical,known=iso(1), **extra):
    d={'schema_version':'scmap-1.0','mapping_id':'m'+src+source_id,
       'source_system':src,'source_namespace':namespace,'source_id':source_id,
       'canonical_namespace':'enterprise.material','canonical_id':canonical,
       'valid_from':iso(1),'valid_to':iso(25),'known_at':known,
       'evidence_ref':'approval-log-001','reviewer':'business-owner','status':'approved'}
    d.update(extra);return d


def setup(tmp_path):
    data=Sources(tmp_path);data.add('crosswalk_rows',[
      {'sys':'ERP','ns':'material','source':'001','effective':iso(7),'decision':iso(8)},
      {'sys':'MES','ns':'equipment','source':'001','effective':iso(7),'decision':iso(8)},
      {'sys':'SRM','ns':'supplier','source':'001','effective':iso(7),'decision':iso(8)},
    ])
    service=DataFoundationService(Project(tmp_path),data)
    app=FastAPI();app.include_router(create_data_foundation_router(service))
    return TestClient(app),data


def body():
    return {'asset_id':'crosswalk_rows','version_id':'v1','mappings':[
        mapping('ERP','material','001','canonical-A'),
        mapping('MES','equipment','001','canonical-B'),
        mapping('SRM','supplier','001','canonical-C')],
        'columns':{'source_system':'sys','source_namespace':'ns','source_id':'source',
                   'valid_at':'effective','decision_at':'decision'},'max_rows':1000}


def test_cross_system_mapping_with_no_auto_approval(tmp_path):
    client,data=setup(tmp_path);url='/api/v1/projects/project-a/data-foundation/enterprise-contracts/crosswalk-preview'
    r=client.post(url,json=body());assert r.status_code==200,r.text
    payload=r.json();assert payload['matched_rows']==3 and payload['coverage']==1.0
    assert payload['status']=='REVIEW_REQUIRED' and payload['requires_external_identity_confirmation']
    assert payload['writes_performed']==0 and 'canonical-A' not in r.text
    assert client.post(url.replace('project-a','project-b'),json=body()).status_code==404
    late=body();late['mappings'][1]['known_at']=iso(9)
    report=client.post(url,json=late).json()
    assert report['matched_rows']==2 and report['reasons']['MAPPING_NOT_KNOWN_AT_DECISION']==1
    repeated=body();repeated['mappings'].append(mapping('MES','equipment','001','canonical-D',mapping_id='another'))
    assert client.post(url,json=repeated).json()['status']=='BLOCKED'
    limited=body();limited['max_rows']=1
    assert client.post(url,json=limited).json()['truncated'] is True
    file=data.files[('project-a','crosswalk_rows','v1')][0]
    file.write_text(file.read_text()+'x',encoding='utf8')
    assert client.post(url,json=body()).status_code==422
