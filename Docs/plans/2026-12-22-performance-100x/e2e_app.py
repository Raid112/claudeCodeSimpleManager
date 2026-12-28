
"""Runs the REAL app (main.main) from <code_dir> on isolated data, off-screen and unfocused, with fake providers.
usage: e2e_app.py <code_dir> <mode> <cdp_port> [--sdk]   mode for tab i = modes[i % len]"""
import sys, os, time, json, threading
T0=time.perf_counter()
code=os.path.abspath(sys.argv[1]); modes=sys.argv[2].split(','); port=int(sys.argv[3]); sdk='--sdk' in sys.argv
here=os.path.dirname(os.path.abspath(__file__))
assert 'perf-100x' in os.environ['LOCALAPPDATA'] and 'perf-100x' in code
sys.path.insert(0, code); os.chdir(code)
import shutil
for n in ('sessions','config'): shutil.copy(os.path.join(os.path.dirname(here), n+'.seed.json'), os.path.join(code, n+'.json'))   # every run starts from the same tabs
sys.argv=['main.py']+(['--sdk'] if sdk else [])
os.environ['CLAUDEMANAGER_AGENT_GATEWAY_PORT']='0'
def mark(name): print(f'MARK {name} {time.perf_counter()-T0:.3f}', flush=True)
import webview
mark('webview_imported')
if '_load_dotnet' in open(os.path.join(code,'main.py'),encoding='utf-8').read():   # what running main.py does
    threading.Thread(target=lambda: __import__('webview.platforms.edgechromium'), daemon=True).start()
import main
mark('main_imported')
main._ensure_single_instance=lambda: True
if port: webview.settings['REMOTE_DEBUGGING_PORT']=port
_cw=webview.create_window
def cw(title,*a,**k):
    k.update(focus=False, x=2600, y=50); k['width'],k['height']=1600,950
    w=_cw('CM perf bench',*a,**k); w.events.loaded += lambda *a: mark('loaded'); mark('window_created'); return w
webview.create_window=cw
import winpty
from terminal import pty_manager as PM
_Real=winpty.PTY
if hasattr(PM,'_new_pty') and os.environ.get('E2E_WINPTY')!='1':
    from terminal import conpty; _Real=conpty.PTY
class PTY:
    n=0
    def __init__(self, cols, rows, *a, **k):
        p=self._p=_Real(cols, rows, *a, **k); self._i=PTY.n; PTY.n+=1
        for name in ('read','write','isalive','set_size','iseof','cancel_io','get_exitstatus'):
            if hasattr(p, name): setattr(self, name, getattr(p, name))
    @property
    def pid(self): return self._p.pid
    @property
    def fd(self): return self._p.fd
    def spawn(self, app, cmdline=None, cwd=None, env=None):
        return self._p.spawn(sys.executable, cmdline=f' -u "{here}\\fake_tui.py" {modes[self._i%len(modes)]}', cwd=here, env=env)
PM.winpty=type('W',(),{'PTY':PTY})
if os.environ.get('E2E_STATE','1')=='1':   # what the mod/hooks report for a working claude tab
    from terminal.hook_state import write_event
    _cs=PM.PtyManager.create_session
    def create_session(self,*a,**k):
        s=_cs(self,*a,**k)
        i=PTY.n-1
        busy=not sdk and modes[i%len(modes)].startswith('spinner')
        write_event(s.claude_session_id, 'UserPromptSubmit' if busy else 'Stop', tab_id=s.id, session_key=s.session_key)
        return s
    PM.PtyManager.create_session=create_session
from terminal import hermes_kanban
hermes_kanban.kanban_wake=lambda *a,**k: None
hermes_kanban._run_hermes=lambda *a,**k: None
if sdk:
    from terminal import sdk_session as SS
    sys.path.insert(0, here)
    from fake_sdk import FakeClient
    async def ensure(self):
        if self._client is None:
            self._client=FakeClient(self); self._resume=True
        return self._client
    SS.SdkSession._ensure_client=ensure
if os.environ.get('E2E_PROMPT'):
    # E2E_PROMPT_TABS: active | hidden | all; sent once every tab is up
    seed=json.load(open(os.path.join(code,'sessions.json'),encoding='utf-8')); act=seed['tabs'][seed.get('active_tab_index') or 0]['claude_session_id']
    _mgr=[]; _oi=PM.PtyManager.__init__
    def _init(self,*a,**k): _oi(self,*a,**k); _mgr.append(self)
    PM.PtyManager.__init__=_init
    def send():
        while not _mgr or len(_mgr[0].sessions)<len(seed['tabs']): time.sleep(.3)
        time.sleep(8); n=0; which=os.environ.get('E2E_PROMPT_TABS','all')
        for s in list(_mgr[0].sessions.values()):
            on=s.claude_session_id==act
            if which=='all' or (which=='active')==on: s.write(os.environ['E2E_PROMPT']); n+=1
        mark(f'prompted_{n}')
    threading.Thread(target=send,daemon=True).start()
threading.Thread(target=lambda: (sys.stdin.read(), kill()), daemon=True).start()
def kill():
    import psutil
    me=psutil.Process()
    for c in me.children(recursive=True):
        try: c.kill()
        except Exception: pass
    os._exit(0)
main.main()
kill()
