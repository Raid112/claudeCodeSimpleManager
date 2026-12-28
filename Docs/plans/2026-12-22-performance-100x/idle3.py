
"""Idle cost of several apps measured in the same seconds. usage: idle3.py <secs> <name>=<code_dir|floor>[:sdk][@modes] ..."""
import sys, os, time, json, subprocess, threading, psutil
here=os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0,here)
from cyc import Tree
secs=float(sys.argv[1]); settle=float(os.environ.get('SETTLE','25')); apps=[]
for spec in sys.argv[2:]:
    name,rest=spec.split('=',1); modes='idle'
    if '@' in rest: rest,modes=rest.rsplit('@',1)
    sdk=rest.endswith('^sdk'); rest=rest[:-4] if sdk else rest
    env=dict(os.environ); base=os.path.join(os.path.dirname(here),'lad_'+name)
    if rest=='floor': cmd=[sys.executable, os.path.join(here,'floor_webview.py')]
    elif rest=='floorspin': cmd=[sys.executable, os.path.join(here,'floor_spin.py'), modes]
    else:
        import shutil
        if not os.path.isdir(base): shutil.copytree(os.path.join(os.path.dirname(here),'lad'), base, ignore=shutil.ignore_patterns('EBWebView','logs'))
        env['LOCALAPPDATA']=base; cmd=[sys.executable, os.path.join(here,'e2e_app.py'), rest, modes, '0']+(['--sdk'] if sdk else [])
    p=subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace', env=env)
    lines=[]; threading.Thread(target=lambda p=p,l=lines: [l.append(x.rstrip()) for x in p.stdout], daemon=True).start()
    apps.append((name,p,lines)); time.sleep(8 if rest!='floor' else 2)
time.sleep(settle)
try:
    trees=[(n,Tree(p.pid)) for n,p,_ in apps if p.poll() is None]
    for n,p,l in apps:
        if p.poll() is not None: print(n,'DIED', l[-12:])
    W=int(os.environ.get('WINDOWS','1')); series=[]
    def tabs(n,p):
        try: return sum(1 for c in psutil.Process(p.pid).net_connections('tcp') if c.status=='ESTABLISHED' and c.laddr.port!=0 and c.raddr)//1
        except Exception as e: return repr(e)[:40]
    print('tcp connections of each app (one per tab, +1 push):', {n:tabs(n,p) for n,p,_ in apps})
    a=first=[t.sample() for _,t in trees]; t0=t1=time.perf_counter()
    for _w in range(W):
        time.sleep(secs/W); b=[t.sample() for _,t in trees]; now=time.perf_counter()
        series.append([t.diff(x,y) for (_,t),x,y in zip(trees,a,b)]+[now-t1]); a,t1=b,now
    a=first; el=time.perf_counter()-t0
    keys=['python-app','wv2-renderer','wv2-gpu','wv2-browser','wv2-network','wv2-other','OpenConsole.exe']
    print(f'over {el:.0f}s, machine {psutil.cpu_percent(0.5):.0f}% busy; ms of CPU per second (10 = 1% of a core)')
    print(f'{"":12s}'+''.join(f'{k.replace("wv2-","")[:11]:>12s}' for k in keys)+f'{"TOTAL app":>12s}')
    for (n,t),x,y in zip(trees,a,b):
        d=t.diff(x,y); tot=sum(d[k] for k in keys if k!='OpenConsole.exe')
        print(f'{n:12s}'[:12]+''.join(f'{1000*d[k]/el:12.3f}' for k in keys)+f'{1000*tot/el:12.3f}')
    if W>1:
        print('per window, total app ms/s (renderer in parentheses):')
        for i,(n,t) in enumerate(trees):
            print(f'  {n:10s}'+' '.join(f"{1000*sum(s[i][k] for k in keys if k!='OpenConsole.exe')/s[-1]:.1f}({1000*s[i]['wv2-renderer']/s[-1]:.1f})" for s in series))
    if os.environ.get('DETAIL'):
        for i,(n,t) in enumerate(trees):
            if n not in os.environ['DETAIL'].split(','): continue
            for k in keys: print(f'  {n} {k:14s}'+' '.join(f"{1000*s[i][k]/s[-1]:5.1f}" for s in series))
finally:
    for n,p,l in apps:
        for x in l:
            if x.startswith('GPU'): print(n,x)
    for n,p,_ in apps:
        try: p.stdin.close()
        except Exception: pass
    for n,p,_ in apps:
        try: p.wait(10)
        except Exception:
            for c in psutil.Process(p.pid).children(recursive=True):
                try: c.kill()
                except Exception: pass
            p.kill()
