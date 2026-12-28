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

import claude_agent_sdk  # noqa: E402,F401  (2 s to import: not inside the first turn's deadline)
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

    async def receive_messages(self):
        # como o processo real: um fluxo só; cada query solta as mensagens do seu turno
        import asyncio
        seen = 0
        while True:
            while len(self.prompts) <= seen:
                await asyncio.sleep(0.01)
            seen += 1
            async for m in self.receive_response():
                yield m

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

print("imagem colada, streaming, diff, pergunta e erro")


class RichClient(FakeClient):
    async def query(self, prompt):
        if isinstance(prompt, str):
            self.prompts.append(prompt)
        else:
            self.prompts.append([m async for m in prompt])

    async def receive_response(self):
        yield msg("StreamEvent", event={"type": "content_block_delta", "delta": {"type": "text_delta", "text": "pen"}},
                  parent_tool_use_id=None)
        yield msg("AssistantMessage", content=[msg("TextBlock", text="pensando"),
                                               msg("ToolUseBlock", id="e1", name="Edit",
                                                   input={"file_path": "a.py", "old_string": "x = 1", "new_string": "x = 2"})],
                  parent_tool_use_id=None, error=None)
        q = {"questions": [{"question": "Cor?", "header": "Cor", "multiSelect": False,
                            "options": [{"label": "Azul", "description": ""}, {"label": "Verde", "description": ""}]}]}
        r = await self.s._can_use("AskUserQuestion", q, Ctx())
        self.answer = r
        yield msg("ResultMessage", is_error=True, total_cost_usd=0.0, duration_ms=5, num_turns=1,
                  usage={}, session_id=self.s.claude_session_id)


s5 = SdkSession("tabR", "g", tempfile.gettempdir())
rich = RichClient(s5)


async def _rich_ensure():
    return rich


s5._ensure_client = _rich_ensure
asked = {}


def on5(e):
    if e["t"] == "ask":
        asked["status"] = (read_state("tabR") or {}).get("status")
        asked["q"] = e["questions"]
        s5.write(json.dumps({"type": "sdk.answer", "rid": e["rid"], "answers": {"Cor?": "Verde"}}))


png = "iVBORw0KGgo="
s5.write(json.dumps({"type": "sdk.prompt", "text": "veja", "images": [{"media_type": "image/png", "data": png},
                                                                       {"media_type": "text/html", "data": "x"}]}))
seen = pump(s5, lambda e: e["t"] == "result", on=on5)
p0 = rich.prompts[0] if rich.prompts else None
check(isinstance(p0, list) and len(p0) == 1, "prompt com imagem vai como mensagem stream-json, não str")
content = (p0[0]["message"]["content"] if isinstance(p0, list) and p0 else [])
check([c["type"] for c in content] == ["image", "text"], "imagem válida + texto; tipo não-imagem descartado")
check(any(e["t"] == "user" and e.get("images") == 1 for e in seen), "evento user conta as imagens")
check(any(e["t"] == "delta" and e["text"] == "pen" for e in seen), "StreamEvent de texto vira delta")
tool = next((e for e in seen if e["t"] == "tool"), {})
check(tool.get("diff") == [{"file": "a.py", "old": "x = 1", "new": "x = 2"}], "Edit leva o diff estruturado")
check(asked.get("status") == "waiting", "AskUserQuestion deixa a aba roxa (waiting)")
check(asked.get("q", [{}])[0].get("question") == "Cor?", "evento ask leva as perguntas")
ans = getattr(rich, "answer", None)
check(type(ans).__name__ == "PermissionResultAllow" and (ans.updated_input or {}).get("answers") == {"Cor?": "Verde"},
      "resposta volta como updated_input.answers")
