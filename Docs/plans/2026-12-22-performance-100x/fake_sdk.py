
"""Scripted ClaudeSDKClient: one turn per query. Prompt 'stream N K' = N text deltas of K chars every ~10 ms; 'tools N' = N tool calls."""
import asyncio, uuid
def msg(name, **kw): return type(name,(),{})().__class__ and _mk(name, kw)
_types={}
def _mk(name, kw):
    t=_types.setdefault(name, type(name,(),{})); o=t(); o.__dict__.update(kw); return o
class FakeClient:
    def __init__(self, s): self.s=s; self.q=asyncio.Queue()
    async def query(self, text): await self.q.put(text)
    async def connect(self): pass
    async def disconnect(self): pass
    async def interrupt(self): pass
    async def set_model(self, m): pass
    async def set_permission_mode(self, m): pass
    async def get_context_usage(self): return {'percentage':12,'totalTokens':24000,'maxTokens':200000}
    async def get_server_info(self): return {'commands':[{'name':'cost','description':'x'}]}
    async def receive_messages(self):
        while True:
            t=await self.q.get(); t=t if isinstance(t,str) else 'x'
            async for m in self.turn(t): yield m
    async def turn(self, t):
        sid=self.s.claude_session_id
        yield _mk('SystemMessage', {'subtype':'init','data':{'session_id':sid,'model':'fake','tools':[],'permissionMode':'default'}})
        p=t.split()
        if p[:1]==['stream']:
            n=int(p[1]); k=int(p[2]); gap=float(p[3]) if len(p)>3 else 0.01; full=''
            words='Lorem `ipsum` dolor sit **amet** consectetur adipiscing elit sed do eiusmod tempor. '
            for i in range(n):
                d=(words*(k//len(words)+1))[:k]
                if i%25==24: d='\n\n'            # paragraphs of ~300 characters
                elif i%200==150: d='\n```python\n'
                elif i%200==170: d='\n```\n'
                elif 150<i%200<170 and i%4==0: d='x = 1\n'
                if len(full)<200000: full+=d
                yield _mk('StreamEvent', {'event':{'type':'content_block_delta','delta':{'type':'text_delta','text':d}},'parent_tool_use_id':None})
                if gap: await asyncio.sleep(gap)
            yield _mk('AssistantMessage', {'content':[_mk('TextBlock',{'text':full})],'parent_tool_use_id':None,'error':None})
        elif p[:1]==['tools']:
            for i in range(int(p[1])):
                tid=uuid.uuid4().hex
                yield _mk('AssistantMessage', {'content':[_mk('ToolUseBlock',{'id':tid,'name':'Bash','input':{'command':'echo '+str(i)}})],'parent_tool_use_id':None,'error':None})
                yield _mk('UserMessage', {'content':[_mk('ToolResultBlock',{'tool_use_id':tid,'content':'ok '*50,'is_error':False})],'parent_tool_use_id':None})
        else:
            yield _mk('AssistantMessage', {'content':[_mk('TextBlock',{'text':'echo: '+t})],'parent_tool_use_id':None,'error':None})
        yield _mk('ResultMessage', {'is_error':False,'total_cost_usd':0.0,'duration_ms':5,'num_turns':1,'usage':{},'session_id':sid})
