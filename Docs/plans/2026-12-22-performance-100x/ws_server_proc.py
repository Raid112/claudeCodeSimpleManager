
"""usage: ws_server_proc.py <code_dir> <n_tabs> <mode>  -> prints JSON {port, tabs:[{id,cap}]} then serves until stdin closes"""
import sys, os, json, uuid
code=os.path.abspath(sys.argv[1]); sys.path.insert(0, code); os.chdir(code)
assert 'perf-100x' in os.environ['LOCALAPPDATA']
n=int(sys.argv[2]); modes=sys.argv[3].split(',')
import winpty
from terminal import pty_manager as PM
from terminal.ws_server import WebSocketServer
here=os.path.dirname(os.path.abspath(__file__))
idx=[0]
def cmdline(*a, **k):
    m=modes[idx[0]%len(modes)]; idx[0]+=1
    return f'"{sys.executable}" -u "{here}\\fake_tui.py" {m}'
# same spawn path, other program: powershell -> python fake_tui
PM.build_resume_command=lambda *a,**k: cmdline()
AFTER=hasattr(PM,'_new_pty'); _Real=winpty.PTY
if AFTER:
    from terminal import conpty, priority; _Real=conpty.PTY
class PTY:
    def __init__(self, cols, rows, *a, **k):
        p=self._p=_Real(cols, rows, *a, **k)
        for name in ('read','write','isalive','set_size','iseof','cancel_io','get_exitstatus'):
            if hasattr(p, name): setattr(self, name, getattr(p, name))
    @property
    def pid(self): return self._p.pid
    @property
    def fd(self): return self._p.fd
    def spawn(self, app, cmdline=None, cwd=None, env=None):
        return self._p.spawn(sys.executable, cmdline=' '+globals()['cmdline']().split('" ',1)[1], cwd=cwd, env=env)
PM.winpty = type('W',(),{'PTY':PTY})
if os.environ.get('LIVE') and AFTER: PM.STARTUP_LIVE_S=float(os.environ['LIVE'])
pm=PM.PtyManager()
ws=WebSocketServer(pm)
if AFTER and os.environ.get('NOBOOST')!='1':   # as main.py; here the CLI is the PTY's direct child
    priority.raise_self(); priority.Booster._cli_pids=staticmethod(lambda s,tree: [s.pty.pid]); ws.booster=priority.Booster()
ws.start()
tabs=[]
for i in range(n):
    s=pm.create_session('g', here, 120, 30, terminal_type='claude')
    tabs.append({'id':s.id,'cap':ws.capabilities.issue(s.id, 600)})
print(json.dumps({'port':ws.actual_port,'pid':os.getpid(),'after':AFTER,'tabs':tabs}), flush=True)
sys.stdin.read()
for s in list(pm.sessions.values()):
    try: PM._kill_tree(s.pty)
    except Exception: pass
os._exit(0)