check(any(e["t"] == "result" and e.get("ts") for e in seen), "result leva ts (cache)")
time.sleep(0.2)
check((read_state("tabR") or {}).get("status") == "error", "turno com erro deixa a aba vermelha (error)")
s5.write('{"type": "sdk.hello"}')
snap = pump(s5, lambda e: e["t"] == "snapshot")
check(snap and not any(e["t"] == "delta" for e in snap[-1]["events"]), "deltas não entram no snapshot")
rich.prompts.clear()
s5.write(json.dumps({"type": "sdk.prompt", "text": "só texto"}))
pump(s5, lambda e: e["t"] == "ask", on=on5)
pump(s5, lambda e: e["t"] == "result")
check(rich.prompts[:1] == ["só texto"], "prompt sem imagem continua str")
s5.kill()

print("config ao vivo: modelo, permissão, effort e % de contexto")


class CfgClient(FakeClient):
    def __init__(self, session):
        super().__init__(session)
        self.calls = []
        self.disconnected = False

    async def set_model(self, model):
        self.calls.append(("model", model))

    async def set_permission_mode(self, mode):
        self.calls.append(("mode", mode))

    async def get_context_usage(self):
        return {"percentage": 37, "totalTokens": 74000, "maxTokens": 200000}

    async def receive_response(self):
        yield msg("ResultMessage", is_error=False, total_cost_usd=0.0, duration_ms=5, num_turns=1,
                  usage={}, session_id=self.s.claude_session_id)

    async def disconnect(self):
        self.disconnected = True


s6 = SdkSession("tabC", "g", tempfile.gettempdir(), options={"effort": "high"})
check(s6._options().effort == "high", "effort do config entra no ClaudeAgentOptions")
cfg = CfgClient(s6)


async def _cfg_ensure():
    s6._client = cfg
    return cfg


s6._ensure_client = _cfg_ensure
s6.write(json.dumps({"type": "sdk.prompt", "text": "oi"}))
seen = pump(s6, lambda e: e["t"] == "ctx")
ctx = next((e for e in seen if e["t"] == "ctx"), {})
check(ctx.get("pct") == 37 and ctx.get("max") == 200000, "fim do turno manda o % de contexto")
time.sleep(0.1)
s6.write(json.dumps({"type": "sdk.config", "model": "sonnet", "permission_mode": "acceptEdits"}))
seen = pump(s6, lambda e: e["t"] == "status")
check(("model", "sonnet") in cfg.calls and ("mode", "acceptEdits") in cfg.calls, "modelo e permissão trocam no client vivo")
conf = next((e for e in seen if e["t"] == "config"), {})
check(conf.get("model") == "sonnet" and conf.get("mode") == "acceptEdits", "evento config devolve o estado novo")
check(not cfg.disconnected, "modelo/permissão não derrubam o processo")
s6.write(json.dumps({"type": "sdk.config", "permission_mode": "nada-disso"}))
seen = pump(s6, lambda e: e["t"] == "config")
check(seen and seen[-1].get("mode") == "acceptEdits", "modo inválido é ignorado")
s6.write(json.dumps({"type": "sdk.config", "effort": "max"}))
pump(s6, lambda e: e["t"] == "status")
time.sleep(0.1)
check(cfg.disconnected and s6._client is None, "effort solta o processo (entra no próximo connect)")
check(s6._options().effort == "max" and s6._options().model == "sonnet", "reconnect usa effort e modelo novos")
s6.write('{"type": "sdk.hello"}')
seen = pump(s6, lambda e: e["t"] == "ctx")
check(any(e["t"] == "config" for e in seen) and any(e["t"] == "ctx" for e in seen), "hello repinta config e contexto")
s6.kill()


class HangCtxClient(CfgClient):
    async def get_context_usage(self):
        import asyncio
        await asyncio.sleep(60)


s7 = SdkSession("tabH", "g", tempfile.gettempdir())
hc = HangCtxClient(s7)


async def _hc_ensure():
    s7._client = hc
    return hc


s7._ensure_client = _hc_ensure
s7.write(json.dumps({"type": "sdk.prompt", "text": "oi"}))
pump(s7, lambda e: e["t"] == "result")
time.sleep(0.3)
check((read_state("tabH") or {}).get("status") == "ready", "get_context_usage travado não segura a aba azul")
s7._handle(msg("SystemMessage", subtype="init", data={"permissionMode": "plan"}))
check(s7._permission_mode == "plan", "modo vindo do init (CLI trocou sozinho) vira o modo da aba")
s7.kill()

