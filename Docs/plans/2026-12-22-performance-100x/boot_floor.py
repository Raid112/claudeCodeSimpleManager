
import time, sys, os; T0=time.time()
import threading, webview
t=threading.Thread(target=lambda: __import__('webview.platforms.edgechromium'), daemon=True); t.start()
w=webview.create_window('CM perf floor', html='<body style="background:#000;color:#ccc">x</body>', x=2600, y=50, width=1600, height=950, focus=False)
def on(): print('LOADED', time.time(), flush=True)
w.events.loaded += on
def kill():
    sys.stdin.read(); import psutil
    for c in psutil.Process().children(recursive=True):
        try: c.kill()
        except Exception: pass
    os._exit(0)
threading.Thread(target=kill,daemon=True).start(); t.join(); webview.start()
