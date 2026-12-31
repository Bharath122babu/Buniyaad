"""Trusted local process operations. Not isolation; callers must obtain consent."""
import os, shutil, signal, subprocess, threading, time
from pathlib import Path
from .runtime import ToolFault, Cancelled

def terminate_tree(p):
    if os.name=='nt':
        try: subprocess.run(['taskkill','/PID',str(p.pid),'/T','/F'],capture_output=True,timeout=5)
        except (OSError,subprocess.TimeoutExpired): pass
    else:
        try: os.killpg(p.pid,signal.SIGKILL)
        except ProcessLookupError: pass
    if p.poll() is None: p.kill()
    try: p.wait(timeout=5)
    except subprocess.TimeoutExpired: pass

def run_process(argv,cwd,cancel,timeout=60,shell=False,limit=12000,env=None):
    if not 1<=timeout<=180: raise ToolFault('Timeout must be 1–180 seconds')
    if cancel.is_set(): raise Cancelled('Command cancelled')
    flags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name=='nt' else 0
    p=subprocess.Popen(argv,cwd=cwd,shell=shell,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL,creationflags=flags,start_new_session=os.name!='nt',env=env)
    tail=bytearray(); total=0
    def read():
        nonlocal total
        try:
            while chunk:=p.stdout.read1(4096):
                total+=len(chunk); tail.extend(chunk)
                if len(tail)>limit: del tail[:-limit]
        except (OSError,ValueError): pass
    t=threading.Thread(target=read,daemon=True);t.start(); start=time.monotonic()
    try:
        while p.poll() is None:
            if cancel.is_set(): raise Cancelled('Command cancelled')
            if time.monotonic()-start>=timeout: raise ToolFault('Command timed out')
            time.sleep(.05)
        # Also clean up descendants left in the process group on POSIX.
        if os.name!='nt': terminate_tree(p)
        t.join(timeout=2)
        return {'exit_code':p.returncode,'passed':p.returncode==0,'output':bytes(tail).decode('utf-8',errors='replace'),'truncated':total>limit}
    finally:
        if p.poll() is None: terminate_tree(p)
        t.join(timeout=1)
        if not t.is_alive(): p.stdout.close()

def terminal(w,cancel,command,folder='.',timeout=60):
    if not command.strip() or len(command)>4000 or '\x00' in command: raise ToolFault('Invalid terminal command')
    cwd=w.path(folder,directory=True)
    if not cwd.is_dir(): raise ToolFault('Command directory does not exist')
    # Shell can access the entire host. Explicit trust is mandatory, not a sandbox.
    return run_process(command,cwd,cancel,timeout,shell=True)

def git_read(w,cancel,operation,path=''):
    git=shutil.which('git')
    if not git: raise ToolFault('Git executable not installed')
    choices={'status':['status','--short','--branch'],'diff':['diff','--no-ext-diff','--no-textconv'],'staged':['diff','--cached','--no-ext-diff','--no-textconv'],'log':['log','-10','--oneline'],'root':['rev-parse','--show-toplevel']}
    if operation not in choices: raise ToolFault('Use status, diff, staged, log or root')
    root=run_process([git,'rev-parse','--show-toplevel'],w.root,cancel,10)
    if not root['passed'] or Path(root['output'].strip()).resolve()!=w.root: raise ToolFault('Select the Git repository root for Git operations')
    args=[git,'--no-pager','-c','core.fsmonitor=false','-c','core.hooksPath='+os.devnull,*choices[operation]]
    if path:
        if operation not in ('diff','staged'): raise ToolFault('Path only supported for diff/staged')
        args+=['--',w.canonical(path)]
    env=dict(os.environ,GIT_OPTIONAL_LOCKS='0',GIT_TERMINAL_PROMPT='0',GIT_LITERAL_PATHSPECS='1')
    result=run_process(args,w.root,cancel,15,env=env)
    return result

def structured_tests(w,cancel,runner='unittest',folder='.',timeout=120):
    import sys,tempfile,json,xml.etree.ElementTree as ET
    cwd=w.path(folder,directory=True)
    with tempfile.TemporaryDirectory(prefix='sovereign-tests-') as tmp:
        report=Path(tmp)/('result.json' if runner=='unittest' else 'result.xml')
        if runner=='unittest': argv=[sys.executable,str(Path(__file__).with_name('test_runner.py')),str(cwd),str(report)]
        elif runner=='pytest': argv=[sys.executable,'-m','pytest','--junitxml='+str(report)]
        else: raise ToolFault('Supported test runners: unittest, pytest')
        r=run_process(argv,cwd,cancel,timeout)
        count=0; ok=False
        try:
            if report.stat().st_size>2_000_000: raise ValueError('oversized report')
            if runner=='unittest':
                data=json.loads(report.read_text()); count=int(data['test_count']); ok=data['passed'] is True
            else:
                tree=ET.parse(report).getroot(); suites=[tree] if tree.tag=='testsuite' else list(tree.findall('testsuite'))
                count=sum(int(x.get('tests','0'))-int(x.get('skipped','0')) for x in suites)
                ok=all(int(x.get('failures','0'))==0 and int(x.get('errors','0'))==0 for x in suites)
        except (OSError,ValueError,KeyError,ET.ParseError): pass
        r.update(test_count=count,passed=r['exit_code']==0 and ok and count>0,runner=runner,verification='structured runner report; trusted project code may still fabricate results')
        return r

def test_command(w,cancel,command,folder='.',timeout=120):
    import re,sys
    # Compatibility entry point: accept only fixed runner commands; never arbitrary shell.
    executable=r'(?:python(?:3(?:\.\d+)?)?|py|"'+re.escape(sys.executable)+r'"|'+re.escape(sys.executable)+r')'
    if re.fullmatch(executable+r'\s+-m\s+unittest(?:\s+discover)?',command.strip(),re.I): runner='unittest'
    elif re.fullmatch(r'(?:'+executable+r'\s+-m\s+)?pytest',command.strip(),re.I): runner='pytest'
    else: return {'passed':False,'test_count':0,'exit_code':None,'output':'Unsupported test command; use python -m unittest discover or python -m pytest. No command executed.'}
    return structured_tests(w,cancel,runner,folder,timeout)