print("igual ao CLI: nada sobrescreve o settings.json por padrão")
s8 = SdkSession("tabI", "g", tempfile.gettempdir())
o8 = s8._options()
check(o8.permission_mode is None, "sem config o modo fica com o defaultMode do settings.json")
_orig_env = _sdkmod_env = __import__("terminal.sdk_session", fromlist=["x"])
_saved = _sdkmod_env._user_settings_env
_sdkmod_env._user_settings_env = lambda k: "1"
check(json.loads(s8._options().settings)["env"]["CLAUDE_CODE_EXPERIMENTAL_CODE_MODE"] == "1",
      "Code Mode ligado no settings.json vai pela flag --settings (só ela liga no SDK, medido)")
_sdkmod_env._user_settings_env = lambda k: None
check(not s8._options().settings, "sem Code Mode no settings.json: nenhuma flag")
_sdkmod_env._user_settings_env = _saved
check(o8.setting_sources is None, "sem setting_sources: o CLI carrega as mesmas fontes do TUI")
check(isinstance(o8.system_prompt, dict) and o8.system_prompt.get("preset") == "claude_code"
      and "append" not in o8.system_prompt, "system prompt do Claude Code (None viraria --system-prompt vazio)")
s8._handle(msg("SystemMessage", subtype="init", data={"permissionMode": "auto"}))
check(s8._permission_mode == "auto" and s8._options().permission_mode == "auto", "init preenche o modo e o reconnect mantém")
s8.kill()
s9 = SdkSession("tabJ", "g", tempfile.gettempdir(), options={"permission_mode": "plan", "code_mode": False})
o9 = s9._options()
check(o9.permission_mode == "plan" and json.loads(o9.settings)["env"]["CLAUDE_CODE_EXPERIMENTAL_CODE_MODE"] == "0",
      "config.json explícito ainda contraria o settings.json")
s9.kill()

print("agent em background: aba trabalhando até o turno que o CLI abre sozinho")
import asyncio as _aio
import terminal.sdk_session as _sdkmod


def _bgc(tasks):
    return msg("SystemMessage", subtype="background_tasks_changed", data={"tasks": tasks})


_RESULT = dict(is_error=False, total_cost_usd=0.0, duration_ms=5, num_turns=1, usage={})


class BgClient(FakeClient):
    """Sequência medida no CLI real (2026-12-16): result logo depois do disparo; quando o agent
    acaba, background_tasks_changed vazio + init + assistant + result, sem query."""
    def __init__(self, session, auto_turn=True):
        super().__init__(session)
        self.go = False
        self.auto_turn = auto_turn

    async def receive_messages(self):
        while not self.prompts:
            await _aio.sleep(0.01)
        yield msg("AssistantMessage", content=[msg("ToolUseBlock", id="a1", name="Agent", input={})],
                  parent_tool_use_id=None, error=None)
        yield _bgc([{"task_id": "ag1", "description": "rodar testes"}])
        yield msg("AssistantMessage", content=[msg("TextBlock", text="disparei")], parent_tool_use_id=None, error=None)
        yield msg("ResultMessage", session_id=self.s.claude_session_id, **_RESULT)
        while not self.go:
            await _aio.sleep(0.01)
        yield msg("TaskNotificationMessage", task_id="ag1", status="completed", data={"task_id": "ag1", "status": "completed"})
        yield _bgc([])
        if self.auto_turn:
            yield msg("SystemMessage", subtype="init", data={})
            yield msg("AssistantMessage", content=[msg("TextBlock", text="agent terminou")], parent_tool_use_id=None, error=None)
            yield msg("ResultMessage", session_id=self.s.claude_session_id, **_RESULT)
        while True:
            await _aio.sleep(1)


s11 = SdkSession("tabBG", "g", tempfile.gettempdir())
bgc = BgClient(s11)


async def _bg_ensure():
    s11._client = bgc
    return bgc


