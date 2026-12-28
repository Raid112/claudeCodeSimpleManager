
"""restart() of a tab with a detached child, real pseudoconsole. usage: ghost.py <code> <conpty|winpty>"""
import sys, os, time, tempfile, threading, psutil
os.environ['LOCALAPPDATA']=tempfile.mkdtemp(); sys.path.insert(0, sys.argv[1])
from terminal import pty_manager as PM
PM.USE_CONPTY = sys.argv[2]=='conpty'; PM._winpty=PM.winpty
s=PM.PtySession('g1','g',tempfile.gettempdir(),100,30,terminal_type='powershell'); out=[]
s.add_output_listener(lambda: out.append(s.read()))
time.sleep(6); s.write('cmd /c "start /b ping -t 127.0.0.1"\r'); time.sleep(5)
me=psutil.Process(); pings=[p for p in psutil.process_iter(['name','create_time']) if p.info['name'].lower()=='ping.exe' and time.time()-p.info['create_time']<12]
print(repr(''.join(out)[-500:])); print(type(s.pty).__name__, type(s.pty).__module__, 'pings', len(pings)); r=s._reader; t=time.time(); s.restart(100,30); print('restart %.2fs'%(time.time()-t)); n=len(''.join(out)); time.sleep(5)
new=''.join(out)[n:]
print('old reader alive', r.is_alive(), '| ping alive', [p.is_running() for p in pings], '| ghost output', '127.0.0.1' in new, '| new prompt', 'PS ' in new)
for p in pings:
    try: p.kill()
    except Exception: pass
s.kill(); time.sleep(1); print('threads', [t.name for t in threading.enumerate() if t.name.startswith('pty-')]); sys.stdout.flush(); os._exit(0)
