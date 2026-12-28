
"""Process start -> tabs connected, from the app's own UI log. usage: boot.py <rounds> name=<code>[^sdk]|floor ..."""
import sys, os, time, json, glob, subprocess, threading, shutil, statistics as st, psutil, datetime
here=os.path.dirname(os.path.abspath(__file__)); rounds=int(sys.argv[1]); res={}
want=len(json.load(open(os.path.join(os.path.dirname(here),'sessions.seed.json'),encoding='utf-8'))['tabs'])
def ts(r):
    v=r['ts']; return v/1000 if isinstance(v,(int,float)) and v>1e11 else v if isinstance(v,(int,float)) else datetime.datetime.fromisoformat(v).timestamp()
def one(name, rest):
    sdk=rest.endswith('^sdk'); rest=rest[:-4] if sdk else rest; env=dict(os.environ)
    if rest=='floor': cmd=[sys.executable, os.path.join(here,'boot_floor.py')]
    else:
        base=os.path.join(os.path.dirname(here),'lad_boot_'+name)
        if not os.path.isdir(base): shutil.copytree(os.path.join(os.path.dirname(here),'lad'), base, ignore=shutil.ignore_patterns('EBWebView','logs'))
        for f in glob.glob(base+'/ClaudeManager/logs/ui-*.jsonl'): os.remove(f)
        env['LOCALAPPDATA']=base; cmd=[sys.executable, os.path.join(here,'e2e_app.py'), rest, 'idle', '0']+(['--sdk'] if sdk else [])
    t0=time.time(); p=subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace', env=env); lines=[]
    threading.Thread(target=lambda: [lines.append(x.rstrip()) for x in p.stdout], daemon=True).start(); out={}
    try:
        while time.time()-t0<60:
            time.sleep(.2)
            if rest=='floor':
                if any(l.startswith('LOADED') for l in lines): out={'loaded':float([l for l in lines if l.startswith('LOADED')][0].split()[1])-t0}; break
            else:
                ev=[]
                for f in glob.glob(base+'/ClaudeManager/logs/ui-*.jsonl'):
                    for l in open(f,encoding='utf-8'):
                        try: ev.append(json.loads(l))
                        except Exception: pass
                op=[r for r in ev if r['event']=='ws.open']
                if len(op)>=want:
                    t=sorted(ts(r)-t0 for r in op); m=[l for l in lines if l.startswith('MARK loaded')]
                    out={'loaded':float(m[0].split()[2]) if m else 0,'app.start':min(ts(r)-t0 for r in ev if r['event']=='app.start'),'first tab':t[0],'all tabs':t[want-1]}; break
        else: print(name,'TIMEOUT',lines[-5:])
    finally:
        p.stdin.close()
        try: p.wait(10)
        except Exception: p.kill()
    return out
for r in range(rounds):
    for a in sys.argv[2:]:
        name,rest=a.split('=',1); o=one(name,rest)
        for k,v in o.items(): res.setdefault(name,{}).setdefault(k,[]).append(v)
        time.sleep(1.5)
for n,d in res.items(): print(f'{n:12s}'+'  '.join(f'{k} {st.median(v):.2f} (min {min(v):.2f})' for k,v in d.items()))