s11._ensure_client = _bg_ensure
s11.write(json.dumps({"type": "sdk.prompt", "text": "dispara um agent"}))
seen = pump(s11, lambda e: e["t"] == "busy" and e.get("bg") == 1 and not e.get("busy"))
time.sleep(0.2)
check((read_state("tabBG") or {}).get("status") == "running", "turno fechou com agent vivo: aba continua trabalhando")
check(any(e["t"] == "busy" and e.get("bg") == 1 for e in seen), "UI recebe a contagem de agents")
bgc.go = True
seen = pump(s11, lambda e: e["t"] == "result")
check(any(e["t"] == "text" and e.get("text") == "agent terminou" for e in seen), "turno aberto pelo CLI aparece na aba")
time.sleep(0.3)
check((read_state("tabBG") or {}).get("status") == "ready", "fim do turno automático deixa a aba pronta")
check(not s11._busy and not s11._bg, "sem turno nem agent pendente")
s11.kill()

_sdkmod.BG_SETTLE_S = 0.2
s12 = SdkSession("tabBG2", "g", tempfile.gettempdir())
bgc2 = BgClient(s12, auto_turn=False)


async def _bg_ensure2():
    s12._client = bgc2
    return bgc2


s12._ensure_client = _bg_ensure2
s12.write(json.dumps({"type": "sdk.prompt", "text": "dispara"}))
pump(s12, lambda e: e["t"] == "busy" and e.get("bg") == 1 and not e.get("busy"))
bgc2.go = True
time.sleep(0.8)
check((read_state("tabBG2") or {}).get("status") == "ready", "agent morto sem turno automático: aba fica pronta depois do settle")
s12.kill()

print("agents: eventos agent (Started/Progress/Notification), snapshot e think")


class AgentClient(FakeClient):
    """Chamada de Agent em primeiro plano, sequência medida (CLI 2.1.348, 2026-12-16)."""
    async def receive_messages(self):
        while not self.prompts:
            await _aio.sleep(0.01)
        yield msg("AssistantMessage", content=[msg("ToolUseBlock", id="toolu_X", name="Agent",
                  input={"description": "Contar linhas", "subagent_type": "general-purpose", "prompt": "wc"})],
                  parent_tool_use_id=None, error=None)
        yield msg("SystemMessage", subtype="thinking_tokens", data={"estimated_tokens": 1234, "estimated_tokens_delta": 200})
        yield msg("TaskStartedMessage", task_id="tk1", tool_use_id="toolu_X", description="Contar linhas do main.py",
                  task_type="local_agent", data={})
        yield msg("TaskProgressMessage", task_id="tk1", tool_use_id="toolu_X", description="Running wc -l",
                  last_tool_name="Bash", usage={"total_tokens": 4100, "tool_uses": 1, "duration_ms": 3000}, data={})
        yield msg("TaskUpdatedMessage", task_id="tk1", data={"patch": {"status": "completed"}})
        yield msg("TaskNotificationMessage", task_id="tk1", tool_use_id="toolu_X", status="completed", summary="285",
                  usage={"total_tokens": 4300, "tool_uses": 2, "duration_ms": 5000}, data={})
        yield msg("ResultMessage", session_id=self.s.claude_session_id, **_RESULT)
        while True:
            await _aio.sleep(1)


s13 = SdkSession("tabAG", "g", tempfile.gettempdir())
agc = AgentClient(s13)


async def _ag_ensure():
    s13._client = agc
    return agc


s13._ensure_client = _ag_ensure
s13.write(json.dumps({"type": "sdk.prompt", "text": "conta"}))
seen = pump(s13, lambda e: e["t"] == "result")
ags = [e for e in seen if e["t"] == "agent"]
check(len(ags) == 4, "eventos agent: Started, Progress, Updated, Notification (%d)" % len(ags))
st = ags[0] if ags else {}
check(st.get("name") == "Contar linhas do main.py" and st.get("tool_use_id") == "toolu_X" and st.get("type") == "general-purpose",
      "Started: nome, tool_use_id e subagent_type (da tool)")
