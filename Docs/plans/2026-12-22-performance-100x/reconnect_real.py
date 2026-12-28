
"""connect, release without a prompt, connect again: same id accepted? No prompt, no tokens."""
import sys, os, time, asyncio, psutil
for k in list(os.environ):
    if k.startswith(('CLAUDE_CODE_','CLAUDEMANAGER_')) or k=='CLAUDECODE': os.environ.pop(k)
sys.path.insert(0, sys.argv[1]); assert 'perf-100x' in os.environ['LOCALAPPDATA']
from terminal import sdk_session as SS
s=SS.SdkSession('warmX','g',sys.argv[2]); time.sleep(.5); pids=[]
for i in range(2):
    t=time.time(); s._warm()
    while (s._client is None or s._warming) and time.time()-t<60: time.sleep(.05)
    print('connect',i,'ok' if s._client else 'FAILED',round(time.time()-t,1),'s resume=',s._resume, flush=True)
    if s.cli_pid: pids+=[psutil.Process(s.cli_pid)]+psutil.Process(s.cli_pid).children(recursive=True)
    if i==0: asyncio.run_coroutine_threadsafe(s._release(None), s._loop).result(20)
s.kill(); time.sleep(5)
print('left:', sum(p.is_running() for p in pids)); sys.stdout.flush(); os._exit(0)
