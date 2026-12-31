"""Optional Docker test execution. No automatic image download or host fallback."""
import os, shutil, subprocess, uuid, re, tempfile, json
from pathlib import Path
from .host import run_process
from .runtime import ToolFault

def docker_test_args(docker,image,root,report_dir,name):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/:@-]{0,199}',image): raise ToolFault('Invalid local Docker image name')
    if any(',' in str(p) for p in (root,report_dir)): raise ToolFault('Docker mount paths must not contain commas')
    return [docker,'run','--rm','--pull','never','--name',name,'--network','none','--read-only','--cap-drop','ALL','--security-opt','no-new-privileges','--pids-limit','128','--memory','1g','--cpus','2','--user','65534:65534','--tmpfs','/tmp:rw,noexec,nosuid,size=128m','--mount',f'type=bind,source={root},target=/workspace,readonly','--mount',f'type=bind,source={report_dir},target=/result','--workdir','/workspace','--env','PYTHONDONTWRITEBYTECODE=1','--entrypoint','python',image,'/result/runner.py','/workspace','/result/result.json']

def isolated_python_tests(w,cancel,image='python:3.11-slim'):
    docker=shutil.which('docker')
    if not docker: raise ToolFault('Docker is not installed; isolated execution unavailable. No host fallback.')
    # Only local Docker context, never a remote daemon selected through environment/config.
    if os.environ.get('DOCKER_HOST') or os.environ.get('DOCKER_CONTEXT'): raise ToolFault('Unset Docker remote/context overrides; use a verified local daemon')
    info=run_process([docker,'context','inspect','--format','{{.Endpoints.docker.Host}}'],w.root,cancel,10)
    endpoint=info['output'].strip()
    if not info['passed'] or endpoint not in ('unix:///var/run/docker.sock','npipe:////./pipe/docker_engine','npipe:////./pipe/dockerDesktopLinuxEngine'): raise ToolFault('Only known local Docker endpoints are accepted')
    name='sovereign-test-'+uuid.uuid4().hex[:16]
    with tempfile.TemporaryDirectory(prefix='sovereign-isolated-') as tmp:
        root=Path(tmp); shutil.copyfile(Path(__file__).with_name('test_runner.py'),root/'runner.py')
        # Non-root container can write only this disposable report directory.
        if os.name!='nt': root.chmod(0o777); (root/'runner.py').chmod(0o444)
        argv=docker_test_args(docker,image,w.root,root,name)
        try:
            r=run_process(argv,w.root,cancel,120)
            count=0; ok=False
            try:
                p=root/'result.json'
                if p.is_symlink() or p.stat().st_size>10000: raise ValueError('Invalid result')
                data=json.loads(p.read_text()); count=int(data['test_count']);ok=data['passed'] is True
            except (OSError,ValueError,KeyError): pass
            r.update(passed=r['exit_code']==0 and ok and count>0,test_count=count,runner='isolated unittest',network_policy='Docker --network none',verification='structured runner report; OS enforcement not independently measured')
            return r
        finally:
            try: subprocess.run([docker,'rm','-f',name],capture_output=True,timeout=10)
            except (OSError,subprocess.TimeoutExpired): pass