pg = next((e for e in ags if e.get("step")), {})
check(pg.get("step") == "Running wc -l" and pg.get("last_tool") == "Bash" and pg.get("tokens") == 4100
      and pg.get("tool_uses") == 1 and pg.get("ms") == 3000 and pg.get("status") == "running", "Progress: passo, tool, uso")
fin = ags[-1] if ags else {}
check(fin.get("status") == "completed" and fin.get("summary") == "285" and fin.get("tokens") == 4300, "Notification: status, summary, uso final")
check(any(e["t"] == "think" and e.get("tokens") == 1234 for e in seen), "thinking_tokens vira evento think")
check(not any(e["t"] in ("agent", "think") for e in s13._history), "agent/think não entram no histórico do snapshot")
s13.write(json.dumps({"type": "sdk.hello"}))
snap = pump(s13, lambda e: e["t"] == "snapshot")[-1]
check([a["task_id"] for a in snap.get("agents", [])] == ["tk1"] and snap["agents"][0]["status"] == "completed",
      "snapshot leva os agents")
for i in range(30):
    s13._agent_update(msg("TaskStartedMessage", task_id="old%d" % i, description="a", task_type="local_agent", data={}), "TaskStartedMessage")
    s13._agent_update(msg("TaskNotificationMessage", task_id="old%d" % i, status="completed", data={}), "TaskNotificationMessage")
check(len(s13._agents) == _sdkmod.AGENTS_MAX, "dict de agents tem teto (%d)" % len(s13._agents))
s13._agents.clear()
for nm, kw in (("TaskStartedMessage", dict(description="npm test", task_type="local_bash", tool_use_id="toolu_B")),
               ("TaskProgressMessage", dict(description="rodando")),
               ("TaskNotificationMessage", dict(status="completed"))):
    s13._agent_update(msg(nm, task_id="bash1", data={}, **kw), nm)
check("bash1" not in s13._agents, "Bash em background (local_bash) não vira card de agent")
s13._agent_update(msg("TaskStartedMessage", task_id="live1", description="vivo", task_type="local_agent", data={}), "TaskStartedMessage")
s13._client = agc
_aio.run_coroutine_threadsafe(s13._release(None), s13._loop).result(5)
check(s13._agents["live1"]["status"] == "stopped", "processo solto: agent vivo vira stopped (chip e timer não travam)")
s13.kill()

print("limites 5h/semana: rate_limit_event real (utilization de cima vazio, janelas em unifiedWindows)")
from types import SimpleNamespace
s10 = SdkSession("tabK", "g", tempfile.gettempdir())
raw = {"status": "allowed", "resetsAt": 1797426000, "rateLimitType": "five_hour",
       "unifiedWindows": {"five_hour": {"utilization": 0.02, "resetsAt": 1797426000, "status": "allowed"},
                          "seven_day": {"utilization": 0.24, "resetsAt": 1797886800, "status": "allowed"}}}
s10._handle(msg("RateLimitEvent", rate_limit_info=SimpleNamespace(rate_limit_type="five_hour", utilization=None,
                                                                   resets_at=1797426000, status="allowed", raw=raw)))
rl = {r["kind"]: r for r in (s10.usage or {}).get("rate_limits", [])}
check(rl.get("five_hour", {}).get("percentUsed") == 2.0 and rl.get("seven_day", {}).get("percentUsed") == 24.0,
      "as duas janelas saem do unifiedWindows")
check(str(rl.get("seven_day", {}).get("resetsAt", "")).endswith("Z"), "resetsAt em ISO pro usage-limits.js")
s10.kill()

print("slash commands: get_server_info filtrado, evento, snapshot e cache em disco")
import asyncio
from terminal import sdk_session as _ss

INFO = {"commands": [
    {"name": "compact", "description": "Compacta (user)", "argumentHint": "[instrucoes]", "descriptionEnding": "(user)"},
    {"name": "doctor", "description": "so TUI", "argumentHint": ""},
    {"name": "anthropic-skills:pdf", "description": "x" * 400, "argumentHint": ""},
    {"name": "compact", "description": "dup"},
    {"description": "sem nome"},
]}


