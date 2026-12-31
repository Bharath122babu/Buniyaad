"""Local conversation and objective persistence. No scheduler or memory agent."""
from contextlib import contextmanager
import json, os, sqlite3, time, uuid, hashlib
from pathlib import Path
from .sessions import data_root

FINAL = {'answered','completed','incomplete','cancelled'}

class ConversationStore:
    def __init__(self, root=None):
        self.root = Path(root) if root is not None else data_root()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.root / 'conversations.sqlite3'
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600); os.close(fd)
        with self.connection() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS conversations (
              id TEXT PRIMARY KEY, workspace TEXT NOT NULL, title TEXT NOT NULL,
              created REAL NOT NULL, updated REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS messages (
              seq INTEGER PRIMARY KEY AUTOINCREMENT, conversation TEXT NOT NULL REFERENCES conversations(id),
              role TEXT NOT NULL, content TEXT NOT NULL, status TEXT, environment TEXT);
            CREATE TABLE IF NOT EXISTS runs (
              id TEXT PRIMARY KEY, conversation TEXT NOT NULL REFERENCES conversations(id),
              objective TEXT NOT NULL, status TEXT NOT NULL, started REAL NOT NULL,
              ended REAL, checkpoint TEXT, parent TEXT REFERENCES runs(id));
            CREATE UNIQUE INDEX IF NOT EXISTS active_run ON runs(conversation) WHERE status='running';
            CREATE TABLE IF NOT EXISTS events (
              seq INTEGER PRIMARY KEY AUTOINCREMENT, run TEXT NOT NULL REFERENCES runs(id),
              kind TEXT NOT NULL, payload TEXT NOT NULL, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS results (
              id TEXT PRIMARY KEY, run TEXT NOT NULL REFERENCES runs(id),
              payload TEXT NOT NULL, sha256 TEXT NOT NULL, bytes INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS results_scope ON results(run);
            CREATE INDEX IF NOT EXISTS messages_scope ON messages(conversation,seq);
            CREATE INDEX IF NOT EXISTS runs_scope ON runs(conversation,started);
            CREATE INDEX IF NOT EXISTS events_scope ON events(run,seq);
            ''')
    @contextmanager
    def connection(self):
        db=sqlite3.connect(self.path,timeout=5)
        db.row_factory=sqlite3.Row; db.execute('PRAGMA foreign_keys=ON'); db.execute('PRAGMA synchronous=FULL')
        try:
            with db: yield db
        finally: db.close()
    @staticmethod
    def scope(workspace):
        return os.path.normcase(str(Path(workspace).resolve())) if workspace else ''
    @staticmethod
    def overlaps(first, second):
        if not first or not second:
            return False
        try:
            common = os.path.commonpath((first, second))
            return common in (first, second)
        except ValueError:  # Different Windows drives.
            return False
    @staticmethod
    def _require(db, conversation, scope):
        row=db.execute('SELECT id FROM conversations WHERE id=? AND workspace=?',(conversation,scope)).fetchone()
        if not row: raise ValueError('Conversation is not in this workspace')
    def create(self,workspace=None):
        ident=uuid.uuid4().hex; now=time.time()
        with self.connection() as db:
            db.execute('INSERT INTO conversations VALUES (?,?,?,?,?)',(ident,self.scope(workspace),'New conversation',now,now))
        return ident
    def list(self,workspace=None):
        with self.connection() as db:
            return [dict(r) for r in db.execute('SELECT id,title,updated FROM conversations WHERE workspace=? ORDER BY updated DESC,id',(self.scope(workspace),))]
    def history(self,conversation,workspace=None,limit=100):
        with self.connection() as db:
            self._require(db,conversation,self.scope(workspace))
            rows=db.execute('SELECT role,content,status,environment FROM messages WHERE conversation=? ORDER BY seq DESC LIMIT ?',(conversation,max(1,min(1000,int(limit))))).fetchall()
            return [dict(r) for r in reversed(rows)]
    def latest(self,conversation,workspace=None):
        with self.connection() as db:
            self._require(db,conversation,self.scope(workspace))
            row=db.execute('SELECT id,objective,status,checkpoint FROM runs WHERE conversation=? ORDER BY started DESC,rowid DESC LIMIT 1',(conversation,)).fetchone()
            if not row: return None
            item=dict(row); item['checkpoint']=json.loads(item['checkpoint']) if item['checkpoint'] else None
            return item
    def begin(self,conversation,objective,workspace=None,parent=None,recover_running=False):
        if not isinstance(objective,str) or not objective.strip(): raise ValueError('Objective is required')
        ident=uuid.uuid4().hex; now=time.time()
        with self.connection() as db:
            inherited=None
            db.execute('BEGIN IMMEDIATE'); self._require(db,conversation,self.scope(workspace))
            active=db.execute("SELECT id FROM runs WHERE conversation=? AND status='running'",(conversation,)).fetchone()
            if active:
                if not recover_running or active['id']!=parent: raise ValueError('An unfinished run exists; resume explicitly after confirming it is no longer executing')
                self._mark_unknown(db,parent)
                db.execute("UPDATE runs SET status='incomplete',ended=? WHERE id=?",(now,parent))
            # A second chat must not mutate the same workspace while its first run is active.
            active_scopes=db.execute("SELECT c.workspace FROM runs r JOIN conversations c ON c.id=r.conversation WHERE r.status='running'").fetchall()
            if workspace and any(self.overlaps(self.scope(workspace), row['workspace']) for row in active_scopes):
                raise ValueError('Another conversation has an active run in this workspace. Finish or recover it first.')
            if parent:
                row=db.execute('SELECT objective,status,checkpoint FROM runs WHERE id=? AND conversation=?',(parent,conversation)).fetchone()
                if not row or row['status'] not in ('incomplete','cancelled') or row['objective']!=objective or not row['checkpoint']: raise ValueError('Invalid resume source')
                inherited=row['checkpoint']
            db.execute('INSERT INTO runs(id,conversation,objective,status,started,parent,checkpoint) VALUES(?,?,?,?,?,?,?)',(ident,conversation,objective,'running',now,parent,inherited))
            if not parent: db.execute('INSERT INTO messages(conversation,role,content) VALUES(?,?,?)',(conversation,'user',objective))
            db.execute("UPDATE conversations SET updated=?,title=CASE WHEN title='New conversation' THEN ? ELSE title END WHERE id=?",(now,' '.join(objective.split())[:80],conversation))
        return ident
    def validate_execution(self,run,objective,workspace):
        with self.connection() as db:
            row=db.execute('SELECT r.objective,r.status,c.workspace FROM runs r JOIN conversations c ON r.conversation=c.id WHERE r.id=?',(run,)).fetchone()
            if not row or row['status']!='running' or row['objective']!=objective or row['workspace']!=self.scope(workspace):
                raise ValueError('Run objective or workspace does not match the persisted execution')
    def checkpoint(self,run,item):
        raw=json.dumps(item,ensure_ascii=False,allow_nan=False)
        if len(raw.encode())>100000: raise ValueError('Checkpoint exceeds size limit')
        with self.connection() as db:
            if db.execute("UPDATE runs SET checkpoint=? WHERE id=? AND status='running'",(raw,run)).rowcount!=1: raise ValueError('Run is not active')
    def event(self,run,event):
        # Metadata only; full observations are stored separately with run-scoped references.
        fields={'kind','environment','requirement','step','tool','status','model','message','steps','call_id','batch_id','snapshot_id','provider_call_id','output_ref','task_spec','tool_catalog','request_id'}
        item={k:v for k,v in event.items() if k in fields}
        if 'message' in item: item['message']=str(item['message'])[:300]
        result=event.get('result',{})
        if isinstance(result,dict): item['result']={k:v for k,v in result.items() if k in ('path','revision','changed','passed','test_count','exit_code','source_id')}
        if isinstance(result,dict) and isinstance(result.get('files'),list):
            item['result']['files']=[{k:v for k,v in f.items() if k in ('path','revision','changed')} for f in result['files'] if isinstance(f,dict)]
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute("SELECT 1 FROM runs WHERE id=? AND status='running'",(run,)).fetchone():
                raise ValueError('Run is not active')
            raw=json.dumps(item,ensure_ascii=False,allow_nan=False)
            cursor=db.execute('INSERT INTO events(run,kind,payload,created) VALUES(?,?,?,?)',(run,str(item.get('kind','unknown')),raw,time.time()))
            return dict(json.loads(raw),seq=cursor.lastrowid,run_id=run)
    def events(self,run,conversation,workspace=None,after=0,limit=200):
        with self.connection() as db:
            self._require(db,conversation,self.scope(workspace))
            if not db.execute('SELECT 1 FROM runs WHERE id=? AND conversation=?',(run,conversation)).fetchone(): raise ValueError('Run is not in this conversation')
            return [dict(json.loads(r['payload']),seq=r['seq'],run_id=run) for r in db.execute('SELECT seq,payload FROM events WHERE run=? AND seq>? ORDER BY seq LIMIT ?',(run,after,max(1,min(1000,int(limit)))))]
    def save_result(self, run, result):
        raw=json.dumps(result,ensure_ascii=False,allow_nan=False)
        encoded=raw.encode('utf-8')
        ident=uuid.uuid4().hex
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute("SELECT 1 FROM runs WHERE id=? AND status='running'",(run,)).fetchone():
                raise ValueError('Run is not active')
            total=db.execute('SELECT COALESCE(SUM(bytes),0) FROM results WHERE run=?',(run,)).fetchone()[0]
            if len(encoded)>2_000_000 or total+len(encoded)>16_000_000:
                raise ValueError('Durable result quota exceeded; inspect workspace before retrying')
            db.execute('INSERT INTO results VALUES(?,?,?,?,?)',(ident,run,raw,hashlib.sha256(encoded).hexdigest(),len(encoded)))
        return ident
    def raw_result(self, run, ref):
        with self.connection() as db:
            row=db.execute('SELECT payload,sha256 FROM results WHERE id=? AND run=?',(ref,run)).fetchone()
        if row is None: raise ValueError('Unknown result reference for this run')
        if hashlib.sha256(row['payload'].encode('utf-8')).hexdigest()!=row['sha256']:
            raise ValueError('Stored result failed integrity check')
        return row['payload']
    def result(self, run, ref, conversation, workspace=None):
        with self.connection() as db:
            self._require(db,conversation,self.scope(workspace))
            if not db.execute('SELECT 1 FROM runs WHERE id=? AND conversation=?',(run,conversation)).fetchone():
                raise ValueError('Run is not in this conversation')
        return json.loads(self.raw_result(run,ref))
    @staticmethod
    def _mark_unknown(db,run):
        pending={}
        for row in db.execute('SELECT kind,payload FROM events WHERE run=? ORDER BY seq',(run,)):
            event=json.loads(row['payload']); key=(event.get('batch_id'),event.get('call_id'))
            if row['kind']=='tool_started': pending[key]=event
            elif row['kind'] in ('tool','error','tool_unknown','tool_cancelled'): pending.pop(key,None)
        settled=[]
        for event in pending.values():
            item={**event,'kind':'tool_unknown','status':'unknown','message':'Interrupted after tool start; inspect actual workspace before retrying.'}
            cursor=db.execute('INSERT INTO events(run,kind,payload,created) VALUES(?,?,?,?)',(run,'tool_unknown',json.dumps(item),time.time()))
            settled.append(dict(item,seq=cursor.lastrowid,run_id=run))
        return settled
    def mark_unknown(self,run):
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            return self._mark_unknown(db,run)
    def finish(self,run,outcome):
        if outcome.status not in FINAL: raise ValueError('Invalid final status')
        now=time.time()
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute("SELECT conversation FROM runs WHERE id=? AND status='running'",(run,)).fetchone()
            if not row: raise ValueError('Run is not active')
            cid=row['conversation']
            db.execute('UPDATE runs SET status=?,ended=? WHERE id=?',(outcome.status,now,run))
            db.execute('INSERT INTO messages(conversation,role,content,status,environment) VALUES(?,?,?,?,?)',(cid,'assistant',outcome.answer,outcome.status,outcome.environment))
            db.execute('UPDATE conversations SET updated=? WHERE id=?',(now,cid))
            item={'kind':'outcome','status':outcome.status,'environment':outcome.environment,'steps':outcome.steps}
            cursor=db.execute('INSERT INTO events(run,kind,payload,created) VALUES(?,?,?,?)',(run,'outcome',json.dumps(item),now))
            return dict(item,seq=cursor.lastrowid,run_id=run)
