"""Tabular numerical adapter for existing signed fold workers.

Validation identity and time constraints belong to the approved task executor.
Only the supplied training fold fits preprocessing and estimator parameters.
"""
from __future__ import annotations
import numpy as np

def fit_predict_tabular(train, train_y, valid, kind, family='linear', *, seed=42, return_model=False, preprocessing="default"):
    """Real sklearn estimator, with imputation and scaling fitted on train only."""
    from sklearn.impute import SimpleImputer
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    from sklearn.linear_model import LogisticRegression, Ridge
    from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor
    if kind not in ('regression','binary_classification'):raise ValueError('Unsupported tabular task kind')
    if kind=='binary_classification' and len(np.unique(train_y))<2:
        raise ValueError('训练折没有二分类的全部标签')
    if train.ndim!=2 or valid.ndim!=2 or train.shape[1]!=valid.shape[1]:
        raise ValueError('训练与验证输入矩阵不匹配')
    if train.shape[1]==0:raise ValueError('模型输入不能没有数值特征')
    a=np.where(np.isfinite(train),train,np.nan)
    b=np.where(np.isfinite(valid),valid,np.nan)
    # Constant/all-null raw columns are retained for comparator fairness. The
    # imputer keeps the dimensionality fixed; no valid-fold median is touched.
    imputer=SimpleImputer(strategy='median',keep_empty_features=True)
    if family=='linear':
        estimator=(Ridge(alpha=10.0) if kind=='regression' else
                   LogisticRegression(solver='liblinear',class_weight='balanced',
                                      max_iter=350,random_state=seed))
        if preprocessing=='default':model=make_pipeline(imputer,StandardScaler(),estimator)
        else:
            from sklearn.pipeline import Pipeline
            from .preprocessing import steps
            model=Pipeline([('simpleimputer',imputer),*steps(preprocessing,a),('estimator',estimator)])
    elif family=='forest':
        if preprocessing!='default':raise ValueError('Optional preprocessing candidates are currently linear-only')
        common=dict(n_estimators=75,max_depth=10,min_samples_leaf=4,
                    n_jobs=1,random_state=seed)
        estimator=(RandomForestRegressor(**common) if kind=='regression' else
                   RandomForestClassifier(class_weight='balanced_subsample',**common))
        model=make_pipeline(imputer,estimator)
    else:raise ValueError('未知模型方案：'+str(family))
    model.fit(a,np.asarray(train_y))
    prediction = model.predict(b) if kind=='regression' else model.predict_proba(b)[:,1]
    return (prediction, model) if return_model else prediction

