"""Discover installed editors; never execute model-supplied command strings."""
import os, shutil, subprocess, sys
from pathlib import Path

def discover_editors():
    options=[]
    for name,cli in [('VS Code','code'),('VS Code Insiders','code-insiders'),('Cursor','cursor'),('VSCodium','codium'),('Zed','zed'),('Sublime Text','subl')]:
        candidates=[]
        if os.name=='nt':
            local=Path(os.environ.get('LOCALAPPDATA','C:/Users/Default/AppData/Local'))
            pf=Path(os.environ.get('ProgramFiles','C:/Program Files'))
            dirs={'code':('Microsoft VS Code','Code.exe'),'code-insiders':('Microsoft VS Code Insiders','Code - Insiders.exe'),'cursor':('cursor','Cursor.exe'),'codium':('VSCodium','VSCodium.exe'),'zed':('Zed','zed.exe'),'subl':('Sublime Text','sublime_text.exe')}
            folder,exe=dirs[cli]; candidates=[local/'Programs'/folder/exe,pf/folder/exe]
        elif sys.platform=='darwin':
            apps={'code':'Visual Studio Code','code-insiders':'Visual Studio Code - Insiders','cursor':'Cursor','codium':'VSCodium','zed':'Zed','subl':'Sublime Text'}
            candidates=[Path('/Applications')/(apps[cli]+'.app')]
        found=shutil.which(cli)
        if found and (os.name!='nt' or Path(found).suffix.lower()=='.exe'): candidates.insert(0,Path(found))
        for p in candidates:
            if p.is_file() or (sys.platform=='darwin' and p.suffix=='.app' and p.is_dir()): options.append((name,str(p))); break
    return options

def open_editor(folder,preferred='Auto'):
    root=Path(folder).resolve(strict=True)
    if not root.is_dir(): raise ValueError('Select a workspace folder')
    options=discover_editors()
    chosen=next((x for x in options if preferred=='Auto' or x[0]==preferred),None)
    if not chosen: raise RuntimeError('No supported editor found. Install VS Code, Cursor, VSCodium, Zed or Sublime Text, or use the built-in readers.')
    name,exe=chosen
    args=['open','-a',exe,str(root)] if sys.platform=='darwin' and exe.endswith('.app') else [exe,str(root)]
    subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    return name
