"""Per-workspace local lexical index; rebuilt explicitly, never downloads embeddings."""
import re,sqlite3,time,threading,os,tempfile,hashlib
from pathlib import Path
from .runtime import ToolFault,Cancelled
from .documents import sections
from .workspace import SOURCE,digest

class SourceIndex:
    def __init__(self,w,root=None):
        from .sessions import data_root
        self.w=w; self.db=None; self.lock=threading.RLock()
        directory=Path(root) if root is not None else data_root()/'knowledge'
        directory.mkdir(parents=True,exist_ok=True,mode=0o700)
        key=hashlib.sha256(os.path.normcase(str(w.root)).encode()).hexdigest()
        self.path=directory/(key+'.sqlite3')
        if self.path.is_file(): self.db=sqlite3.connect(self.path,check_same_thread=False)
    def __del__(self):
        try: self.close()
        except Exception: pass
    def close(self):
        with self.lock:
            if self.db is not None:
                self.db.close(); self.db=None
    def build(self,cancel,include_ocr=False):
        fd,name=tempfile.mkstemp(dir=self.path.parent,prefix='.build-',suffix='.sqlite3');os.close(fd)
        db=sqlite3.connect(name,check_same_thread=False)
        try: db.execute('CREATE VIRTUAL TABLE passages USING fts5(path UNINDEXED, section UNINDEXED, revision UNINDEXED, text, tokenize="unicode61")')
        except sqlite3.OperationalError as e: db.close();Path(name).unlink(missing_ok=True);raise ToolFault('SQLite FTS5 unavailable') from e
        files=0; chunks=0; skipped=[]; start=time.monotonic(); limited=False
        try:
            for path in self.w._walk(SOURCE,cancel=cancel):
                if files>=100 or chunks>=2000 or time.monotonic()-start>90: limited=True;break
                if cancel.is_set(): raise Cancelled('Indexing cancelled')
                try:
                    data=self.w.bytes(path,SOURCE);revision=digest(data)
                    for label,text,_ in sections(data,Path(path).suffix.lower(),allow_ocr=include_ocr):
                        if cancel.is_set(): raise Cancelled('Indexing cancelled')
                        if time.monotonic()-start>90 or chunks>=2000: limited=True;break
                        for off in range(0,min(len(text),250000),1600):
                            if chunks>=2000: limited=True;break
                            part=text[off:off+2000]
                            if part.strip(): db.execute('INSERT INTO passages VALUES (?,?,?,?)',(path,label,revision,part));chunks+=1
                    files+=1
                except (OSError,ToolFault,ValueError): skipped.append(path)
            db.commit()
        except BaseException: db.close();Path(name).unlink(missing_ok=True);raise
        db.close()
        with self.lock:
            if self.db: self.db.close();self.db=None
            try: os.replace(name,self.path)
            finally: Path(name).unlink(missing_ok=True)
            self.db=sqlite3.connect(self.path,check_same_thread=False)
        return {'files':files,'passages':chunks,'skipped':skipped[:30],'skipped_count':len(skipped),'limited':limited,'method':'local persistent SQLite FTS5; OCR optional'}
    def search(self,query,limit=8):
        if not 1<=limit<=15 or not 1<=len(query)<=300: raise ToolFault('Invalid retrieval query or limit')
        terms=re.findall(r'\w+',query)[:12]
        if not terms: raise ToolFault('Query needs search terms')
        expression=' OR '.join('"'+term+'"' for term in terms)
        with self.lock:
            if self.db is None: raise ToolFault('Build source index first')
            rows=self.db.execute('SELECT path,section,revision,snippet(passages,3,"[", "]"," … ",28) FROM passages WHERE passages MATCH ? ORDER BY bm25(passages) LIMIT ?', (expression,limit*3)).fetchall()
        found=[]; stale=[]
        for path,label,revision,preview in rows:
            try: current=self.w.file_digest(path)
            except (OSError,ToolFault): current=None
            if current!=revision: stale.append(path);continue
            found.append({'path':path,'section':label,'preview':preview,'revision':revision})
            if len(found)>=limit:break
        return {'matches':found,'stale_paths':sorted(set(stale)),'note':'Read matching source sections before citing. Rebuild after source changes.'}
