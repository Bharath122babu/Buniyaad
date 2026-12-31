"""Small deterministic harness contracts; no additional model or planning loop."""
from dataclasses import dataclass, replace
from types import MappingProxyType
from copy import deepcopy
import json, uuid
from jsonschema import Draft202012Validator

FINISH = {'type':'object','properties':{'answer':{'type':'string','minLength':1},'references':{'type':'array','items':{'type':'string'}},'blocked':{'type':'boolean'}},'required':['answer','references','blocked'],'additionalProperties':False}

def validate(schema, value):
    from .runtime import ToolFault
    err=next(Draft202012Validator(schema).iter_errors(value),None)
    if err is not None:
        path='.'.join(map(str,err.absolute_path)) or '$'
        # Do not reflect raw argument values (may contain confidential text).
        raise ToolFault(f'Schema validation failed at {path}: {err.validator}')

class ToolSnapshot:
    def __init__(self, tools):
        self.id=uuid.uuid4().hex
        self.tools=MappingProxyType({name:replace(t,properties=deepcopy(t.properties),output_schema=deepcopy(t.output_schema)) for name,t in tools.items()})
        self.schemas={name:deepcopy(t.schema()) for name,t in self.tools.items()}
        self.schemas['finish']=deepcopy(FINISH)
        for schema in self.schemas.values(): Draft202012Validator.check_schema(schema)
    def action_schema(self):
        return {'type':'object','anyOf':[{'type':'object','properties':{'action':{'type':'string','enum':[name]},'arguments':schema},'required':['action','arguments'],'additionalProperties':False} for name,schema in self.schemas.items()]}
    def check(self,name,args):
        from .runtime import ToolFault
        if name not in self.schemas: raise ToolFault('Tool not available in this environment')
        try: json.dumps(args,allow_nan=False)
        except (TypeError,ValueError): raise ToolFault("Arguments are not finite JSON values")
        validate(self.schemas[name],args)

class NativeAction(dict):
    """Backward-compatible action envelope with original provider call metadata."""
    def __init__(self,name,args,call_id=None):
        super().__init__(action=name,arguments=args); self.call_id=call_id
        self.batch=None; self.message=None

@dataclass(frozen=True)
class Observation:
    call_id: str
    tool: str
    status: str
    result: dict
    def wire(self):
        return {'call_id':self.call_id,'tool':self.tool,'status':self.status,'result':self.result}

class ResultStore:
    """Run-local bounded observations. Not a memory system; discarded at end of run."""
    def __init__(self): self.items={}; self.size=0
    @staticmethod
    def describe(result, key):
        raw=json.dumps(result,ensure_ascii=False,allow_nan=False)
        if len(raw)<=7000: return result
        return {**{k:v for k,v in result.items() if k in ('path','revision','source_id','next_start','next_offset','next_text_offset','passed','exit_code','test_count')},'preview':raw[:3500],'truncated':True,'output_ref':key,'length':len(raw),'note':'Use read_result to retrieve more of this observation. Upstream tool truncation may still apply.'}
    def preview(self,result):
        raw=json.dumps(result,ensure_ascii=False,allow_nan=False)
        if len(raw)<=7000: return result
        if self.size+len(raw)>2_000_000:
            return {'preview':raw[:3500],'truncated':True,'note':'Run result storage limit exceeded; re-read source or narrow tool request.'}
        key=uuid.uuid4().hex; self.items[key]=raw; self.size+=len(raw)
        return self.describe(result,key)
    def read(self,output_ref,offset=0,count=4000):
        from .runtime import ToolFault
        if output_ref not in self.items: raise ToolFault('Unknown result reference for this run')
        if not 0<=offset<=len(self.items[output_ref]) or not 1<=count<=4000: raise ToolFault('Invalid result range')
        raw=self.items[output_ref]; end=min(len(raw),offset+count)
        return {'text':raw[offset:end],'next_offset':end if end<len(raw) else None,'length':len(raw)}

PLAYBOOKS={
 'general':'Answer directly when no workspace action is required. Distinguish reasoning from observed facts.',
 'coding':'Inspect relevant files and reproduce failures where possible. Apply minimal edits, inspect changed revisions, run appropriate verification and explain remaining limitations. Never equate syntax validity with behavioral success.',
 'research':'Retrieve candidate sources, read actual passages, compare evidence, cite exact source IDs, create requested artifacts, and disclose missing or conflicting evidence.'}
