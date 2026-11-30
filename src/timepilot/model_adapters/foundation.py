"""Local-only acceptance adapter for reviewed foundation checkpoints.

Not exposed to the project API until real checkpoint and data-contract gates are
closed. The caller supplies trusted expected digests, never a user-uploaded
executable model, repository URL, or arbitrary loader.
"""
from __future__ import annotations
from pathlib import Path
import hashlib
import importlib.metadata
import os
import re
import numpy as np
from . import FOUNDATION_MODELS


def _hash(path):
    digest=hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):digest.update(chunk)
    return digest.hexdigest()


def verify_checkpoint(model, directory, revision, hashes, package_version, license_approved):
    if model not in FOUNDATION_MODELS:raise ValueError('Unsupported foundation model')
    if not license_approved:raise ValueError('Exact checkpoint license and intended use must be reviewed')
    if not re.fullmatch(r'[a-f0-9]{40}',revision):raise ValueError('Require full reviewed repository commit (40 hex characters)')
    if not package_version or len(package_version)>64:raise ValueError('Require reviewed exact package version')
    directory=Path(directory).resolve(strict=True)
    if not directory.is_dir():raise ValueError('Local checkpoint directory required')
    allowed={'config.json','model.safetensors','README.md','LICENSE','LICENSE.txt','NOTICE','.gitattributes','generation_config.json'}
    files={p.name:p for p in directory.iterdir()}
    if not {'config.json','model.safetensors'}<=files.keys() or not files.keys()<=allowed or any(p.is_symlink() or not p.is_file() for p in files.values()):
        raise ValueError('Only reviewed local config, safetensors and known metadata files allowed; no code, pickle, symlink or subdirectory')
    if set(hashes)!=set(files):raise ValueError('Every local checkpoint file requires an expected digest')
    for name,p in files.items():
        if not re.fullmatch('[a-f0-9]{64}',hashes[name]) or _hash(p)!=hashes[name]:raise ValueError('Checkpoint digest mismatch: '+name)
    return directory, {'model':model,'repository':FOUNDATION_MODELS[model]['repo'],'reviewed_revision':revision,'expected_files':dict(hashes),'package_version':package_version,'license_reviewed_by_operator':True,'revision_notice':'Operator-supplied upstream revision; local file hashes verified, upstream authenticity requires trusted provenance.'}


class LocalFoundationAdapter:
    def __init__(self,model,directory,revision,hashes,package_version,license_approved,device='cpu'):
        path,identity=verify_checkpoint(model,directory,revision,hashes,package_version,license_approved)
        if device not in ('cpu','cuda'):raise ValueError('Explicit cpu or cuda required')
        package=FOUNDATION_MODELS[model]['package']
        actual=importlib.metadata.version(package)
        if actual!=package_version:raise ValueError(f'Installed {package} {actual} differs from reviewed {package_version}')
        # Offline acceptance is a dedicated process. Do not alter the web server environment.
        os.environ['HF_HUB_OFFLINE']='1';os.environ['TRANSFORMERS_OFFLINE']='1'
        import torch
        if device=='cuda' and not torch.cuda.is_available():raise ValueError('CUDA requested but unavailable')
        torch.set_num_threads(1)
        self.torch=torch;self.model_id=model;self.device=device;self.identity={**identity,'torch':torch.__version__,'device':device}
        if model=='chronos2':
            from chronos import Chronos2Pipeline
            self.model=Chronos2Pipeline.from_pretrained(str(path),device_map=device,local_files_only=True,trust_remote_code=False,use_safetensors=True)
        else:
            from tirex2 import load_model
            self.model=load_model(path,device=device,hf_kwargs={'local_files_only':True},compile=False,cuda_graphs=False)
        # Detect changed files during load. Directory must be operator-controlled.
        verify_checkpoint(model,path,revision,hashes,package_version,license_approved)

    def predict(self,context,horizons):
        values=np.asarray(context,dtype=np.float32)
        if values.ndim!=1 or not 3<=len(values)<=48 or not np.isfinite(values).all():raise ValueError('Acceptance requires 3–48 finite univariate observations')
        if not horizons or len(set(horizons))!=len(horizons) or any(not isinstance(h,int) or not 1<=h<=12 for h in horizons):raise ValueError('Distinct horizons 1–12 required')
        hs=list(horizons);length=max(hs);ts=self.torch.from_numpy(values.copy()).reshape(1,-1)
        with self.torch.inference_mode():
            if self.model_id=='chronos2':
                q,_=self.model.predict_quantiles([ts],prediction_length=length,quantile_levels=[.1,.5,.9],batch_size=1,cross_learning=False,context_length=len(values))
                raw=q[0].detach().cpu().numpy()
                if raw.shape!=(1,length,3):raise ValueError(f'Unexpected Chronos quantile output shape: {raw.shape}')
                quantiles=raw[0]
            else:
                from tirex2 import TimeseriesType
                raw=np.asarray(self.model.forecast([TimeseriesType(target=ts,past_covariates=None,future_covariates=None)],prediction_length=length,output_type='numpy',batch_size=1)[0])
                if raw.shape!=(1,9,length):raise ValueError(f'Unexpected TiRex-2 quantile output shape: {raw.shape}')
                quantiles=raw[0,[0,4,8],:].T
        if not np.isfinite(quantiles).all() or np.any(np.diff(quantiles,axis=1)<0):raise ValueError('Nonfinite or crossing quantile outputs; no silent correction')
        return quantiles[np.asarray(hs)-1].astype(float)
