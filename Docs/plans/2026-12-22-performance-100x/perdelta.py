
"""Cost of one streamed delta in our code, and in the SDK's own reader. usage: perdelta.py <code>"""
import sys, os, time, json, threading, asyncio
sys.path.insert(0, sys.argv[1]); assert 'perf-100x' in os.environ['LOCALAPPDATA']
from terminal import sdk_session as SS
from claude_agent_sdk import StreamEvent
s=SS.SdkSession('d','g',os.getcwd()); time.sleep(.3)
hasattr(s,'add_output_listener') and s.add_output_listener(lambda: None)
ev=[StreamEvent(uuid=str(i), session_id='x', event={'type':'content_block_delta','index':0,'delta':{'type':'text_delta','text':'lorem ipsum '}}, parent_tool_use_id=None) for i in range(1000)]
def run(n):
    t=time.perf_counter()
    for k in range(n):
        for e in ev: s._handle(e)
        s.read_batch() if hasattr(s,'read_batch') else [s.read() for _ in range(1000)]
    return 1e6*(time.perf_counter()-t)/(n*1000)
run(3); print(f'our handler: {min(run(10) for _ in range(5)):.2f} us per delta')
from claude_agent_sdk._internal.message_parser import parse_message
line=json.dumps({'type':'stream_event','uuid':'x','session_id':'y','parent_tool_use_id':None,'event':ev[0].event})
def par(n):
    t=time.perf_counter()
    for _ in range(n): parse_message(json.loads(line))
    return 1e6*(time.perf_counter()-t)/n
print(f'SDK json+parse only: {min(par(20000) for _ in range(5)):.2f} us per delta')
import anyio
from anyio.streams.text import TextReceiveStream
async def transport(n):
    # what the SDK does per line: a chunk read from the CLI's stdout pipe, decoded, parsed
    p=await anyio.open_process([sys.executable,'-u','-c',f'import sys,time\nl={line!r}+chr(10)\nfor i in range({n}): sys.stdout.write(l); sys.stdout.flush(); time.sleep(0.002)'])
    k=0; c=time.process_time()
    async for ch in TextReceiveStream(p.stdout):
        for x in ch.split('\n'):
            if x: parse_message(json.loads(x)); k+=1
    return 1e6*(time.process_time()-c)/k
print(f'SDK pipe read+json+parse, one line at a time: {anyio.run(transport,1500):.0f} us of CPU per delta')
sys.stdout.flush(); os._exit(0)
