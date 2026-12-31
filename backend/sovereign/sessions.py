"""Small local run history: per-workspace JSONL, no context compaction or automatic action replay."""
import hashlib,json,os,time,uuid
from pathlib import Path

def data_root():
    if os.name=='nt': base=Path(os.environ.get('LOCALAPPDATA',Path.home()/'AppData/Local'))
    else: base=Path(os.environ.get('XDG_STATE_HOME',Path.home()/'.local/state'))
    return base/'sovereign'

class RunJournal:
    def __init__(self,workspace=None,root=None):
        self.root=Path(root) if root is not None else data_root()
        key=os.path.normcase(str(Path(workspace).resolve())) if workspace else 'general'
        self.directory=self.root/'runs'/hashlib.sha256(key.encode()).hexdigest()[:24]
        self.directory.mkdir(parents=True,exist_ok=True,mode=0o700)
        self.path=self.directory/(uuid.uuid4().hex+'.jsonl')
        self._file=self.path.open('x',encoding='utf-8'); self._file.close()
        try: self.path.chmod(0o600)
        except OSError: pass
    def record(self,event):
        # Never write raw tool payloads, model thinking, file contents or prompts here.
        allowed={'kind','environment','requirement','step','tool','message','status','steps','result','model','call_id','batch_id','snapshot_id','provider_call_id'}
        item={k:v for k,v in event.items() if k in allowed}
        if 'result' in item:
            item['result']={k:v for k,v in item['result'].items() if k in ('path','revision','changed','passed','test_count','exit_code','source_id','truncated','next_offset')}
        if 'message' in item: item['message']=str(item['message'])[:300]
        item['time']=time.time()
        with self.path.open('a',encoding='utf-8') as out:
            out.write(json.dumps(item,ensure_ascii=False)+'\n');out.flush()

class SessionCheckpoint:
    """Last task per workspace. Resume from verified file revisions, never replay actions."""
    def __init__(self,workspace=None,root=None):
        base=Path(root) if root is not None else data_root()
        key=os.path.normcase(str(Path(workspace).resolve())) if workspace else 'general'
        self.directory=base/'checkpoints';self.directory.mkdir(parents=True,exist_ok=True,mode=0o700)
        self.path=self.directory/(hashlib.sha256(key.encode()).hexdigest()[:24]+'.json')
    def load(self):
        if not self.path.exists(): return None
        if self.path.stat().st_size>100000: raise ValueError('Invalid checkpoint size')
        item=json.loads(self.path.read_text(encoding='utf-8'))
        from .runtime import VALID_REQUIREMENTS
        if not isinstance(item,dict) or item.get('version')!=1 or not isinstance(item.get('objective'),str) or not isinstance(item.get('changed'),dict) or not isinstance(item.get('environment'),str) or item['environment'] not in VALID_REQUIREMENTS or item.get('requirement') not in VALID_REQUIREMENTS[item['environment']]: raise ValueError('Invalid checkpoint')
        if not all(isinstance(k,str) and isinstance(v,str) and len(v)==64 for k,v in item['changed'].items()): raise ValueError('Invalid checkpoint revisions')
        return item if item.get('status') in ('running','cancelled','incomplete') else None
    def save(self,item):
        import tempfile
        raw=json.dumps({'version':1,**item},ensure_ascii=False).encode()
        if len(raw)>100000: raise ValueError('Checkpoint exceeds size limit')
        fd,name=tempfile.mkstemp(dir=self.directory,prefix='.checkpoint-')
        try:
            with os.fdopen(fd,'wb') as out: out.write(raw);out.flush();os.fsync(out.fileno())
            os.replace(name,self.path)
        finally: Path(name).unlink(missing_ok=True)
