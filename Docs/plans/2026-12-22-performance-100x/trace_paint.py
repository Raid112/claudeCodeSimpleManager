
"""What an idle app does: Chrome trace + python thread stacks. usage: trace_idle.py <code> <secs> [modes] [--sdk]"""
import sys, os, json, time, subprocess, threading, collections
from playwright.sync_api import sync_playwright
here=os.path.dirname(os.path.abspath(__file__)); code=sys.argv[1]; secs=float(sys.argv[2]); modes=sys.argv[3] if len(sys.argv)>3 and not sys.argv[3].startswith('--') else 'idle'
port=9300+os.getpid()%600
p=subprocess.Popen([sys.executable, os.path.join(here,'e2e_app.py'), code, modes, str(port)]+(['--sdk'] if '--sdk' in sys.argv else []), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace')
lines=[]; threading.Thread(target=lambda: [lines.append(x.rstrip()) for x in p.stdout], daemon=True).start()
try:
    with sync_playwright() as pw:
        for _ in range(240):
            try: b=pw.chromium.connect_over_cdp(f'http://127.0.0.1:{port}', timeout=3000); break
            except Exception: time.sleep(0.25)
        page=b.contexts[0].pages[0]
        page.wait_for_function('window.app && window.app._restoring===false && Object.keys(window.app.terminals).length>=14', timeout=180000)
        time.sleep(float(os.environ.get('SETTLE','20')))
        cdp=b.new_browser_cdp_session(); ev=[]; done=threading.Event()
        cdp.on('Tracing.dataCollected', lambda m: ev.extend(m['value']))
        fin=[]; cdp.on('Tracing.tracingComplete', lambda m: fin.append(1))
        cdp.send('Tracing.start', {'transferMode':'ReportEvents','traceConfig':{'includedCategories':['toplevel','devtools.timeline','cc','viz','gpu','v8.execute','blink.user_timing','disabled-by-default-devtools.timeline.invalidationTracking'],'excludedCategories':[]}})
        time.sleep(secs); cdp.send('Tracing.end')
        t=time.time()
        while not fin and time.time()-t<60: page.wait_for_timeout(200)
        names={}
        for e in ev:
            if e.get('name')=='thread_name': names[(e['pid'],e['tid'])]=e['args']['name']
            if e.get('name')=='process_name': names[e['pid']]=e['args']['name']
        agg=collections.defaultdict(lambda:[0,0])
        for e in ev:
            if e.get('ph')=='X':
                k=(str(names.get(e['pid'])), names.get((e['pid'],e['tid']),'?'), e['name']); agg[k][0]+=1; agg[k][1]+=e.get('tdur',e.get('dur',0))/1000
        print('events',len(ev)); 
        for k,v in sorted(agg.items(), key=lambda kv:-kv[1][1])[:45]: print(f'{v[1]/secs:8.3f} ms/s {v[0]/secs:7.2f}/s  {k}')
        src=collections.Counter()
        for e in ev:
            if e.get('ph')=='X' and e['name'] in('ThreadControllerImpl::RunTask','ThreadPool_RunTask','ThreadController::Task'):
                a=e.get('args',{}); s=a.get('src_func') or (a.get('src') or {}).get('func') or str(a)[:80]
                src[(str(names.get(e['pid'])),names.get((e['pid'],e['tid']),'?'),s,(a.get('src_file') or (a.get('src') or {}).get('file') or '')[-50:])]+=1
        print('--- tasks by source'); [print(f'{v/secs:7.2f}/s',k) for k,v in src.most_common(40)]
        t0=min(e['ts'] for e in ev if e.get('ts'))
        for e in sorted((e for e in ev if e['name'] in('Paint','UpdateLayoutTree','FunctionCall','TimerFire','EventDispatch','ScheduleStyleRecalculation','InvalidateLayout','LayoutShift','Animation','StyleRecalcInvalidationTracking','LayoutInvalidationTracking','PaintInvalidationTracking')), key=lambda e:e['ts']): print('T %.2f'%((e['ts']-t0)/1e6), e['name'], json.dumps(e.get('args'))[:230])
        tim=[e for e in ev if e['name'] in ('TimerFire','TimerInstall','FunctionCall','EvaluateScript','UpdateLayoutTree','Paint','Layout','PrePaint','Commit')]
        c=collections.Counter((e['name'], json.dumps((e.get('args',{}).get('data') or {}).get('functionName') or '')) for e in tim); print('timeline',c.most_common(20))
finally:
    try: p.stdin.close()
    except Exception: pass
    try: p.wait(10)
    except Exception: p.kill()
