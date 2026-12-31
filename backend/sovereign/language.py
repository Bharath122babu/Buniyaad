"""Small stdio LSP client, one server lifetime per request; no framework or installer."""
import json, os, queue, shutil, subprocess, threading, time
from pathlib import Path
from .runtime import ToolFault, Cancelled
from .host import terminate_tree

SERVERS={'.py': [('pyright-langserver',['--stdio'],'python'),('pylsp',[],'python')],'.ts':[('typescript-language-server',['--stdio'],'typescript')],'.tsx':[('typescript-language-server',['--stdio'],'typescriptreact')],'.js':[('typescript-language-server',['--stdio'],'javascript')],'.jsx':[('typescript-language-server',['--stdio'],'javascriptreact')],'.c':[('clangd',[],'c')],'.cpp':[('clangd',[],'cpp')],'.h':[('clangd',[],'c')],'.hpp':[('clangd',[],'cpp')],'.rs':[('rust-analyzer',[],'rust')],'.go':[('gopls',[],'go')]}

def language_operation(w,cancel,path,operation='symbols',timeout=25,argv=None):
    if operation not in ('symbols','diagnostics'): raise ToolFault('Use symbols or diagnostics')
    if not 1<=timeout<=60: raise ToolFault('LSP timeout must be 1–60 seconds')
    p=w.path(path); data=w.bytes(path); text=data.decode('utf-8-sig'); uri=p.as_uri()
    options=SERVERS.get(p.suffix.lower(),[])
    if argv is None:
        for executable,args,lang in options:
            found=shutil.which(executable)
            if found: argv=[found,*args];break
        else: raise ToolFault('No installed language server for '+p.suffix+'; install a compatible stdio LSP server')
    else: lang=options[0][2] if options else 'plaintext'
    proc=subprocess.Popen(argv,cwd=w.root,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,start_new_session=os.name!='nt',creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name=='nt' else 0)
    inbox=queue.Queue(); deadline=time.monotonic()+timeout; seq=0; published=[]; published_seen=False
    def reader():
        try:
            while True:
                headers={}
                while True:
                    line=proc.stdout.readline(4096)
                    if not line: raise EOFError('Language server exited')
                    if line in (b'\r\n',b'\n'): break
                    k,v=line.decode('ascii').split(':',1); headers[k.lower()]=v.strip()
                n=int(headers['content-length'])
                if not 0<n<=2_000_000: raise ValueError('Invalid LSP message size')
                raw=proc.stdout.read(n)
                if len(raw)!=n: raise EOFError('Truncated LSP message')
                inbox.put(json.loads(raw))
        except Exception as e: inbox.put(e)
    thread=threading.Thread(target=reader,daemon=True);thread.start()
    def send(obj):
        raw=json.dumps({'jsonrpc':'2.0',**obj}).encode();proc.stdin.write(f'Content-Length: {len(raw)}\r\n\r\n'.encode()+raw);proc.stdin.flush()
    def receive():
        nonlocal published,published_seen
        while True:
            if cancel.is_set(): raise Cancelled('LSP cancelled')
            if time.monotonic()>deadline: raise ToolFault('LSP timed out; diagnostics unknown')
            try: msg=inbox.get(timeout=.1)
            except queue.Empty: continue
            if isinstance(msg,Exception): raise ToolFault(str(msg))
            if msg.get('method')=='textDocument/publishDiagnostics' and msg.get('params',{}).get('uri')==uri:
                published=msg['params'].get('diagnostics',[]);published_seen=True
            if 'method' in msg and 'id' in msg:
                method=msg['method']; result=[None]*len(msg.get('params',{}).get('items',[])) if method=='workspace/configuration' else None
                if method in ('workspace/configuration','client/registerCapability','client/unregisterCapability','window/workDoneProgress/create'): send({'id':msg['id'],'result':result})
                else: send({'id':msg['id'],'error':{'code':-32601,'message':'Unsupported client method'}})
            return msg
    def request(method,params):
        nonlocal seq
        seq+=1; ident=seq;send({'id':ident,'method':method,'params':params})
        while True:
            msg=receive()
            if msg.get('id')==ident and 'method' not in msg:
                if 'error' in msg: raise ToolFault('LSP '+method+': '+str(msg['error'])[:500])
                return msg.get('result')
    try:
        init=request('initialize',{'processId':os.getpid(),'rootUri':w.root.as_uri(),'workspaceFolders':[{'uri':w.root.as_uri(),'name':w.root.name}], 'capabilities':{'workspace':{'configuration':True,'workspaceFolders':True},'textDocument':{'documentSymbol':{'hierarchicalDocumentSymbolSupport':True},'publishDiagnostics':{'relatedInformation':True},'diagnostic':{}}}}) or {}
        send({'method':'initialized','params':{}})
        send({'method':'textDocument/didOpen','params':{'textDocument':{'uri':uri,'languageId':lang,'version':1,'text':text}}})
        caps=init.get('capabilities',{})
        if operation=='symbols':
            if not caps.get('documentSymbolProvider'): raise ToolFault('Server does not support document symbols')
            result=request('textDocument/documentSymbol',{'textDocument':{'uri':uri}}) or []
        elif caps.get('diagnosticProvider'):
            result=(request('textDocument/diagnostic',{'textDocument':{'uri':uri}}) or {}).get('items',[])
        else:
            while not published_seen: receive()
            result=published
        encoded=json.dumps(result,ensure_ascii=False)
        # Output stays valid structured JSON, with an explicit truncation marker.
        items=[];size=0
        for item in result:
            n=len(json.dumps(item,ensure_ascii=False))
            if size+n>8000: break
            items.append(item);size+=n
        from .workspace import digest
        return {'path':w.canonical(path),'revision':digest(data),'operation':operation,'items':items,'truncated':len(items)!=len(result),'server':Path(argv[0]).name,'error_count':sum(x.get('severity')==1 for x in result) if operation=='diagnostics' else None}
    finally:
        terminate_tree(proc)
        try: proc.stdin.close();proc.stdout.close()
        except OSError: pass
        thread.join(timeout=1)
