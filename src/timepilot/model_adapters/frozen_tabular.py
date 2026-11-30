"""Restricted numeric export of the actual fitted tabular pipeline.

No Python objects are deserialized. Only the four approved preprocessing
recipes and exact supported sklearn estimator types can be exported. Inference
is numerical and never fits parameters. This is a feature-matrix interface,
not a compiler of point-in-time raw inputs.
"""
from __future__ import annotations
import hashlib
import numpy as np
from .preprocessing import RECIPES

FORMAT='frozen-tabular-numeric-v1'
MAX_ROWS=5000
MAX_FEATURES=16
RECIPES_STEPS={'default':['standardscaler'],'robust':['robustscaler'],
               'yeo_johnson':['standardscaler','powertransformer'],'pca95':['standardscaler','pca']}


def training_digest(x,y):
    a=np.asarray(x,dtype='<f8').copy(order='C');a[np.isnan(a)]=np.nan
    b=np.asarray(y,dtype='<f8').copy(order='C')
    return hashlib.sha256(a.tobytes()+b.tobytes()).hexdigest()


def _finite(a):
    a=np.asarray(a,dtype=float)
    if not np.isfinite(a).all():raise ValueError('Nonfinite frozen numeric state')
    return a


def export_state(model,kind,family,recipe,features,train,y):
    from sklearn.impute import SimpleImputer
    from sklearn.preprocessing import StandardScaler, RobustScaler, PowerTransformer
    from sklearn.decomposition import PCA
    from sklearn.linear_model import Ridge, LogisticRegression
    from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor
    import sklearn
    if recipe not in RECIPES_STEPS or kind not in ('regression','binary_classification') or family not in ('linear','forest'):
        raise ValueError('Unsupported frozen pipeline')
    parts=list(model.steps);names=[n for n,_ in parts[:-1]]
    if names!=['simpleimputer',*(RECIPES_STEPS[recipe] if family=='linear' else [])] or (family=='forest' and recipe!='default'):
        raise ValueError('Unexpected fitted pipeline structure')
    stages=[]
    for name,obj in parts[:-1]:
        if name=='simpleimputer' and type(obj) is SimpleImputer:
            stages.append({'kind':'impute','value':_finite(obj.statistics_).tolist()})
        elif name in ('standardscaler','robustscaler') and type(obj) in (StandardScaler,RobustScaler):
            stages.append({'kind':'scale','center':_finite(obj.mean_ if name=='standardscaler' else obj.center_).tolist(),'scale':_finite(obj.scale_).tolist()})
        elif name=='powertransformer' and type(obj) is PowerTransformer and obj.method=='yeo-johnson':
            stages.append({'kind':'yeo_johnson','lambda':_finite(obj.lambdas_).tolist(),'center':_finite(obj._scaler.mean_).tolist(),'scale':_finite(obj._scaler.scale_).tolist()})
        elif name=='pca' and type(obj) is PCA:
            stages.append({'kind':'pca','center':_finite(obj.mean_).tolist(),'components':_finite(obj.components_).tolist()})
        else:raise ValueError('Unrecognized preprocessing state')
    est=parts[-1][1]
    if family=='linear' and type(est) is (Ridge if kind=='regression' else LogisticRegression):
        if kind=='binary_classification' and list(est.classes_)!=[0,1]:raise ValueError('Expected binary label encoding 0/1')
        estimator={'kind':'linear','coef':_finite(est.coef_).reshape(-1).tolist(),'intercept':float(_finite(est.intercept_).reshape(-1)[0])}
    elif family=='forest' and type(est) is (RandomForestRegressor if kind=='regression' else RandomForestClassifier):
        if kind=='binary_classification' and list(est.classes_)!=[0,1]:raise ValueError('Expected binary label encoding 0/1')
        trees=[]
        for tree in est.estimators_:
            t=tree.tree_;v=_finite(t.value[:,0,:]);leaf=t.children_left==-1
            if kind=='binary_classification':
                sums=v.sum(axis=1)
                if np.any(sums[leaf]<=0):raise ValueError('Empty forest leaf')
                values=np.divide(v[:,1],sums,out=np.zeros(len(v)),where=sums>0)
            else:values=v[:,0]
            trees.append({'left':t.children_left.tolist(),'right':t.children_right.tolist(),'feature':t.feature.tolist(),'threshold':_finite(t.threshold).tolist(),'value':values.tolist()})
        estimator={'kind':'forest','trees':trees}
    else:raise ValueError('Unsupported fitted estimator')
    return {'format':FORMAT,'task':kind,'family':family,'recipe':recipe,'features':list(features),'training_rows':len(train),
            'training_matrix_sha256':training_digest(train,y),'sklearn_version':sklearn.__version__, 'stages':stages,'estimator':estimator}