class CmdClient(FakeClient):
    def __init__(self, session, info=INFO, hang=False):
        super().__init__(session)
        self.info, self.hang = info, hang

    async def get_server_info(self):
        if self.hang:
            await asyncio.sleep(60)
        if isinstance(self.info, Exception):
            raise self.info
        return self.info


cwd1 = tempfile.mkdtemp()
cwd2 = tempfile.mkdtemp()
s13 = SdkSession("tabC", "g", cwd1)
c13 = CmdClient(s13)
fut = asyncio.run_coroutine_threadsafe(s13._load_commands(c13), s13._loop)
fut.result(5)
names = [c["name"] for c in s13._commands]
check(names == ["compact", "anthropic-skills:pdf"], "terminal_slash_commands e duplicado/sem nome ficam fora")
check(s13._commands[0] == {"name": "compact", "description": "Compacta", "hint": "[instrucoes]"}, "sufixo (user) cortado, hint mapeado")
check(len(s13._commands[1]["description"]) <= _ss.DESC_MAX, "descricao limitada")
evs = pump(s13, lambda e: e["t"] == "commands", timeout=2)
check(evs and evs[-1]["t"] == "commands" and len(evs[-1]["list"]) == 2, "evento commands emitido")
s13.write(json.dumps({"type": "sdk.hello"}))
snap = [e for e in pump(s13, lambda e: e["t"] == "snapshot", timeout=2) if e["t"] == "snapshot"]
check(snap and len(snap[0]["commands"]) == 2, "snapshot leva a lista")
check(not any(e["t"] == "commands" for e in s13._history), "commands fora do historico")
s14 = SdkSession("tabD", "g", cwd1)
s14.write(json.dumps({"type": "sdk.hello"}))
snap = [e for e in pump(s14, lambda e: e["t"] == "snapshot", timeout=2) if e["t"] == "snapshot"]
check(snap and [c["name"] for c in snap[0]["commands"]] == names, "aba restaurada (sem connect) usa o cache do cwd")
s15 = SdkSession("tabE", "g", cwd2)
s15.write(json.dumps({"type": "sdk.hello"}))
snap = [e for e in pump(s15, lambda e: e["t"] == "snapshot", timeout=2) if e["t"] == "snapshot"]
check(snap and len(snap[0]["commands"]) == 2, "cwd sem cache cai no ultimo de qualquer cwd")
s16 = SdkSession("tabF", "g", cwd2)
for bad in (RuntimeError("boom"), {"commands": []}):
    asyncio.run_coroutine_threadsafe(s16._load_commands(CmdClient(s16, info=bad)), s16._loop).result(5)
check(s16._commands == [], "falha/lista vazia nao derruba nem apaga")
_ss.COMMANDS_TIMEOUT_S = 0.2
asyncio.run_coroutine_threadsafe(s16._load_commands(CmdClient(s16, hang=True)), s16._loop).result(5)
check(s16._commands == [], "timeout do get_server_info nao trava")
for x in (s13, s14, s15, s16):
    x.kill()

print("modo bash: !cmd roda no shell sem o modelo, cd persiste, saída vai no próximo prompt")


class QuickClient(FakeClient):
    async def receive_response(self):
        yield msg("ResultMessage", is_error=False, total_cost_usd=0.0, duration_ms=5, num_turns=1,
                  usage={}, session_id=self.s.claude_session_id)


bang_dir = tempfile.mkdtemp()
os.makedirs(os.path.join(bang_dir, "sub"))
s17 = SdkSession("tabBang", "g", bang_dir)
qc = QuickClient(s17)


async def _q_ensure():
    s17._client = qc
    return qc


