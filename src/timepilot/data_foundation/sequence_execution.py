"""Bounded CPU numerical execution for durable sequence jobs.

The parent compiles PIT-approved numeric inputs. The child has no catalog,
labels for scoring, explicit credential payloads, executable user expressions,
or model files. The child is trusted application code, not a security sandbox.
"""
from __future__ import annotations
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from timepilot.model_fit_isolation import supervise, ModelBudgetExceeded


class SequenceStopped(RuntimeError):
    pass


class SequenceExecution:
    def __init__(self, check, seconds=120, progress=None):
        self.check_owner=check
        self.deadline=time.monotonic()+seconds
        self.costs=[]
        self.progress=progress
        self.last_check=0.

    def check(self, force=False):
        now=time.monotonic()
        if now>=self.deadline:
            raise SequenceStopped('SEQUENCE_WALL_TIMEOUT: job deadline exceeded')
        if force or now-self.last_check>=.2:
            self.check_owner()
            self.last_check=now

    def _call(self, request):
        import psutil
        self.check(True)
        with tempfile.TemporaryDirectory(prefix='timepilot-sequence-') as folder:
            root=Path(folder)
            try:root.chmod(0o700)
            except OSError:pass
            request.update(parent_pid=os.getpid(),parent_created=psutil.Process().create_time())
            raw=json.dumps(request,allow_nan=False)
            if len(raw)>32*1024**2:raise ValueError('Sequence numeric input exceeds budget')
            (root/'input.json').write_text(raw,encoding='utf-8')
            env=os.environ.copy()
            for key in ('OMP_NUM_THREADS','OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','NUMEXPR_NUM_THREADS','VECLIB_MAXIMUM_THREADS'):
                env[key]='1'
            env['PYTHONPATH']=str(Path(__file__).resolve().parents[2])+os.pathsep+env.get('PYTHONPATH','')
            seconds=min(45.,self.deadline-time.monotonic())
            if seconds<=0:raise SequenceStopped('SEQUENCE_WALL_TIMEOUT')
            try:cost=supervise([sys.executable,'-m','timepilot.data_foundation.sequence_execution',str(root)],seconds=seconds,max_cpu_seconds=seconds,env=env,stop_check=lambda:self.check(True),failure_path=root/'failure.json')
            except ModelBudgetExceeded as exc:raise SequenceStopped(str(exc)) from exc
            self.check(True)
            p=root/'output.json'
            if not p.is_file() or p.stat().st_size>2*1024**2:raise RuntimeError('Missing/oversize numeric sequence result')
            result=json.loads(p.read_text(encoding='utf-8'))
            self.costs.append(cost)
            if self.progress is not None:self.progress(len(self.costs))
            return result

    def ridge(self,X,Y):
        return self._call({'op':'ridge','X':X,'Y':Y})['state']

    def context(self,model,vals,horizons,period):
        # Fast deterministic baselines do not need an estimator process.
        self.check()
        if model in ('last_value','seasonal_naive','croston_sba'):
            from timepilot.model_adapters import predict_context
            return predict_context(model,vals,horizons,period)
        return self._call({'op':'context','model':model,'values':vals.tolist(),'horizons':horizons,'period':period})['prediction']


def _child(root):
    import psutil
    req=json.loads((root/'input.json').read_text(encoding='utf-8'))
    parent=psutil.Process(req['parent_pid'])
    def watch():
        while True:
            try:
                if not parent.is_running() or parent.create_time()!=req['parent_created'] or parent.status()==psutil.STATUS_ZOMBIE:os._exit(71)
            except psutil.Error:os._exit(71)
            time.sleep(.2)
    threading.Thread(target=watch,daemon=True).start()
    try:
        from timepilot.model_adapters import fit_ridge,save_ridge_state,predict_context
        if req['op']=='ridge':
            model,scaler=fit_ridge(req['X'],req['Y']);out={'state':save_ridge_state(model,scaler)}
        elif req['op']=='context' and req['model'] in ('damped_holt','ets_additive','sarima'):
            out={'prediction':predict_context(req['model'],req['values'],req['horizons'],req['period']).tolist()}
        else:raise ValueError('Unsupported isolated operation')
        (root/'output.json').write_text(json.dumps(out,allow_nan=False),encoding='utf-8')
    except Exception as exc:
        (root/'failure.json').write_text(json.dumps({'type':type(exc).__name__,'message':str(exc)[:300]}),encoding='utf-8')
        raise SystemExit(1)


if __name__=='__main__':
    _child(Path(sys.argv[1]))
