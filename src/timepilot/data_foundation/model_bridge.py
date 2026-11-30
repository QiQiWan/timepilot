"""v0.41.1: verified TaskView -> ordinary supervised ModelTask, without re-upload.

The compiled table is a pinned source. Every ModelTask read verifies the
TaskView manifest, source bundle, original files and current project access.
No approval, training or implied prediction skill is granted by a suggestion.
"""
from __future__ import annotations

import csv
import json
import math
from datetime import datetime, timezone
from collections import Counter

from .contracts import FoundationError, ViewModelRequest, content_sha
from timepilot.model_task_spec import (ModelTaskInput, TargetRole, FeatureRole,
    TemporalRole, ValidationRole, ApproveModelTask)
from .service import utcnow, json_text, hash_file


class TaskViewModelBridge:
    RESERVED = frozenset({'sample_id','source_row','entity_id','decision_at',
                          'target_at','feature_available_at','label_mature_at','target'})

    def __init__(self, foundation, tasks, runs):
        self.foundation, self.tasks, self.runs = foundation, tasks, runs
        self.catalog = foundation.catalog
        with self.catalog._lock, self.catalog._db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS df_view_model_links(
                project_id TEXT NOT NULL, view_id TEXT NOT NULL,
                request_sha256 TEXT NOT NULL, task_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY(project_id,view_id,request_sha256))''')

    def _verified(self, pid, view_id):
        verified = self.foundation.view(pid, view_id)
        if verified.get('requires_recompile'):
            raise FoundationError('Historical target or entity evidence requires a newly compiled TaskView')
        if not {'target','decision_at','feature_available_at','label_mature_at'}.issubset(verified['columns']):
            raise FoundationError('TaskView is missing verified target/time evidence; materialize a new v0.41.1 task view')
        if verified['row_count']<80:
            raise FoundationError('Current tabular model runner needs at least 80 samples and 10 distinct decision times')
        return verified

    def available_features(self, pid, view_id):
        view = self._verified(pid, view_id)
        work=self.foundation.view_path(pid,view_id)
        verified_numeric=[];non_numeric=[];classes=set();distinct_times=set();class_counts=Counter()
        with (work/'data.csv').open(newline='',encoding='utf-8') as stream:
            reader=csv.DictReader(stream)
            if reader.fieldnames!=view['columns']:
                raise FoundationError('Compiled view field order changed')
            groups=Counter()
            valid={c:True for c in reader.fieldnames if c not in self.RESERVED}
            has_numeric={c:False for c in valid}
            first_numbers={};non_constant=set();missing={c:0 for c in valid}
            count=0;missing_label=0;numeric_target=True
            for record in reader:
                count+=1
                distinct_times.add(record['decision_at'])
                if view.get('anchor_kind')!='row_independent':
                    try:
                        decision=datetime.fromisoformat(record['decision_at'].replace('Z','+00:00'))
                        known=datetime.fromisoformat(record['feature_available_at'].replace('Z','+00:00'))
                        if (decision.tzinfo is None or known.tzinfo is None
                                or known.astimezone(timezone.utc)>decision.astimezone(timezone.utc)):
                            raise ValueError('unsafe temporal predictor')
                    except (ValueError,TypeError,AttributeError) as exc:
                        raise FoundationError('Compiled model X has missing, invalid or late field availability') from exc
                if view.get('group_key_confirmed'):
                    groups[record['entity_id']]+=1
                label=record.get('target','').strip()
                if label:
                    classes.add(label)
                    class_counts[label]+=1
                    if not self._is_number(label):numeric_target=False
                else:missing_label+=1
                for name in valid:
                    value=record.get(name)
                    if value is None or not str(value).strip():
                        missing[name]+=1  # Imputed only on the training fold.
                        continue
                    try:
                        number=float(value)
                        if not math.isfinite(number):valid[name]=False
                        else:
                            has_numeric[name]=True
                            if name not in first_numbers:first_numbers[name]=number
                            elif first_numbers[name]!=number:non_constant.add(name)
                    except (ValueError,TypeError):valid[name]=False
        if count!=view['row_count'] or missing_label:
            raise FoundationError('Model target missing or row count mismatch')
        if hash_file(work/'data.csv') != view['data_sha256']:
            raise FoundationError('Compiled model source changed during recommendation scan')
        anchor_kind = view.get('anchor_kind','temporal')
        repeated_groups = anchor_kind=='row_independent' and any(n>1 for n in groups.values())
        if anchor_kind == 'temporal' and len(distinct_times) < 10:
            raise FoundationError('Temporal evaluation needs at least 10 distinct decision times')
        for name,okay in valid.items():
            (verified_numeric if okay and has_numeric[name] else non_numeric).append(name)
        constant=[name for name in verified_numeric if name not in non_constant]
        # This is conservative deterministic guidance, not measured predictive utility.
        selected=sorted((name for name in verified_numeric if name in non_constant),
                        key=lambda name:(missing[name]/max(count,1), verified_numeric.index(name)))[:8]
        if view.get('forecast_contract'):
            suggested_kind='tabular_regression' if numeric_target else None
            explanation='Fixed-horizon observed numeric Y; direct-horizon regression on signed samples, not a sequence-model adapter.'
        elif len(classes)==2:
            suggested_kind='tabular_classification'
            explanation='The signed target contains two distinct observed labels; confirm their business meaning.'
        elif numeric_target and len(classes)>2:
            suggested_kind='tabular_regression'
            explanation='The signed target is numeric with more than two distinct values.'
        else:
            suggested_kind=None
            explanation='Target distribution is not directly supported by the two current tabular adapters.'
        warnings=[]
        if not selected:warnings.append('No nonconstant numeric features are available; review source fields.')
        if len(classes)==2 and min(class_counts.values())<10:
            warnings.append('One target class has fewer than 10 observations; a temporal holdout may be unreliable.')
        if constant:warnings.append('Constant numeric features are excluded from automatic selection.')
        if repeated_groups:warnings.append('Repeated entity IDs: group K-fold is mandatory to avoid same-entity validation leakage.')
        positive='1' if suggested_kind=='tabular_classification' and classes=={'0','1'} else ''
        negative='0' if suggested_kind=='tabular_classification' and classes=={'0','1'} else ''
        recommendation={
            'task_kind':suggested_kind,'reason':explanation,
            'numeric_features':selected,
            'validation_kind':('group_kfold' if repeated_groups else
                                ('stratified_kfold' if suggested_kind=='tabular_classification' else 'kfold'))
                              if anchor_kind=='row_independent' else 'temporal_holdout',
            'positive_values':[positive] if positive else [],
            'negative_values':[negative] if negative else [],
            'requires_label_mapping':suggested_kind=='tabular_classification',
            'requires_confirmation':True,'warnings':warnings,
            'usable_for_current_adapter':bool(selected and suggested_kind),
        }
        profile=[{'name':name,'missing_count':missing[name],
                  'missing_rate':round(missing[name]/count,4),'constant':name in constant}
                 for name in verified_numeric]
        return {'view_id':view_id,'source_asset_id':'dfv_'+view_id,
                'recommendation':recommendation,'numeric_feature_profile':profile,
                'constant_numeric_features':constant,
                'binary_target_counts':dict(sorted(class_counts.items())) if len(classes)==2 else {},
                'source_sha256':view['data_sha256'],'row_count':count,
                'distinct_decision_times':len(distinct_times),
                'numeric_features':verified_numeric,'unusable_features':non_numeric,
                'target_values':sorted(classes)[:16],
                'target_distinct_count':len(classes),'numeric_target':numeric_target,
                'default_validation':recommendation['validation_kind'],
                'forecast_contract':view.get('forecast_contract'),'field_visibility_contract':view.get('field_visibility_contract',{}),
                'anchor_kind':anchor_kind,'group_key_confirmed':view.get('group_key_confirmed',False),
                'repeated_entity_groups':repeated_groups,'distinct_entity_groups':len(groups),
                'availability_review':view.get('availability_review'),
                'requires_manual_confirmation':True,
                'notice':'Only numeric X values enter the existing tabular runner; time/identity/evidence columns are reserved.'}

    def latest_task(self, pid, view_id):
        """Read the last project-scoped task linked to a signed view without starting a run."""
        self._verified(pid, view_id)
        with self.catalog._db() as db:
            row=db.execute("SELECT task_id FROM df_view_model_links "
                "WHERE project_id=? AND view_id=? ORDER BY rowid DESC LIMIT 1",
                (pid,view_id)).fetchone()
        if not row:
            return {'status':'none','view_id':view_id,'model_task_id':None}
        item=self.tasks.get(pid,row['task_id'])
        if item.get('source_state')!='current':
            raise FoundationError('Saved model task source became stale')
        runs=self.runs.list(pid,item['task_id'],limit=1) if self.runs is not None else []
        last=runs[0] if runs else None
        run=None if last is None else {
            'run_id':last['run_id'], 'state':last['state'],
            'effective_state':last['effective_state'],
            'error_code':last.get('error_code'),
            'error_message':last.get('error_message'),
            'primary_metric':(last.get('result') or {}).get('primary_metric'),
            'best_observed_model':(last.get('result') or {}).get('best_observed_model'),
            'summary':(last.get('result') or {}).get('summary'),
            'metric_scope':(last.get('result') or {}).get('metric_scope'),
        }
        return {'status':item['status'], 'view_id':view_id,
                'model_task_id':item['task_id'], 'task':item,
                'preflight':None, 'run':run, 'reused':True}

    def evaluation(self, pid, view_id, *, offset=0, limit=12, sample_id=None):
        """Read signed per-sample and per-fold evidence without retraining."""
        from .evaluation import compile_evaluation
        if not 0 <= offset <= 60000 or not 1 <= limit <= 50:
            raise FoundationError('Evaluation pagination must use offset 0..60000 and limit 1..50')
        if sample_id is not None and (len(sample_id) != 32 or any(c not in '0123456789abcdef' for c in sample_id)):
            raise FoundationError('Invalid evaluation sample_id')
        view = self._verified(pid, view_id)
        latest = self.latest_task(pid, view_id)
        if latest['status'] == 'none':
            return {'status':'no_task','view_id':view_id,'requires_training':True}
        if not latest.get('run'):
            return {'status':'not_started','view_id':view_id,
                    'task_id':latest['model_task_id'],'requires_training':True}
        run_id = latest['run']['run_id']
        run = self.runs.get(pid, run_id)
        if run['effective_state'] != 'succeeded':
            return {'status':run['effective_state'], 'view_id':view_id,
                    'task_id':latest['model_task_id'],'run_id':run_id,
                    'requires_training':run['effective_state'] not in ('queued','running')}
        path, asset = self.runs.predictions.verified_csv_file(pid, latest['model_task_id'], run_id)
        task = self.tasks.get(pid, latest['model_task_id'])
        return compile_evaluation(view=view, view_path=self.foundation.view_path(pid, view_id),
                                  run=run, task=task, prediction_path=path,
                                  prediction_asset=asset, offset=offset,
                                  limit=limit, sample_id=sample_id)

    def register_task(self, pid, view_id, request:ViewModelRequest):
        self.catalog.writable(pid)
        advice=self.available_features(pid,view_id)
        static=advice['anchor_kind']=='row_independent'
        if advice.get('forecast_contract') and (request.task_kind!='tabular_regression' or request.validation_kind not in ('temporal_holdout','rolling_origin')):
            raise FoundationError('Fixed-horizon direct regression requires forward temporal holdout or rolling origin')
        if static:
            if request.validation_kind not in ('kfold','stratified_kfold','group_kfold'):
                raise FoundationError('Independent rows cannot claim temporal/device transfer validation')
            if advice['repeated_entity_groups'] and request.validation_kind!='group_kfold':
                raise FoundationError('Repeated entity IDs require group_kfold to avoid group leakage')
            if request.validation_kind=='group_kfold' and not advice['group_key_confirmed']:
                raise FoundationError('Group K-fold requires a reviewed entity key')
        elif request.validation_kind not in ('temporal_holdout','rolling_origin','leave_month_out','leave_device_out'):
            raise FoundationError('Temporal samples require a forward or device/month holdout protocol')
        if request.validation_kind=='leave_device_out' and (not advice['group_key_confirmed'] or advice['distinct_entity_groups']<2):
            raise FoundationError('Device holdout requires at least two reviewed entity groups')
        if request.validation_kind=='stratified_kfold' and request.task_kind!='tabular_classification':
            raise FoundationError('Stratified folds require a classification target')
        wrong=sorted(set(request.features)-set(advice['numeric_features']))
        if wrong:
            raise FoundationError('Unverified/non-numeric/potentially unsafe X: '+', '.join(wrong))
        if request.task_kind=='tabular_regression':
            if not advice['numeric_target']:
                raise FoundationError('Regression requires a fully numeric Y')
        else:
            actual=set(advice['target_values'])
            if actual != set(request.positive_values)|set(request.negative_values) or advice['target_distinct_count']!=2:
                raise FoundationError('Classification label mapping must cover exactly two observed values')
        key=content_sha({'view_id':view_id,'request':request.model_dump(mode='json')})
        with self.catalog._lock:
            with self.catalog._db() as db:
                existing=db.execute('''SELECT task_id FROM df_view_model_links
                    WHERE project_id=? AND view_id=? AND request_sha256=?''',(pid,view_id,key)).fetchone()
            if existing:
                item=self.tasks.get(pid,existing['task_id'])
                if item.get('source_state')!='current':
                    raise FoundationError('Saved model task source became stale')
                return {'view_id':view_id,'model_task_id':item['task_id'],
                        'status':item['status'],'reused':True,
                        'task':item,'preflight':None,'run':None}
            spec=ModelTaskInput(
                name=request.name,asset_id='dfv_'+view_id,version_id='base',
                business_goal='Evaluated on a signed task view; target and X reviewed by user',
                task_kind=request.task_kind,
                target=TargetRole(column='target',positive_values=request.positive_values,
                                  negative_values=request.negative_values),
                features=[FeatureRole(column=name,role='static') for name in request.features],
                time=(TemporalRole(entity_columns=['entity_id'] if
                                   request.validation_kind=='group_kfold' else [],timezone='UTC')
                      if static else TemporalRole(event_time_column='decision_at',
                    decision_time_column='decision_at',label_available_at_column='label_mature_at',
                    feature_available_at_column='feature_available_at',timezone='UTC',
                    entity_columns=['entity_id'] if advice['group_key_confirmed'] else [])),
                validation=ValidationRole(kind=request.validation_kind,
                                          folds=request.folds,gap=0))
            task=self.tasks.create(pid,spec)
            with self.catalog._db() as db:
                db.execute('''INSERT OR IGNORE INTO df_view_model_links
                    (project_id,view_id,request_sha256,task_id,created_at)
                    VALUES(?,?,?,?,?)''',(pid,view_id,key,task['task_id'],utcnow()))
        preflight=self.tasks.preflight(pid,task['task_id'])
        result={'view_id':view_id,'model_task_id':task['task_id'],'reused':False,
                'task':self.tasks.get(pid,task['task_id']), 'preflight':preflight,'run':None,
                'status':'review_required'}
        if request.queue_after_approval:
            if not preflight['ready']:
                result['status']='blocked'
                return result
            approval=self.tasks.approve(pid,task['task_id'],ApproveModelTask(
                expected_revision=task['revision'],confirm_target=request.confirm_target,
                confirm_feature_availability=request.confirm_availability,
                confirm_split=request.confirm_split))
            result['task']=approval
            result['run']=self.runs.submit(pid,task['task_id'])
            result['status']='queued'
        elif preflight['ready']:
            result['status']='ready_for_review'
        return result

    @staticmethod
    def _is_number(value):
        try:return math.isfinite(float(value))
        except (ValueError,TypeError):return False
