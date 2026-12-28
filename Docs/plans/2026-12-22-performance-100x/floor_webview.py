
"""The least a pywebview/WebView2 window costs: one static page, no script, same size and place as the bench window."""
import sys, os, threading, webview
html='<body style="background:#0a0a0a;color:#ccc;font:14px monospace"><h1>floor</h1>'+'<div>line</div>'*40
w=webview.create_window('CM perf floor', html=html, width=1600, height=950, x=2600, y=50, focus=False, background_color='#0a0a0a')
def kill():
    import psutil
    for c in psutil.Process().children(recursive=True):
        try: c.kill()
        except Exception: pass
    os._exit(0)
threading.Thread(target=lambda: (sys.stdin.read(), kill()), daemon=True).start()
prof=os.environ.get('FLOOR_PROFILE')
webview.start(**({'private_mode':False,'storage_path':prof} if prof else {})); kill()