s17._ensure_client = _q_ensure
s17.write(json.dumps({"type": "sdk.prompt", "text": "!cd sub && echo oi-bang"}))
seen = pump(s17, lambda e: e["t"] == "bang_out", timeout=30)
out = [e for e in seen if e["t"] == "bang_out"][-1:]
check(out and out[0]["text"] == "oi-bang" and out[0]["code"] == 0, "saída e código do !cmd")
check(out and str(out[0].get("cwd") or "").lower().endswith("sub"), "cd muda a pasta do próximo !")
check(not any(e["t"] in ("user", "busy") for e in seen) and qc.prompts == [], "! não abre turno nem chama o modelo")
s17.write(json.dumps({"type": "sdk.prompt", "text": "!pwd -W"}))
seen = pump(s17, lambda e: e["t"] == "bang_out", timeout=30)
check(any(e["t"] == "bang_out" and e["text"].lower().endswith("/sub") for e in seen), "cd persiste entre comandos")
s17.write(json.dumps({"type": "sdk.prompt", "text": "e aí?"}))
seen = pump(s17, lambda e: e["t"] == "result")
sent = qc.prompts[-1] if qc.prompts else ""
check("<bash-input>cd sub && echo oi-bang</bash-input>" in sent and "oi-bang</bash-stdout>" in sent and sent.endswith("e aí?"),
      "próximo prompt leva as saídas antes do texto")
user = [e for e in seen if e["t"] == "user"]
check(user and user[0]["text"] == "e aí?", "bolha mostra só o texto digitado")
s17.write(json.dumps({"type": "sdk.prompt", "text": "de novo"}))
pump(s17, lambda e: e["t"] == "result")
check("<bash-input>" not in qc.prompts[-1], "saída do ! vai uma vez só")
s17.kill()

print("mensagem no meio do turno (steer / now / later)")


class SteerClient(FakeClient):
    """Turno 1 fica parado numa tool até `go`. split=False: a injetada entra no mesmo turno (um
    result, como o steer medido). split=True: result, e o CLI abre outro turno pra ela (now)."""
    def __init__(self, session, split=False):
        super().__init__(session)
        self.go = False
        self.split = split
        self.sent = []   # mensagens stream-json (dict) mandadas

    async def query(self, prompt):
        if isinstance(prompt, str):
            self.prompts.append(prompt)
            return
        async for m in prompt:
            self.sent.append(m)
            self.prompts.append(m)

    async def receive_messages(self):
        n = 0
        while True:
            while len(self.prompts) <= n:
                await _aio.sleep(0.01)
            n = len(self.prompts)
            yield msg("AssistantMessage", content=[msg("ToolUseBlock", id="s1", name="Bash", input={"command": "sleep"})],
                      parent_tool_use_id=None, error=None)
            while not self.go:
                await _aio.sleep(0.01)
            self.go = False
            if self.split:
                yield msg("ResultMessage", session_id=self.s.claude_session_id, **_RESULT)
                await _aio.sleep(0.3)
                yield msg("SystemMessage", subtype="init", data={})
            yield msg("AssistantMessage", content=[msg("TextBlock", text="fim")], parent_tool_use_id=None, error=None)
            yield msg("ResultMessage", session_id=self.s.claude_session_id, **_RESULT)
            n = len(self.prompts)


def _steer_session(tab, split=False, mode=None):
    ss = SdkSession(tab, "g", tempfile.gettempdir())
    cl = SteerClient(ss, split)

    async def _ens():
        ss._client = cl
        return cl
    ss._ensure_client = _ens
    if mode:
        ss.write(json.dumps({"type": "sdk.config", "steer": mode}))
        pump(ss, lambda e: e["t"] == "config")
    ss.write(json.dumps({"type": "sdk.prompt", "text": "roda o sleep"}))
    pump(ss, lambda e: e["t"] == "tool")
    return ss, cl


s18, sc = _steer_session("tabSteer")
check(s18._config().get("steer") == "steer", "padrão é steer")
s18.write(json.dumps({"type": "sdk.prompt", "text": "também BANANA"}))
seen = pump(s18, lambda e: e["t"] == "user")
check(any(e["t"] == "user" and e.get("steer") == "steer" for e in seen), "bolha marcada como no meio do turno")
time.sleep(0.2)
check(len(sc.sent) == 1 and "priority" not in sc.sent[0]
      and sc.sent[0]["message"]["content"][-1]["text"] == "também BANANA", "steer vai na hora, sem priority")