def _vector(values,width):
    v=_finite(values)
    if v.shape!=(width,):raise ValueError('Frozen state dimension mismatch')
    return v


def _scale(x,stage):
    scale=_vector(stage['scale'],x.shape[1]);center=_vector(stage['center'],x.shape[1])
    if (scale<=0).any():raise ValueError('Frozen scale must be positive')
    return (x-center)/scale


def predict(state,values,features):
    from scipy.special import expit
    if state.get('format')!=FORMAT or state.get('task') not in ('regression','binary_classification') or state.get('family') not in ('linear','forest'):
        raise ValueError('Unknown frozen tabular state format')
    if list(features)!=state['features'] or len(set(features))!=len(features) or not 1<=len(features)<=MAX_FEATURES:
        raise ValueError('Frozen feature names/order differ')
    x=np.asarray(values,dtype=float)
    if x.ndim!=2 or x.shape[1]!=len(features) or not 1<=len(x)<=MAX_ROWS or np.isinf(x).any():raise ValueError('Invalid frozen input matrix')
    recipe=state['recipe'];family=state['family'];kind=state['task']
    expected={'default':['scale'],'robust':['scale'],'yeo_johnson':['scale','yeo_johnson'],'pca95':['scale','pca']}
    if recipe not in expected or (family=='forest' and recipe!='default') or [s['kind'] for s in state['stages']]!=['impute',*(expected[recipe] if family=='linear' else [])]:raise ValueError('Invalid preprocessing recipe')
    for stage in state['stages']:
        w=x.shape[1];op=stage['kind']
        if op=='impute':x=np.where(np.isnan(x),_vector(stage['value'],w),x)
        elif op=='scale':x=_scale(x,stage)
        elif op=='yeo_johnson':
            for j,l in enumerate(_vector(stage['lambda'],w)):
                z=x[:,j];pos=z>=0;negative=z[~pos];positive=z[pos];eps=np.spacing(1.)
                z[pos]=np.log1p(positive) if abs(l)<eps else np.expm1(l*np.log1p(positive))/l
                z[~pos]=-np.log1p(-negative) if abs(l-2)<eps else -np.expm1((2-l)*np.log1p(-negative))/(2-l)
            x=_scale(x,stage)
        elif op=='pca':
            c=_finite(stage['components'])
            if c.ndim!=2 or c.shape[1]!=w or not 1<=c.shape[0]<=w:raise ValueError('Invalid PCA projection')
            x=(x-_vector(stage['center'],w))@c.T
        if not np.isfinite(x).all():raise ValueError('Nonfinite transformed features')
    est=state['estimator']
    if est['kind']=='linear' and family=='linear':
        pred=x@_vector(est['coef'],x.shape[1])+float(est['intercept'])
        if kind=='binary_classification':pred=expit(pred)
    elif est['kind']=='forest' and family=='forest':
        trees=est['trees']
        if len(trees)!=75:raise ValueError('Unexpected forest size')
        x=x.astype(np.float32)
        if not np.isfinite(x).all():raise ValueError('Forest float32 input overflow')
        pred=np.zeros(len(x))
        for tree in trees:
            v=_finite(tree['value']);n=len(v)
            if v.shape!=(n,) or not 1<=n<=2047:raise ValueError('Invalid tree size')
            left=np.asarray(tree['left']);right=np.asarray(tree['right']);f=np.asarray(tree['feature']);th=_vector(tree['threshold'],n)
            if any(a.shape!=(n,) or a.dtype.kind not in 'iu' for a in (left,right,f)):raise ValueError('Invalid forest index arrays')
            internal=left!=-1;idx=np.arange(n)
            if np.any((right==-1)!=~internal) or np.any(left[internal]<=idx[internal]) or np.any(right[internal]<=idx[internal]) or np.any(left[internal]>=n) or np.any(right[internal]>=n) or np.any((f[internal]<0)|(f[internal]>=x.shape[1])):raise ValueError('Invalid forest topology')
            if kind=='binary_classification' and np.any((v<0)|(v>1)):raise ValueError('Invalid leaf probabilities')
            nodes=np.zeros(len(x),dtype=int)
            for _ in range(11):
                active=np.flatnonzero(internal[nodes])
                if not len(active):break
                k=nodes[active];nodes[active]=np.where(x[active,f[k]].astype(float)<=th[k],left[k],right[k])
            if np.any(internal[nodes]):raise ValueError('Forest traversal exceeded maximum depth')
            pred+=v[nodes]
        pred/=len(trees)
    else:raise ValueError('Unknown frozen estimator')
    return _finite(pred)
