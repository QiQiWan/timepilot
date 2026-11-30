"""Fixed, bounded training-only numerical preprocessing recipes.

These recipes consume signed numerical X after its PIT compiler, never raw
assets or Y. The same fitted sklearn pipeline transforms validation/test X.
"""
from __future__ import annotations
import numpy as np

RECIPES={
    'robust': {'title':'稳健缩放','fit_scope':'training_fold_only','unit_rule':'numeric X mapped to dimensionless scale','parameters':{'quantile_range':[25,75]},'uses_y':False},
    'yeo_johnson': {'title':'Yeo–Johnson','fit_scope':'training_fold_only','unit_rule':'standardize numerical X before power transform; statistical coordinates only','parameters':{'method':'yeo-johnson','standardize':True},'uses_y':False},
    'pca95': {'title':'PCA 95%','fit_scope':'training_fold_only','unit_rule':'standardized numerical X, dimensionless components','parameters':{'n_components':0.95,'svd_solver':'full'},'uses_y':False},
}


def steps(recipe, train):
    from sklearn.preprocessing import StandardScaler, RobustScaler, PowerTransformer
    from sklearn.decomposition import PCA
    if recipe not in RECIPES:raise ValueError('Unknown fold preprocessing recipe')
    if len(train)<16 or train.shape[1]>16 or len(train)>20000:
        raise ValueError('Preprocessing recipe exceeds 16–20000 rows / 16 features budget')
    if not np.isfinite(train[~np.isnan(train)]).all() or np.isnan(train).all(axis=0).any():
        raise ValueError('Preprocessing needs at least one finite training observation per feature')
    if recipe=='robust':return [('robustscaler',RobustScaler(quantile_range=(25,75)))]
    # Dimensionless input for the nonlinear transform / component analysis.
    # Reject degenerate inputs rather than silently change candidate behavior.
    if recipe=='yeo_johnson':
        if any(len(np.unique(c[np.isfinite(c)]))<3 for c in train.T):
            raise ValueError('Yeo-Johnson requires at least three distinct training values in each feature')
        return [('standardscaler',StandardScaler()),('powertransformer',PowerTransformer(method='yeo-johnson',standardize=True))]
    if train.shape[1]<2 or not any(len(np.unique(c[np.isfinite(c)]))>1 for c in train.T):
        raise ValueError('PCA requires multiple features and nonconstant training data')
    return [('standardscaler',StandardScaler()),('pca',PCA(n_components=.95,svd_solver='full'))]


def receipt(model, recipe, train, names):
    """Actual fitted parameters, not values recomputed from evaluation X."""
    import hashlib
    if recipe not in RECIPES:raise ValueError('Unknown preprocessing recipe')
    state={}
    for name,step in list(model.named_steps.items())[:-1]:
        values={}
        for attr in ('statistics_','center_','mean_','scale_','var_','lambdas_','components_','explained_variance_ratio_','n_components_'):
            if hasattr(step,attr):
                a=np.asarray(getattr(step,attr),dtype=float)
                if not np.isfinite(a).all():raise ValueError('Nonfinite fitted preprocessing parameter')
                values[attr]=a.tolist()
        # PowerTransformer's fitted standardization is part of actual state.
        if name=='powertransformer' and hasattr(step,'_scaler'):
            values['output_mean']=step._scaler.mean_.tolist();values['output_scale']=step._scaler.scale_.tolist()
        state[name]=values
    a=np.asarray(train,dtype='<f8').copy(order='C');a[np.isnan(a)]=np.nan
    return {'recipe':recipe,'fit_scope':'training_fold_only','input_features':list(names),'training_rows':len(train),
            'train_x_sha256':hashlib.sha256(a.tobytes()).hexdigest(),'fitted_parameters':state,
            'output_features':int(model[-1].n_features_in_)}
