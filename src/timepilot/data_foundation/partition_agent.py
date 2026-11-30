"""Bounded read-only agent planning. User supplies the immutable split and feature request.
Provider receives only counts and policy IDs. No arbitrary arguments or write tools.
"""
from pydantic import Field
from .contracts import Strict, FoundationError, content_sha
from .partition_training import PartitionTrainRequest, PartitionTraining, _input, preview_split_membership, candidate_budget

class PartitionAgentPlan(Strict):
    request: PartitionTrainRequest
    max_candidate_evaluations: int=Field(default=44,ge=1,le=110)
    use_llm: bool=False
    max_llm_calls: int=Field(default=3,ge=1,le=3)


def plan(service,pid,aid,q,gateway=None):
    PartitionTraining(service)._actor(pid)
    req=q.request;_,d,_=_input(service,pid,aid,req)
    policies={}
    advanced=bool(req.rolling_starts or req.holdout_entities)
    budget=min(q.max_candidate_evaluations,req.max_candidate_evaluations or q.max_candidate_evaluations)
    for mode,strategy in [('ridge','pearson'),('auto','pearson'),('auto','multi_strategy')]:
        if mode=='ridge' and advanced:continue
        n=candidate_budget(mode,strategy,len(req.alphas),len(req.rolling_starts),req.holdout_entities)
        if n<=budget:policies[mode+'_'+strategy]={'mode':mode,'feature_strategy':strategy,'candidate_evaluation_upper_bound':n}
    if not policies:raise FoundationError('No registered policy fits requested experiment budget and split')
    preferred=req.mode+'_'+req.feature_strategy
    fallback=preferred if preferred in policies else next(reversed(policies))
    evidence={};trace=[];calls=0;chosen=None;reason=None
    def inspect(name):
        if name=='inspect_asset':
            result={'rows':d['rows'],'feature_count':len(req.features),'partitions':len(d['partitions'])}
        elif name=='inspect_membership':
            p=preview_split_membership(service,pid,aid,req)
            # No dates or entity identifiers are sent to external model.
            result={'folds':[{k:v for k,v in x.items() if k not in ('train_before','validation_before')} for x in p['folds']], 'entity_groups':p['entity_groups'],'numeric_values_parsed':0}
        else:raise FoundationError('Unregistered read tool')
        evidence[name]=result;trace.append({'tool':name,'status':'completed','evidence_sha256':content_sha(result)})
    if q.use_llm and gateway is not None:
        while calls<q.max_llm_calls:
            available=[x for x in ('inspect_asset','inspect_membership') if x not in evidence]
            try:
                calls+=1;step=gateway.propose_partition_agent_step({'policies':policies,'budget':budget,'available_read_tools':available,'evidence':evidence,'preferred_policy':preferred})
                if not isinstance(step,dict):raise ValueError('Invalid response')
                if set(step)=={'tool'} and step['tool'] in available:pass
                elif set(step)=={'policy'} and not available and step['policy'] in policies:
                    chosen=step['policy'];break
                else:raise ValueError('Invalid or unauthorized tool/policy')
            except (ValueError,RuntimeError,TypeError,KeyError,AttributeError):
                reason='provider_unavailable_or_invalid_response';break
            # Local evidence errors propagate; they cannot be disguised as a fallback.
            inspect(step['tool'])
        if chosen is None and reason is None:reason='llm_call_budget_exhausted'
    elif q.use_llm:reason='gateway_unavailable'
    for tool in ('inspect_asset','inspect_membership'):
        if tool not in evidence:inspect(tool)
    policy=policies[chosen or fallback]
    request=PartitionTrainRequest.model_validate({**req.model_dump(mode='json'),'mode':policy['mode'],'feature_strategy':policy['feature_strategy'],'max_candidate_evaluations':budget,'confirm':False}).model_dump(mode='json')
    doc={'request':request,'policy':chosen or fallback,'candidate_evaluation_upper_bound':policy['candidate_evaluation_upper_bound'],'budget':budget,'llm_calls':calls,'max_llm_calls':q.max_llm_calls,'source':'llm' if chosen else 'deterministic','fallback_reason':reason,'trace':trace,'evidence':evidence,'writes_performed':0,'next_action':'explicit user-confirmed development submission; final evaluation requires separate confirmation'}
    return {'plan':doc,'plan_sha256':content_sha(doc)}
