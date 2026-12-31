"""Native workspace operations with explicitly trusted host tools. Not a sandbox."""
from __future__ import annotations
import ast, hashlib, os, shutil, subprocess, sys, tempfile, time, signal, fnmatch, difflib, re, stat
from pathlib import Path
from .runtime import Tool, ToolFault, Cancelled, RuntimeFault
import threading
from .host import terminal, git_read, test_command
from .language import language_operation
from .documents import OFFICE,IMAGES,sections,create_office

CODE={'.py','.js','.mjs','.cjs','.ts','.tsx','.jsx','.c','.h','.cpp','.hpp','.java','.rs','.go','.html','.css','.json','.toml','.yaml','.yml','.md','.txt','.sql','.sh','.ps1','.xml','.ini','.cfg','.csv'}
CODE_NAMES={'Dockerfile','Makefile','GNUmakefile','CMakeLists.txt','.gitignore','.gitattributes','.editorconfig'}
SOURCE={'.txt','.md','.csv','.json','.log','.rst','.pdf'}|OFFICE|IMAGES
SKIP={'.git','.venv','venv','node_modules','__pycache__','dist','build','.idea','.vscode'}
SECRET={'.env','.env.local','id_rsa','id_ed25519','credentials.json','secrets.json'}

def digest(data): return hashlib.sha256(data).hexdigest()
def is_link(path):
    if path.is_symlink() or getattr(path,'is_junction',lambda:False)(): return True
    try: return bool(getattr(path.lstat(),'st_file_attributes',0)&getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',1024))
    except FileNotFoundError: return False
class Workspace:
    def __init__(self,root):
        self.root=Path(root).resolve(strict=True)
        self.lock=threading.RLock()
        if not self.root.is_dir(): raise ValueError('Workspace must be a folder')
    def path(self,name,allowed=None, directory=False):
        if not isinstance(name,str) or not name or len(name)>2048 or '\x00' in name: raise ToolFault('Invalid workspace path')
        name=name.replace('\\','/')
        raw=Path(name)
        if '..' in raw.parts: raise ToolFault('Parent traversal is not allowed')
        if raw.is_absolute():
            try: rel=raw.relative_to(self.root)
            except ValueError: raise ToolFault('Path outside workspace')
        else: rel=raw
        if not rel.parts and not directory: raise ToolFault('Expected a file path')
        for index,part in enumerate(rel.parts):
            allowed_dot=(allowed is None or CODE.issubset(allowed)) and index==len(rel.parts)-1 and part in CODE_NAMES
            stem=part.split('.')[0].upper()
            if ((part.startswith('.') and not allowed_dot) or part.casefold() in {x.casefold() for x in SKIP|SECRET} or ':' in part or part.endswith((' ','.')) or stem in {'CON','PRN','AUX','NUL',*[f'COM{i}' for i in range(1,10)],*[f'LPT{i}' for i in range(1,10)]}):
                raise ToolFault('Excluded or invalid workspace path')
        target=self.root.joinpath(rel)
        for node in (target,*target.parents):
            if node==self.root: break
            if is_link(node): raise ToolFault('Symlinks and junctions are not supported')
        if not target.resolve().is_relative_to(self.root): raise ToolFault('Path escapes workspace')
        if allowed is not None and target.suffix.lower() not in allowed and not (CODE.issubset(allowed) and target.name in CODE_NAMES): raise ToolFault('Unsupported file type')
        return target
    def canonical(self,name,allowed=None):
        return self.path(name,allowed).relative_to(self.root).as_posix()
    def instructions(self):
        # Only the explicit workspace root, never parent or home instructions.
        for name in ('AGENTS.md','CLAUDE.md'):
            try: return name, self.bytes(name,CODE).decode('utf-8-sig')[:6000]
            except (ToolFault,OSError,UnicodeError): continue
        return None, ''
    def _git_files(self,base):
        git=shutil.which('git')
        if not git: return None
        env=dict(os.environ,GIT_OPTIONAL_LOCKS='0',GIT_TERMINAL_PROMPT='0')
        try:
            root=subprocess.run([git,'rev-parse','--show-toplevel'],cwd=self.root,capture_output=True,timeout=3,env=env)
            if root.returncode or Path(os.fsdecode(root.stdout.strip())).resolve()!=self.root: return None
            r=subprocess.run([git,'-c','core.fsmonitor=false','ls-files','-z','--cached','--others','--exclude-standard','--',base.relative_to(self.root).as_posix()],cwd=self.root,capture_output=True,timeout=10,env=env)
            if r.returncode or len(r.stdout)>8_000_000: raise ToolFault('Git file listing failed or exceeded limit')
            return sorted(set(os.fsdecode(x) for x in r.stdout.split(b'\0') if x))
        except subprocess.TimeoutExpired: raise ToolFault('Git file discovery timed out')
    def _walk(self,extensions,folder='.',cancel=None):
        base=self.path(folder,directory=True)
        if not base.is_dir(): raise ToolFault('Search directory does not exist')
        started=time.monotonic(); scanned=0
        gitfiles=self._git_files(base)
        if gitfiles is not None:
            for i,rel in enumerate(gitfiles):
                if cancel is not None and cancel.is_set(): raise Cancelled('Search cancelled')
                if i>50000 or time.monotonic()-started>15: raise ToolFault('Search limit reached')
                try: p=self.path(rel,extensions)
                except ToolFault: continue
                if p.is_file(): yield rel
            return
        # Non-Git folders: nested gitignore support using optional pathspec.
        try: from pathspec import GitIgnoreSpec
        except ImportError: GitIgnoreSpec=None
        specs={}
        def ignored(p):
            if GitIgnoreSpec is None: return False
            ignored=False
            for ancestor in reversed(p.parents):
                if not ancestor.is_relative_to(self.root): continue
                if ancestor not in specs:
                    f=ancestor/'.gitignore'
                    specs[ancestor]=GitIgnoreSpec.from_lines(f.read_text(encoding='utf-8',errors='replace').splitlines()) if f.is_file() and not is_link(f) and f.stat().st_size<100000 else None
                spec=specs[ancestor]
                if spec is not None:
                    match=spec.check_file(p.relative_to(ancestor).as_posix()+('/' if p.is_dir() else ''))
                    if match.include is not None: ignored=match.include
            return ignored
        for root,dirs,files in os.walk(base,followlinks=False):
            dirs[:]=sorted(x for x in dirs if not x.startswith('.') and x.casefold() not in {k.casefold() for k in SKIP} and not is_link(Path(root)/x) and not ignored(Path(root)/x))
            for name in sorted(files):
                scanned+=1
                if cancel is not None and cancel.is_set(): raise Cancelled('Search cancelled')
                if scanned>50000 or time.monotonic()-started>15: raise ToolFault('Search limit reached; narrow the directory or pattern')
                if ignored(Path(root)/name): continue
                rel=(Path(root)/name).relative_to(self.root).as_posix()
                try: p=self.path(rel,extensions)
                except ToolFault: continue
                if p.is_file(): yield rel
    def glob(self,extensions,pattern='**/*',folder='.',offset=0,limit=100,cancel=None):
        if not 0<=offset<=50000 or not 1<=limit<=200 or not pattern or len(pattern)>256: raise ToolFault('Invalid search pagination or pattern')
        entries=[]; matched=0
        for rel in self._walk(extensions,folder,cancel):
            if not (fnmatch.fnmatchcase(rel,pattern) or (pattern.startswith('**/') and fnmatch.fnmatchcase(rel,pattern[3:]))): continue
            if matched>=offset: entries.append(rel)
            matched+=1
            if len(entries)>limit: return {'entries':entries[:limit],'truncated':True,'next_offset':offset+limit}
        return {'entries':entries,'truncated':False,'next_offset':None}
    def bytes(self,name,allowed=None):
        p=self.path(name,allowed)
        if not p.is_file(): raise ToolFault('File not found: '+name)
        if p.stat().st_size>(25_000_000 if p.suffix.lower() in OFFICE|IMAGES|{'.pdf'} else 2_000_000): raise ToolFault('File exceeds size limit (2 MB text / 25 MB document)')
        return p.read_bytes()
    def file_digest(self,path): return digest(self.bytes(path))
    def revision(self,path): return digest(self.bytes(path,CODE))
    def list(self,extensions,limit=100):
        return self.glob(extensions,limit=limit)
    def read(self,path,start=1,count=80,source=False,text_offset=0):
        if type(text_offset) is not int or text_offset<0 or text_offset>1_000_000: raise ToolFault("Invalid text offset")
        if not 1<=start<=1_000_000 or not 1<=count<=100: raise ToolFault('Invalid line range (count 1–100)')
        path=self.canonical(path,SOURCE if source else CODE)
        data=self.bytes(path,SOURCE if source else CODE)
        if source and Path(path).suffix.lower() in OFFICE|IMAGES|{'.pdf'}:
            suffix=Path(path).suffix.lower()
            # start indexes document sections; count is not a page count.
            for i,(label,text,method) in enumerate(sections(data,suffix,allow_ocr=True),1):
                if i==start:
                    return {'path':path,'source_id':f'{path}#{label}:chars={text_offset}-{min(text_offset+6000,len(text))}@{digest(data)[:12]}','section':i,'text':text[text_offset:text_offset+6000],'truncated':len(text)>text_offset+6000,'method':method,'next_start':i+1,'next_text_offset':text_offset+6000 if len(text)>text_offset+6000 else None}
            raise ToolFault('Document section not found')
        try: lines=data.decode('utf-8-sig').splitlines()
        except UnicodeError: raise ToolFault('File is not UTF-8 text')
        if start>len(lines)+1: raise ToolFault('Line range outside file')
        selected=[]; size=0
        for line in lines[start-1:start-1+count]:
            if len(line)>=6000 and not selected: raise ToolFault('Single line exceeds 6000 characters; use editor or split the source')
            if size+len(line)+1>6000: break
            selected.append(line); size+=len(line)+1
        text='\n'.join(selected)
        revision=digest(data); result={'path':path,'start':start,'end':start+len(selected)-1,'total_lines':len(lines),'revision':revision,'text':text,'next_start':start+len(selected) if start+len(selected)<=len(lines) else None}
        if source: result['source_id']=f'{path}#L{start}-L{result["end"]}@{revision[:12]}'
        return result
    def search(self,query,extensions,folder='.',pattern='**/*',offset=0,limit=20,cancel=None):
        if not query.strip() or len(query)>200 or not 0<=offset<=50000 or not 1<=limit<=100 or not pattern or len(pattern)>256: raise ToolFault('Invalid search query or pagination')
        matches=[]; seen=0; deadline=time.monotonic()+15
        for path in self._walk(extensions,folder,cancel):
            if time.monotonic()>deadline: raise ToolFault('Search timed out; narrow the directory')
            if not (fnmatch.fnmatchcase(path,pattern) or (pattern.startswith('**/') and fnmatch.fnmatchcase(path,pattern[3:]))): continue
            if extensions==SOURCE and Path(path).suffix.lower() in OFFICE|IMAGES|{'.pdf'}:
                try:
                    for label,text,method in sections(self.bytes(path,SOURCE),Path(path).suffix.lower(),allow_ocr=False):
                        if time.monotonic()>deadline: raise ToolFault('Search timed out; narrow the directory')
                        for i,line in enumerate(text.splitlines(),1):
                            if query.casefold() not in line.casefold(): continue
                            if seen>=offset: matches.append({'path':path,'section':label,'line':i,'preview':line[:240]})
                            seen+=1
                            if len(matches)>limit: return {'matches':matches[:limit],'truncated':True,'next_offset':offset+limit}
                except (ToolFault,UnicodeError,OSError): continue
                continue
            try: lines=self.bytes(path,extensions).decode('utf-8-sig').splitlines()
            except (ToolFault,UnicodeError,OSError): continue
            for i,line in enumerate(lines,1):
                if query.casefold() not in line.casefold(): continue
                if seen>=offset: matches.append({'path':path,'line':i,'preview':line[:240]})
                seen+=1
                if len(matches)>limit: return {'matches':matches[:limit],'truncated':True,'next_offset':offset+limit}
        return {'matches':matches,'truncated':False,'next_offset':None}
    def _prepare_edit(self,path,expected_revision,old_text,new_text):
        path=self.canonical(path,CODE); data=self.bytes(path,CODE)
        if digest(data)!=expected_revision: raise ToolFault('Revision conflict; read current file first')
        if not old_text or old_text==new_text: raise ToolFault('Provide a nonempty changed exact match')
        try: text=data.decode('utf-8')
        except UnicodeError: raise ToolFault('File is not UTF-8 text')
        # Match the LF view exposed by read(); map back to exact original offsets.
        view=text.replace('\r\n','\n'); old=old_text.replace('\r\n','\n'); new=new_text.replace('\r\n','\n')
        idx=view.find(old)
        if idx<0 or view.find(old,idx+1)>=0: raise ToolFault('Edit requires exactly one matching region; include more context')
        offsets=[m.start()-i for i,m in enumerate(re.finditer('\r\n',text))]
        import bisect
        start=idx+bisect.bisect_left(offsets,idx); end=idx+len(old)+bisect.bisect_left(offsets,idx+len(old))
        region=text[start:end]
        ending='\r\n' if region.count('\r\n')>region.count('\n')/2 or ('\n' not in region and text.count('\r\n')>text.count('\n')/2) else '\n'
        updated=text[:start]+new.replace('\n',ending)+text[end:]
        return path,updated,''.join(difflib.unified_diff(text.splitlines(True),updated.splitlines(True),fromfile=path,tofile=path))[:4000]
    def edit(self,path,expected_revision,old_text,new_text):
        with self.lock:
            path,updated,diff=self._prepare_edit(path,expected_revision,old_text,new_text)
            result=self.write(path,expected_revision,updated);result['diff']=diff
            return result
    def patch_many(self,edits):
        # Stage every edit before changing any file. Roll back on ordinary failures;
        # a host filesystem cannot provide crash-atomic multi-file replacement.
        if not isinstance(edits,list) or not 1<=len(edits)<=12: raise ToolFault('Provide 1–12 file edits')
        with self.lock:
            prepared=[];seen=set()
            for e in edits:
                if not isinstance(e,dict) or set(e)!={'path','expected_revision','old_text','new_text'} or not all(isinstance(v,str) for v in e.values()): raise ToolFault('Invalid patch entry')
                path,updated,diff=self._prepare_edit(**e)
                if path in seen: raise ToolFault('One edit per file in a transaction')
                if len(updated.encode())>100000: raise ToolFault('Patch exceeds file write limit')
                seen.add(path);old=self.bytes(path,CODE)
                if digest(old)!=e['expected_revision']: raise ToolFault('File changed while preparing patch')
                if len(old)>100000: raise ToolFault('Original file exceeds safe rollback limit')
                prepared.append((path,e['expected_revision'],updated,diff,old))
            done=[]
            try:
                for path,revision,updated,diff,old in prepared:
                    r=self.write(path,revision,updated);r['diff']=diff;done.append((r,old))
            except Exception as failure:
                failed=[]
                for r,old in reversed(done):
                    try: self.write(r['path'],r['revision'],old.decode('utf-8'))
                    except Exception: failed.append(r['path'])
                if failed: raise RuntimeFault('Patch failed; rollback conflict in '+', '.join(failed)+'; inspect workspace before retrying') from failure
                raise ToolFault('Patch failed; applied changes rolled back: '+str(failure)) from failure
            return {'files':[r for r,_ in done],'changed':any(r['changed'] for r,_ in done)}

    def write(self,path,expected_revision,content):
        path=self.canonical(path,CODE); p=self.path(path,CODE); new=content.encode('utf-8')
        if len(new)>100_000: raise ToolFault('Write limit is 100 KB')
        if not p.parent.is_dir():
            if expected_revision!='new': raise ToolFault('Parent directory does not exist')
            p.parent.mkdir(parents=True,exist_ok=True)
            p=self.path(path,CODE)
        old=self.bytes(path,CODE) if p.exists() else None
        current=digest(old) if old is not None else 'new'
        if current!=expected_revision: raise ToolFault('Revision conflict; read current file first')
        if new==old: return {'path':path,'revision':current,'changed':False}
        with tempfile.NamedTemporaryFile(dir=p.parent,delete=False) as f: f.write(new); f.flush(); os.fsync(f.fileno()); temp=Path(f.name)
        try:
            if p.exists() and self.revision(path)!=current or not p.exists() and current!='new': raise ToolFault('File changed during write')
            if current=='new':
                # Exclusive creation: never overwrite an unexpected new file.
                try: os.link(temp,p)
                except FileExistsError as e: raise ToolFault('File appeared during creation') from e
            else:
                os.chmod(temp,p.stat().st_mode & 0o777)
                os.replace(temp,p)
        finally: temp.unlink(missing_ok=True)
        diff=''.join(difflib.unified_diff((old or b'').decode('utf-8',errors='replace').splitlines(True),content.splitlines(True),fromfile=path if old is not None else '/dev/null',tofile=path))
        return {'path':path,'revision':digest(new),'changed':True,'diff':diff[:12000],'diff_truncated':len(diff)>12000}
    def check(self,path):
        path=self.canonical(path,CODE); data=self.bytes(path,CODE); suffix=Path(path).suffix.lower(); detail=''; passed=False
        try:
            text=data.decode('utf-8-sig')
            if suffix=='.py': ast.parse(text,filename=path); passed=True; detail='Python syntax parsed; behavior not tested.'
            elif suffix=='.json': __import__('json').loads(text); passed=True; detail='JSON syntax parsed.'
            elif suffix=='.toml': __import__('tomllib').loads(text); passed=True; detail='TOML syntax parsed.'
            elif suffix in ('.js', '.mjs', '.cjs') and shutil.which('node'):
                result=subprocess.run([shutil.which('node'),'--check',str(self.path(path,CODE))],cwd=self.root,capture_output=True,text=True,timeout=10)
                passed=result.returncode==0; detail='JavaScript syntax checked; behavior not tested.' if passed else result.stderr[:2000]
            elif suffix in ('.md','.txt','.csv'): passed=True; detail='UTF-8 readable; content correctness not verified.'
            else: detail='No deterministic checker for this extension; review in editor.'
        except (SyntaxError,ValueError,UnicodeError,subprocess.TimeoutExpired) as e: detail=str(e)
        return {'path':path,'revision':digest(data),'passed':passed,'detail':detail}
    def run_tests(self,cancel):
        from .host import structured_tests
        return structured_tests(self,cancel,'unittest')

S={'type':'string'}; I={'type':'integer'}
def action_tools(env,w,allow_edits,allow_tests,cancel,allow_host=False):
    # Critical output fields are validated before the harness can treat them as evidence.
    B={'type':'boolean'}; A={'type':'array'}; REV={'type':'string','pattern':'^[0-9a-f]{64}$'}
    def obj(fields): return {'type':'object','properties':fields,'required':list(fields)}
    revision_fields={'path':S,'revision':REV}
    schemas={
        'read_code':obj({**revision_fields,'text':S}),
        'read_source':obj({'path':S,'source_id':S,'text':S}),
        'write_code':obj({**revision_fields,'changed':B}),
        'edit_code':obj({**revision_fields,'changed':B}),
        'patch_many':obj({'changed':B,'files':{'type':'array','items':obj({**revision_fields,'changed':B})}}),
        'check_code':obj({**revision_fields,'passed':B,'detail':S}),
        'list_code':obj({'entries':A,'truncated':B}), 'list_source':obj({'entries':A,'truncated':B}),
        'search_code':obj({'matches':A,'truncated':B}), 'search_source':obj({'matches':A,'truncated':B}),
        'retrieve_sources':obj({'matches':A}), 'index_sources':obj({'files':I,'passages':I}),
        'terminal':obj({'exit_code':I,'passed':B,'output':S}), 'git_read':obj({'exit_code':I,'passed':B,'output':S}),
        'language':obj({**revision_fields,'operation':S,'items':A,'truncated':B}),
        'run_python_tests':obj({'passed':B,'test_count':I}), 'run_test_command':obj({'passed':B,'test_count':I}),
        'create_office':obj({**revision_fields,'bytes':I,'format':S}),
    }
    def tool(name,desc,props,required,handler): return Tool(name,desc,props,tuple(required),handler,schemas.get(name,{'type':'object'}))
    if env=='general':
        from .calculator import calculate
        return {t.name:t for t in (
            tool('calculate','Evaluate arithmetic with + - * / // % ** and parentheses; no code execution',{'expression':S},['expression'],calculate),
            tool('read_source','Read an explicitly attached workspace source, text or document section; no editing',{'path':S,'start':I,'count':I,'text_offset':I},['path'],lambda path,start=1,count=80,text_offset=0:w.read(path,start,count,True,text_offset)),
        )}
    extensions=CODE if env=='coding' else SOURCE
    prefix='code' if env=='coding' else 'source'
    tools=[tool('list_'+prefix,'Find files by workspace-relative glob and optional folder; next_offset paginates',{'pattern':S,'folder':S,'offset':I,'limit':I},[],lambda pattern='**/*',folder='.',offset=0,limit=100:w.glob(extensions,pattern,folder,offset,limit,cancel)),
           tool('search_'+prefix,'Literal case-insensitive search; optional folder, glob, offset and limit (text-bearing PDFs and Office files included; scan OCR via read_source)',{'query':S,'folder':S,'pattern':S,'offset':I,'limit':I},['query'],lambda query,folder='.',pattern='**/*',offset=0,limit=20:w.search(query,extensions,folder,pattern,offset,limit,cancel)),
           tool('read_'+prefix,'Read bounded lines (PDF: start is page number)',{'path':S,'start':I,'count':I},['path'],lambda path,start=1,count=80:w.read(path,start,count,env=='research'))]
    if env=='research':
        from .retrieval import SourceIndex
        if not hasattr(w,'source_index'): w.source_index=SourceIndex(w)
        tools.extend([tool('index_sources','Build local lexical source index. include_ocr=1 optionally OCR scanned pages; bounded to 100 files.',{'include_ocr':I},[],lambda include_ocr=0:w.source_index.build(cancel,bool(include_ocr))),tool('retrieve_sources','Retrieve relevant indexed passages; read source before citing',{'query':S,'limit':I},['query'],w.source_index.search)])
        tools=[t for t in tools if t.name!='read_source']+[tool('read_source','Read source lines or a document section (start=page/sheet/slide); use next_text_offset for long sections',{'path':S,'start':I,'count':I,'text_offset':I},['path'],lambda path,start=1,count=80,text_offset=0:w.read(path,start,count,True,text_offset))]
    if env=='coding':
        tools.append(tool('check_code','Check current file syntax/readability; not a behavioral test',{'path':S},['path'],w.check))
        if allow_edits: tools.append(tool('write_code','Replace UTF-8 file; expected revision from read_code, or new for new files',{'path':S,'expected_revision':S,'content':S},['path','expected_revision','content'],w.write))
        if allow_edits: tools.append(tool('edit_code','Replace exactly one matching text region; preserves untouched bytes, requires read revision',{'path':S,'expected_revision':S,'old_text':S,'new_text':S},['path','expected_revision','old_text','new_text'],w.edit))
        if allow_edits: tools.append(tool('patch_many','Apply one exact-match edit per file as a rollback-capable batch; read revisions first',{'edits':{'type':'array','minItems':1,'maxItems':12,'items':{'type':'object','properties':{'path':S,'expected_revision':S,'old_text':S,'new_text':S},'required':['path','expected_revision','old_text','new_text'],'additionalProperties':False}}},['edits'],w.patch_many))
        if allow_host:
            tools.extend([tool('terminal','Run trusted host shell command in workspace; exit status is not proof of task completion',{'command':S,'folder':S,'timeout':I},['command'],lambda command,folder='.',timeout=60:terminal(w,cancel,command,folder,timeout)),tool('git_read','Read Git status, diff, staged diff, log or repository root',{'operation':S,'path':S},['operation'],lambda operation,path='':git_read(w,cancel,operation,path)),tool('language','Installed LSP: document symbols or diagnostics',{'path':S,'operation':S,'timeout':I},['path'],lambda path,operation='symbols',timeout=25:language_operation(w,cancel,path,operation,timeout))])
        if allow_host: tools.append(tool('run_test_command','Run a project test command on trusted host; require zero exit and recognized nonzero test summary',{'command':S,'folder':S,'timeout':I},['command'],lambda command,folder='.',timeout=120:test_command(w,cancel,command,folder,timeout)))
        if allow_tests: tools.append(tool('run_python_tests','Run trusted workspace Python unittest discovery; fixed command',{},[],lambda:w.run_tests(cancel)))
    if env=='research' and allow_edits: tools.append(tool('create_office','Create a new Office deliverable. content JSON string: DOCX {sections:[{heading,text}]}; XLSX {rows:[[values]]}; PPTX {slides:[{title,bullets:[strings]}]}. Never overwrite.',{'path':S,'title':S,'content':S},['path','title','content'],lambda path,title,content:create_office(w,path,title,content)))
    return {t.name:t for t in tools}
