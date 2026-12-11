"""V11: conservative UTF-8 byte budget for byte-based tokenizers.
128 token allowance for chat framing; provider-specific overhead must be verified.
No raw conversation history or preferences written to the operational log.
"""
import json
TOTAL=3000
RESERVE=400
INPUT=TOTAL-RESERVE
FRAMING=128

def units(text):
    return len(text.encode('utf-8'))

def build_context(system, current, state, facts, history, strategy='priority'):
    # State is authoritative and never silently dropped. Facts are optional.
    required='Current request:\n'+current+'\nWorkflow state:\n'+json.dumps(state,ensure_ascii=False)
    base=units(system)+units(required)+FRAMING
    if base>INPUT:
        return None, {'input_bound':base,'reply_reserve':RESERVE,'cut':['all_optional','request_rejected'],'budget_status':'rejected','strategy':strategy}
    candidates=[('memory:'+str(i), json.dumps(f,ensure_ascii=False)) for i,f in enumerate(facts)]
    turns=[('history:'+str(i), h) for i,h in reversed(list(enumerate(history)))]
    optional=(candidates+turns) if strategy=='priority' else (turns+candidates)
    selected=[]; cut=[]; size=base
    for label,content in optional:
        block='\n'+label+': '+content
        cost=units(block)
        if size+cost<=INPUT:
            selected.append(block); size+=cost
        else: cut.append(label)
    return required+''.join(selected), {'input_bound':size,'reply_reserve':RESERVE,'cut':cut,'budget_status':'fit','strategy':strategy}
