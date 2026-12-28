
"""Stand-in for the claude TUI inside a PTY. argv[1]: echo | spinner:<ms>"""
import sys, msvcrt, time, threading, os
mode = sys.argv[1] if len(sys.argv)>1 else 'echo'
out = sys.stdout
import ctypes
k=ctypes.windll.kernel32; h=k.GetStdHandle(-11); m=ctypes.c_uint(); k.GetConsoleMode(h, ctypes.byref(m)); k.SetConsoleMode(h, m.value|4)
def w(s): out.write(s); out.flush()
w('READY\r\n')
if mode.startswith('spinner'):
    ms=int(mode.split(':')[1]); fr='·✢✳✶✻✽'
    def spin():
        i=0
        while True:
            i+=1
            w(f'\x1b[?2026h\x1b[5;1H\x1b[38;2;215;119;87m{fr[i%6]}\x1b[39m \x1b[38;2;215;119;87mThinking… ({i}s · ↓ {i*13} tokens · esc to interrupt)\x1b[39m\x1b[K\x1b[?2026l')
            time.sleep(ms/1000)
    threading.Thread(target=spin,daemon=True).start()
buf=''
while True:
    ch=msvcrt.getwch()
    if ch=='\r':
        if buf.startswith('F'):
            mb=float(buf[1:]); line='\x1b[32mlorem ipsum\x1b[0m dolor sit amet, consectetur adipiscing elit, sed do eiusmod tempor \x1b[1mincididunt\x1b[0m ut labore\r\n'
            n=int(mb*1024*1024/len(line)); chunk=line*200; t0=time.perf_counter()
            for _ in range(n//200): out.write(chunk)
            w(f'\r\nFLOOD_END {time.perf_counter()-t0:.2f}s\r\n')
        buf=''
    else:
        buf+=ch; w(ch)
