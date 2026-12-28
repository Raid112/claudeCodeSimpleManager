
"""Key -> echo, interleaved: every round types one key in each server and in a bare pseudoconsole.
usage: lat.py <rounds> <gap_s> name=<code> ... ; the bare one is the floor"""
import sys, os, json, time, asyncio, subprocess, statistics as st, threading, psutil, websockets
here=os.path.dirname(os.path.abspath(__file__)); rounds=int(sys.argv[1]); gap=float(sys.argv[2]); specs=[a.split('=',1) for a in sys.argv[3:]]
psutil.Process().nice(psutil.ABOVE_NORMAL_PRIORITY_CLASS)
sys.path.insert(0, [c for n,c in specs if n.startswith('after')][0]); from terminal import conpty, priority
def start(code, n=15, env=None):
    p=subprocess.Popen([sys.executable, os.path.join(here,'ws_server_proc.py'), code, str(n), 'echo'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=dict(os.environ, **(env or {})))
    return p, json.loads(p.stdout.readline())
class Bare:
    def __init__(self):
        self.p=conpty.PTY(120,30); self.p.spawn(sys.executable, cmdline=f' -u "{here}\\fake_tui.py" echo', cwd=here); self.got=asyncio.Queue(); self.loop=asyncio.get_running_loop()
        threading.Thread(target=self.rd,daemon=True).start()
    def rd(self):
        try:
            while True:
                d=self.p.read(True); self.loop.call_soon_threadsafe(self.got.put_nowait,d)
        except Exception: pass
    async def send(self,k): self.p.write(k)
    async def recv(self): return await self.got.get()
async def drain(ws):
    try:
        async for _ in ws: pass
    except Exception: pass
def pct(xs,p): xs=sorted(xs); return xs[min(len(xs)-1,int(len(xs)*p))]
async def main():
    procs=[]; targets={}
    try:
        for name,code in specs:
            p,info=start(code, env={'NOBOOST':'1'} if name.endswith('noboost') else None); procs.append(p); cs=[]
            for i,t in enumerate(info['tabs']):
                ws=await websockets.connect(f"ws://127.0.0.1:{info['port']}/{t['id']}", max_size=None); await ws.send(json.dumps({'type':'handshake','session_id':t['id'],'capability':t['cap']})); cs.append(ws)
                if info['after']: await ws.send(json.dumps({'type':'view','visible':i==0,'every':0 if i==0 else 5}))
            for c in cs[1:]: asyncio.create_task(drain(c))
            targets[name]=cs[0]
        targets['bare pty']=Bare(); await asyncio.sleep(1.5); priority.set_class(targets['bare pty'].p.pid, priority.ABOVE_NORMAL, priority.NORMAL)
        tree=priority.children_by_parent()
        for pid,nm in tree.get(os.getpid(),()):
            if nm.lower()=='openconsole.exe': priority.set_class(pid, priority.ABOVE_NORMAL, priority.NORMAL)
        await asyncio.sleep(5)
        for ws in targets.values():
            while True:
                try: await asyncio.wait_for(ws.recv(),0.6)
                except asyncio.TimeoutError: break
        lat={n:[] for n in targets}; psutil.cpu_percent()
        for i in range(rounds):
            for n,ws in targets.items():
                await asyncio.sleep(gap*(0.7+0.6*((i*7919)%100)/100)); k='abcdefghij'[i%10]; t=time.perf_counter(); await ws.send(k)
                while True:
                    m=await asyncio.wait_for(ws.recv(),8)
                    if k in m: break
                lat[n].append(1000*(time.perf_counter()-t))
        print(f'machine {psutil.cpu_percent():.0f}% busy; {rounds} keys each, gap {gap}s; ms')
        for n,x in lat.items(): print(f'  {n:16s} min {min(x):7.2f}  p50 {pct(x,.5):7.2f}  mean {st.mean(x):7.2f}  p95 {pct(x,.95):7.2f}  p99 {pct(x,.99):7.2f}  max {max(x):7.2f}')
    finally:
        for p in procs:
            p.stdin.close()
            try: p.wait(15)
            except Exception: p.kill()
        try: targets['bare pty'].p.close()
        except Exception: pass
try: asyncio.run(main())
except BaseException:
    import traceback; traceback.print_exc()
sys.stdout.flush(); sys.stderr.flush(); os._exit(0)
