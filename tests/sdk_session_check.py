"""SdkSession (terminal/sdk_session.py) sem gastar cota: client falso no lugar do ClaudeSDKClient.

python tests/sdk_session_check.py
"""
import json
import os
import sys
import tempfile
import time
import uuid

os.environ["LOCALAPPDATA"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from terminal.sdk_session import SdkSession  # noqa: E402
from terminal.hook_state import read_state  # noqa: E402

PASS, FAIL = 0, 0


def check(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ok  ", label)
    else:
        FAIL += 1
        print("  FAIL", label)


def msg(cls, **fields):
    return type(cls, (), fields)()


class Ctx:
    suggestions = ["rule"]


class FakeClient:
    def __init__(self, session):
        self.s = session
        self.prompts = []

    async def query(self, text):
        self.prompts.append(text)

    async def receive_response(self):
        yield msg("AssistantMessage", content=[msg("ToolUseBlock", id="t1", name="Bash", input={"command": "mkdir x"})],
                  parent_tool_use_id=None, error=None)
        r = await self.s._can_use("Bash", {"command": "mkdir x"}, Ctx())
        yield msg("UserMessage", content=[msg("ToolResultBlock", tool_use_id="t1", content="", is_error=False)],
                  parent_tool_use_id=None)
        yield msg("AssistantMessage", content=[msg("TextBlock", text="decisao " + type(r).__name__)],
                  parent_tool_use_id=None, error=None)
        yield msg("ResultMessage", is_error=False, total_cost_usd=0.0, duration_ms=5, num_turns=1,
                  usage={}, session_id=self.s.claude_session_id)

    async def disconnect(self):
        pass


def pump(s, until, timeout=5.0, on=None):
    t0 = time.time()
    seen = []
    while time.time() - t0 < timeout:
        d = s.read()
        if not d:
            time.sleep(0.01)
            continue
        e = json.loads(d)
        seen.append(e)
        if on:
            on(e)
        if until(e):
            break
    return seen


s = SdkSession("tabX", "g", tempfile.gettempdir())
fake = FakeClient(s)


async def _fake_ensure():
    return fake


s._ensure_client = _fake_ensure

print("prompt cru (Hermes/send_prompt) vira prompt")
s.write("\x1b[200~oi mundo\x1b[201~\r")
states = {}


def on(e):
    if e["t"] == "perm":
        states["perm"] = (read_state("tabX") or {}).get("status")
        s.write(json.dumps({"type": "sdk.permission", "rid": e["rid"], "decision": "deny"}))


seen = pump(s, lambda e: e["t"] == "result", on=on)
types = [e["t"] for e in seen]
if os.environ.get("SDK_CHECK_DEBUG"):
    print("   eventos:", [(e["t"], e.get("text", "")[:200]) for e in seen])
check(fake.prompts == ["oi mundo"], "o client recebeu o texto sem bracketed paste nem Enter")
check(types[:1] == ["user"], "primeiro evento é o prompt do usuário")
check("tool" in types and "tool_result" in types, "tool_use e tool_result viram eventos")
check(states.get("perm") == "tooluse", "pedido de permissão deixa a aba em tooluse (amarelo)")
check(any(e["t"] == "perm_done" and e["decision"] == "deny" for e in seen), "decisão negar volta como perm_done")
check(any(e["t"] == "text" and "PermissionResultDeny" in e["text"] for e in seen), "negar chega ao SDK como PermissionResultDeny")
time.sleep(0.2)
check((read_state("tabX") or {}).get("status") == "ready", "fim do turno deixa a aba ready")

print("snapshot ao reconectar")
s.write('{"type": "sdk.hello"}')
snap = pump(s, lambda e: e["t"] == "snapshot")
ev = snap[-1] if snap else {}
check(ev.get("t") == "snapshot" and len(ev.get("events", [])) >= 5, "sdk.hello devolve o histórico")
check(ev.get("busy") is False, "snapshot diz que não está trabalhando")

print("Sempre permitir manda as sugestões")
fake2 = FakeClient(s)


async def _fake_ensure2():
    return fake2


s._ensure_client = _fake_ensure2
s.write(json.dumps({"type": "sdk.prompt", "text": "de novo"}))
seen = pump(s, lambda e: e["t"] == "result",
           on=lambda e: e["t"] == "perm" and s.write(json.dumps({"type": "sdk.permission", "rid": e["rid"], "decision": "always"})))
check(any(e["t"] == "text" and "PermissionResultAllow" in e["text"] for e in seen), "sempre chega como PermissionResultAllow")

s.kill()
time.sleep(0.3)
check(s.is_alive is False, "kill encerra a sessão")

print("fechar a aba com aprovação pendente")


class HangingClient(FakeClient):
    async def receive_response(self):
        await self.s._can_use("Bash", {"command": "rm x"}, Ctx())
        yield msg("ResultMessage", is_error=False, total_cost_usd=0.0, duration_ms=5, num_turns=1,
                  usage={}, session_id=self.s.claude_session_id)

    async def interrupt(self):
        pass


s3 = SdkSession("tabK", "g", tempfile.gettempdir())
hang = HangingClient(s3)


async def _hang_ensure():
    return hang


s3._ensure_client = _hang_ensure
s3.write(json.dumps({"type": "sdk.prompt", "text": "x"}))
pump(s3, lambda e: e["t"] == "perm")
s3.kill()
s3._thread.join(timeout=5)
check(not s3._thread.is_alive(), "worker sai mesmo com aprovação pendente")

print("aba restaurada que nunca recebeu prompt")
s4 = SdkSession("tabN", "g", tempfile.gettempdir(), claude_session_id=str(uuid.uuid4()), resume=True)
check(s4._resume is False, "sem transcript não tenta resume (usa session_id novo)")
s4.kill()
check(s.write("x") is False, "write depois do kill é ignorado")

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
