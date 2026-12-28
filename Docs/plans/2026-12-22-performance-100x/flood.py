
"""Time for a program to print N MB through each path. usage: flood.py <mb> <rounds> name=<code> ..."""
import sys, os, json, time, asyncio, subprocess, threading, psutil, websockets, statistics as st
here=os.path.dirname(os.path.abspath(__file__)); mb=sys.argv[1]; rounds=int(sys.argv[2]); specs=[a.split('=',1) for a in sys.argv[3:]]
sys.path.insert(0, [c for n,c in specs if n.startswith('after')][0]); from terminal import conpty
import winpty; sys.path.insert(0,here); from cyc import cycles, HZ
def bare(cls):
    p=cls(120,30); p.spawn(sys.executable, cmdline=f' -u "{here}\\fake_tui.py" echo', cwd=here); buf=''
    while 'READY' not in buf: buf+=p.read(True)
    time.sleep(1); c0=cycles(os.getpid()); t=time.perf_counter(); p.write(f'F{mb}\r'); n=0; tail=''; k=0
    while 'FLOOD_END' not in tail:
        d=p.read(True); n+=len(d); k+=1; tail=(tail+d)[-300:]
    el=time.perf_counter()-t; r=(el,n,k,(cycles(os.getpid())-c0)/HZ); psutil.Process(p.pid).kill(); return r
async def server(code):
    code,_,every=code.partition('^hidden')
    p=subprocess.Popen([sys.executable, os.path.join(here,'ws_server_proc.py'), code, '1', 'echo'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=dict(os.environ, LIVE='0' if every else '')); info=json.loads(p.stdout.readline())
    try:
        t0=info['tabs'][0]; ws=await websockets.connect(f"ws://127.0.0.1:{info['port']}/{t0['id']}", max_size=None); await ws.send(json.dumps({'type':'handshake','session_id':t0['id'],'capability':t0['cap']}))
        if every: await ws.send(json.dumps({'type':'view','visible':False,'every':float(every)}))
        await asyncio.sleep(8)
        while True:
            try: await asyncio.wait_for(ws.recv(),0.5)
            except asyncio.TimeoutError: break
        c0=cycles(info['pid']); t=time.perf_counter(); await ws.send(f'F{mb}'); await asyncio.sleep(.05); await ws.send('\r'); n=0; tail=''; k=0
        while 'FLOOD_END' not in tail:
            m=await asyncio.wait_for(ws.recv(),120); n+=len(m); k+=1; tail=(tail+m)[-300:]
        PROG.setdefault(code+every,[]).append(tail.split('FLOOD_END')[1].split('s')[0].strip())
        return time.perf_counter()-t, n, k, (cycles(info['pid'])-c0)/HZ
    finally:
        p.stdin.close()
        try: p.wait(15)
        except Exception: p.kill()
res={}; PROG={}
for r in range(rounds):
    for n,c in specs: res.setdefault(n,[]).append(asyncio.run(server(c)))
    res.setdefault('bare winpty',[]).append(bare(winpty.PTY)); res.setdefault('bare conpty',[]).append(bare(conpty.PTY))
print(f'{mb} MB printed by the program ({rounds} rounds, median)')
for n,x in res.items(): print(f'  {n:12s} {st.median(a[0] for a in x):6.2f} s   got {st.median(a[1] for a in x)/1e6:6.2f} MB in {st.median(a[2] for a in x):.0f} pieces   reader process cpu {st.median(a[3] for a in x):.2f} s')
print('time the program itself measured:', PROG)
sys.stdout.flush(); os._exit(0)
