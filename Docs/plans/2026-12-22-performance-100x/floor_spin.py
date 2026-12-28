
"""The least a visible spinner costs in WebView2, by drawing technique. usage: floor_spin.py <ms> <text|rows|contain|canvas|small|webgl>"""
import sys, os, threading, webview
ms,how=sys.argv[1].split('/') if '/' in sys.argv[1] else (sys.argv[1],'text'); ms=int(ms)
S="'·✢✳✶✻✽'[i%6]+' Thinking… ('+i+'s · ↓ '+i*13+' tokens · esc to interrupt)'"
dom="let i=0;const t=document.getElementById('s').firstChild;setInterval(()=>{i++;t.data=%s},MSMS)"%('('+S+')') if False else "let i=0;const t=document.getElementById('s').firstChild;setInterval(()=>{i++;t.data="+S+"},MSMS)"
css={'text':'','rows':'#w>div{will-change:transform}','one':'#s{will-change:transform}','contain':'#w>div{contain:strict;height:17px}','small':'#s{position:absolute;width:500px;height:17px;will-change:transform;contain:strict}'}.get(how,'')
body='<div id="w" style="position:absolute;inset:0;transform:translateZ(0)"><div id="s">x</div>'+''.join('<div>line %d lorem ipsum dolor sit amet consectetur adipiscing elit</div>'%i for i in range(45))+'</div>'
if how=='canvas':
    body='<canvas id="c" width="1584" height="911"></canvas>'
    dom="let i=0;const c=document.getElementById('c').getContext('2d',{alpha:false,desynchronized:true});c.fillStyle='#ccc';c.font='14px monospace';for(let k=0;k<46;k++)c.fillText('line '+k+' lorem ipsum dolor sit amet consectetur adipiscing elit',0,k*17+30);setInterval(()=>{i++;c.fillStyle='#000';c.fillRect(0,0,600,17);c.fillStyle='#ccc';c.fillText("+S+",0,13)},MSMS)"
if how.startswith('stream'):
    css='body{height:100vh;overflow:hidden}#l{position:absolute;inset:0;overflow-y:auto;background:#000;contain:strict;padding:10px'+(';display:flex;flex-direction:column-reverse' if how=='streamcr' else '')+'}#t{white-space:pre-wrap;word-break:break-word;line-height:1.45;margin:8px 0}'
    body='<div id="l"><div>'+''.join('<div>line %d lorem ipsum dolor sit amet consectetur adipiscing elit</div>'%i for i in range(120))+'<div id="t">x</div></div></div>'
    dom="let i=0;const l=document.getElementById('l');let t=document.getElementById('t').firstChild;l.scrollTop=1e9;setInterval(()=>{i++;if(i%25==0){const d=document.createElement('div');d.id='t';d.textContent='x';t.parentNode.after(d);t.parentNode.id='';d.style.cssText='white-space:pre-wrap;margin:8px 0;line-height:1.45';t=d.firstChild}else t.appendData('lorem ipsum ');"+("" if how=='streamcr' else "l.scrollTop=1e9;")+"},MSMS)"
if how=='webgl':
    body='<canvas id="c" width="1584" height="911"></canvas>'
    dom="let i=0;const g=document.getElementById('c').getContext('webgl2',{alpha:false,antialias:false,preserveDrawingBuffer:true});const d=g.getExtension('WEBGL_debug_renderer_info');document.title=g.getParameter(d.UNMASKED_RENDERER_WEBGL);setInterval(()=>{i++;g.enable(g.SCISSOR_TEST);g.scissor(0,0,600,17);g.clearColor((i%6)/6,0,0,1);g.clear(g.COLOR_BUFFER_BIT)},MSMS)"
html='<style>body{margin:0;background:#000;color:#ccc;font:14px monospace}'+css+'</style><body>'+body+'<script>'+dom.replace('MSMS',str(ms))+'</script>'
w=webview.create_window('CM perf floor spin', html=html, width=1600, height=950, x=2600, y=50, focus=False, background_color='#0a0a0a')
def kill():
    import psutil
    for c in psutil.Process().children(recursive=True):
        try: c.kill()
        except Exception: pass
    os._exit(0)
def rd():
    sys.stdin.read(); kill()
threading.Thread(target=rd, daemon=True).start()
if how=='webgl': w.events.loaded += lambda: (print('GPU', w.evaluate_js('document.title'), flush=True))
os.environ['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS']='--disable-component-update --disable-background-networking'
webview.start(); kill()
