
"""CPU per call of what the UI polls. usage: bench_backend.py <code_dir>  (LOCALAPPDATA must be an isolated copy)"""
import sys, os, time, json, types, uuid
code = os.path.abspath(sys.argv[1]); sys.path.insert(0, code); os.chdir(code)
assert 'perf-100x' in os.environ['LOCALAPPDATA'], 'isolated data only'
import importlib
def cpu(fn, min_s=1.0, max_n=100000):
    fn()  # warm
    n=0; c0=time.process_time(); w0=time.perf_counter()
    while True:
        fn(); n+=1
        c=time.process_time()-c0
        if c>=min_s or n>=max_n or time.perf_counter()-w0>20: break
    return 1000*c/n, 1000*(time.perf_counter()-w0)/n, n
from terminal import work_items, agent_decisions, recent_closed, hook_state, ui_log
from terminal.pty_manager import PtyManager
import api.bridge as B
class FakePty:
    def isalive(self): return True
    pid=0
    def read(self,*a,**k): return ''
    def write(self,d): pass
class FakeWs: actual_port=1
pm = PtyManager()
from terminal.pty_manager import PtySession
import winpty
class P2(PtySession):
    def _spawn(self,*a,**k):
        self._out_tail='';self._out_total=0;self._tool_marks={};self.mod=None
        return FakePty()
import terminal.pty_manager as PM
PM.PtySession = P2
for i in range(15):
    s=pm.create_session('bench','C:/projects/bench',120,30,terminal_type='claude',claude_session_id=str(uuid.uuid4()))
    hook_state.write_event(s.claude_session_id,'Stop',tab_id=s.id,session_key=s.session_key)
br = B.Bridge(pm, FakeWs())
tests = {
 'get_terminals (15 tabs)': br.get_terminals,
 'list_pending_agent_decisions': br.list_pending_agent_decisions,
 'get_agent_control_state': br.get_agent_control_state,
 'list_work_items': br.list_work_items,
 'list_work_items + json.dumps (IPC)': lambda: json.dumps(br.list_work_items()),
 'list_closed_tabs': br.list_closed_tabs,
 'get_groups': br.get_groups,
 'get_terminal_type': br.get_terminal_type,
}
out={}
for k,f in tests.items():
    c,w,n=cpu(f); out[k]={'cpu_ms':round(c,4),'wall_ms':round(w,4),'n':n}
    print(f'{k:42s} cpu {c:9.3f} ms  wall {w:9.3f} ms  n={n}', flush=True)
try:
    from terminal import hermes_kanban, hermes_events
    pub = hermes_kanban.KanbanEventsPublisher()
    pub._publish_one = lambda ev: 'ok'
    c,w,n=cpu(pub.tick, 1.0); out['hermes tick']={'cpu_ms':round(c,4),'wall_ms':round(w,4),'n':n}
    print(f'hermes tick                                cpu {c:9.3f} ms  wall {w:9.3f} ms  n={n}', pub._poll_interval_s)
except Exception as e: print('hermes tick failed', repr(e))
print(json.dumps(out))