s18.write("\x1b[200~prompt do hermes\x1b[201~\r")
time.sleep(0.3)
check(len(sc.prompts) == 2, "prompt cru (Hermes) com turno rodando espera na fila")
sc.go = True
pump(s18, lambda e: e["t"] == "result")
time.sleep(0.5)
check((read_state("tabSteer") or {}).get("status") == "running", "Stop espera o settle (injetada pode abrir turno)")
seen = pump(s18, lambda e: e["t"] == "user" and "hermes" in e.get("text", ""), timeout=6)
check(any(e["t"] == "user" and e["text"] == "prompt do hermes" for e in seen), "fila do Hermes roda depois do turno")
sc.go = True
pump(s18, lambda e: e["t"] == "result")
s18.kill()

s19, nc = _steer_session("tabNow", split=True, mode="now")
s19.write(json.dumps({"type": "sdk.prompt", "text": "para e faz X"}))
pump(s19, lambda e: e["t"] == "user")
time.sleep(0.2)
check(nc.sent and nc.sent[0].get("priority") == "now", "now vai com priority now")
nc.go = True
seen = pump(s19, lambda e: e["t"] == "result")
time.sleep(0.15)
check((read_state("tabNow") or {}).get("status") == "running", "entre os dois turnos a aba não pisca Stop")
seen += pump(s19, lambda e: e["t"] == "result")
check(sum(1 for e in seen if e["t"] == "result") == 2, "turno novo da injetada aparece")
check(not any(e["t"] == "status" and "sozinho" in e.get("text", "") for e in seen), "sem aviso de agent em background")
time.sleep(0.4)
check((read_state("tabNow") or {}).get("status") == "ready", "Stop no fim do turno da injetada")
s19.kill()

s20, lc = _steer_session("tabLater", mode="later")
s20.write(json.dumps({"type": "sdk.prompt", "text": "depois"}))
time.sleep(0.3)
check(lc.sent == [] and len(lc.prompts) == 1, "later espera o turno acabar")
lc.go = True
seen = pump(s20, lambda e: e["t"] == "user" and e.get("text") == "depois")
check(any(e["t"] == "user" and e["text"] == "depois" and not e.get("steer") for e in seen), "later vira o próximo turno")
lc.go = True
pump(s20, lambda e: e["t"] == "result")
s20.write(json.dumps({"type": "sdk.config", "steer": "xpto"}))
seen = pump(s20, lambda e: e["t"] == "config")
check(seen and seen[-1].get("steer") == "later", "modo inválido é ignorado")
s20.kill()

print("processo adiantado e solto sem prompt: o próximo não tenta retomar conversa que não existe")
asked = []


class WarmClient(FakeClient):
    def __init__(self, options):
        super().__init__(s21)
        asked.append((options.session_id, options.resume))

    async def connect(self):
        pass


real_client, claude_agent_sdk.ClaudeSDKClient = claude_agent_sdk.ClaudeSDKClient, WarmClient
s21 = SdkSession("tabWarm", "g", tempfile.gettempdir())
sid = s21.claude_session_id


def soon21(cond):
    end = time.time() + 5
    while not cond() and time.time() < end:
        time.sleep(0.01)


def release21():
    import asyncio
    asyncio.run_coroutine_threadsafe(s21._release(None), s21._loop).result(5)


s21.write(json.dumps({"type": "sdk.warm"}))
soon21(lambda: s21._client is not None)
release21()
s21.write(json.dumps({"type": "sdk.prompt", "text": "oi"}))
pump(s21, lambda e: e["t"] == "result",
     on=lambda e: e["t"] == "perm" and s21.write(json.dumps({"type": "sdk.permission", "rid": e["rid"], "decision": "deny"})))
release21()
s21.write(json.dumps({"type": "sdk.warm"}))
soon21(lambda: len(asked) == 3)
check(asked == [(sid, None), (sid, None), (None, sid)], f"só retoma depois do primeiro prompt {asked}")
s21.kill()
claude_agent_sdk.ClaudeSDKClient = real_client

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
