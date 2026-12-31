"""Point-in-time process connection evidence, not a firewall or proof of no traffic."""
import ipaddress,os,time
from .runtime import ToolFault

def snapshot(pid=None):
    try: import psutil
    except ImportError as e: raise ToolFault('Install optional psutil for connection snapshots') from e
    root=psutil.Process(pid or os.getpid()); processes=[root,*root.children(recursive=True)]
    observed=[]; inaccessible=[]
    for p in processes:
        try:
            for c in p.net_connections(kind='inet'):
                if not c.raddr: continue
                ip=c.raddr.ip
                try: local=ipaddress.ip_address(ip.split('%')[0]).is_loopback
                except ValueError: local=False
                observed.append({'pid':p.pid,'remote':ip,'port':c.raddr.port,'status':c.status,'loopback':local})
        except (psutil.AccessDenied,psutil.NoSuchProcess): inaccessible.append(p.pid)
    return {'time':time.time(),'processes':len(processes),'connections':observed,'non_loopback':sum(not x['loopback'] for x in observed),'inaccessible_pids':inaccessible,'limitation':'Point-in-time process-tree snapshot only; misses short-lived connections, unrelated processes and inaccessible sockets. No enforcement.'}
