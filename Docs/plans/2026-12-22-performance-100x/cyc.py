
"""CPU seconds by process from QueryProcessCycleTime (exact; GetProcessTimes has 15.6 ms ticks)."""
import ctypes, time, psutil, collections
from ctypes import wintypes
k=ctypes.WinDLL('kernel32')
k.OpenProcess.restype=wintypes.HANDLE; k.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
k.QueryProcessCycleTime.argtypes=[wintypes.HANDLE, ctypes.POINTER(ctypes.c_uint64)]; k.CloseHandle.argtypes=[wintypes.HANDLE]
k.QueryThreadCycleTime.argtypes=[wintypes.HANDLE, ctypes.POINTER(ctypes.c_uint64)]; k.GetCurrentThread.restype=wintypes.HANDLE
def cycles(pid):
    h=k.OpenProcess(0x1000,False,pid)
    if not h: return None
    try:
        v=ctypes.c_uint64()
        return v.value if k.QueryProcessCycleTime(h,ctypes.byref(v)) else None
    finally: k.CloseHandle(h)
def _hz():
    import winreg
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'HARDWARE\DESCRIPTION\System\CentralProcessor\0') as key: return winreg.QueryValueEx(key,'~MHz')[0]*1e6
HZ=_hz()
def kind(q, root):
    n=q.name()
    if q.pid==root: return 'python-app'
    if n=='msedgewebview2.exe':
        cl=' '.join(q.cmdline())
        return 'wv2-'+('renderer' if '--type=renderer' in cl else 'gpu' if '--type=gpu' in cl else 'network' if 'NetworkService' in cl else 'browser' if '--type=' not in cl else 'other')
    return 'fake-tui' if n=='python.exe' else n
class Tree:
    """Processes of an app, found once; sample() is cheap."""
    def __init__(self, root):
        self.root=root; me=psutil.Process(root); self.kinds={}
        for q in [me]+me.children(recursive=True):
            try: self.kinds[q.pid]=kind(q,root)
            except Exception: pass
    def sample(self):
        return {p:c for p in self.kinds if (c:=cycles(p)) is not None}
    def diff(self,a,b):
        out=collections.Counter()
        for p,c in b.items():
            if p in a: out[self.kinds[p]]+=(c-a[p])/HZ
        return out
if __name__=='__main__':
    import os
    a=cycles(os.getpid()); t=time.perf_counter(); c=time.process_time()
    while time.perf_counter()-t<1: pass
    print('HZ',HZ/1e6,'MHz: 1 s busy loop =', round((cycles(os.getpid())-a)/HZ,3),'s by cycles,', round(time.process_time()-c,3),'by GetProcessTimes')
