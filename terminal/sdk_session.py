"""
Aba claude rodando pelo Claude Agent SDK, sem TUI (instancia main.py --sdk).

Plano e medicoes: Docs/plans/2026-12-14-cm-sdk.md. A sessao imita a interface do
PtySession que o ws_server e o PtyManager usam (read/write/resize/kill/is_alive), mas o
que trafega no websocket sao eventos JSON (um por mensagem) em vez de bytes de terminal:

  frontend -> write():  {"type": "sdk.hello"} | {"type": "sdk.prompt", "text"} |
                        {"type": "sdk.permission", "rid", "decision": allow|always|deny} |
                        {"type": "sdk.interrupt"} | {"type": "sdk.config", "model"?,
                        "permission_mode"?, "effort"?}; texto cru (Hermes, send_prompt) vira prompt.
  read() -> frontend:   {"t": "user"|"text"|"tool"|"tool_result"|"perm"|"perm_done"|
                        "result"|"rate"|"task"|"init"|"status"|"error"|"snapshot", ...}

O estado da aba sai pelo hook_state como nas outras (UserPromptSubmit, PermissionAsk,
Stop/StopFailure), entao sidebar, sons, toasts e Hermes nao mudam.

Todo o ciclo de vida do ClaudeSDKClient (connect, query, disconnect) roda numa unica
task (_worker): o client usa um task group do anyio que nao pode ser fechado de outra.
"""

import asyncio
import collections
import json
import os
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from terminal.hook_state import write_event, get_data_dir
from terminal import ui_log
from terminal.transcript import find_transcript, tail_messages

IDLE_RELEASE_S = 600      # sem turno por 10 min: o processo claude sai, o proximo prompt faz resume
BG_SETTLE_S = 8           # último agent acabou e o CLI não abriu turno: a aba fica pronta depois disso
TASK_DONE = {"completed", "failed", "stopped", "killed"}
AGENT_MSGS = ("TaskStartedMessage", "TaskProgressMessage", "TaskUpdatedMessage", "TaskNotificationMessage")
AGENTS_MAX = 20           # agents lembrados pro snapshot (os terminados mais antigos saem primeiro)
HISTORY_MAX = 1500        # eventos guardados pra repintar a aba ao reconectar
HISTORY_MSGS = 400        # mensagens do transcript que uma aba restaurada repinta
SNAPSHOT_MAX = 600
TEXT_MAX = 20000
INPUT_MAX = 1200


# --- lista de slash commands (autocomplete do composer) -------------------------------------
COMMANDS_TIMEOUT_S = 10
DESC_MAX = 160
TUI_ONLY_COMMANDS = ("doctor", "color", "focus", "reload-plugins")   # medido; o init confirma a lista
_commands_lock = threading.Lock()


def _commands_path():
    return get_data_dir() / "sdk_commands.json"


def _clean_commands(info, hidden=()) -> list[dict]:
    """get_server_info()['commands'] -> [{name, description, hint}], sem os comandos só do TUI."""
    raw = info.get("commands") if isinstance(info, dict) else None
    out, seen = [], set(hidden)
    for c in raw if isinstance(raw, list) else []:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "").strip().lstrip("/")
        if not name or name in seen or name.startswith("__"):
            continue
        seen.add(name)
        desc = str(c.get("description") or "").strip()
        ending = str(c.get("descriptionEnding") or "").strip()
        if ending and desc.endswith(ending):
            desc = desc[: -len(ending)].rstrip()
        if len(desc) > DESC_MAX:
            desc = desc[: DESC_MAX - 1].rstrip() + "…"
        out.append({"name": name, "description": desc, "hint": str(c.get("argumentHint") or "").strip()[:80]})
    return out


def _load_cached_commands(cwd: str) -> list[dict]:
    try:
        with _commands_lock, open(_commands_path(), encoding="utf-8") as f:
            data = json.load(f)
        lst = (data.get("by_cwd") or {}).get(cwd) or data.get("latest") or []
        return [c for c in lst if isinstance(c, dict) and c.get("name")]
    except (OSError, ValueError, AttributeError):
        return []


def _save_cached_commands(cwd: str, lst: list[dict]) -> None:
    p = _commands_path()
    tmp = p.with_name(f"{p.stem}.{uuid.uuid4().hex}.tmp")
    try:
        with _commands_lock:
            try:
                with open(p, encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    data = {}
            except (OSError, ValueError):
                data = {}
            by = data.get("by_cwd") if isinstance(data.get("by_cwd"), dict) else {}
            by[cwd] = lst
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"by_cwd": by, "latest": lst}, f, ensure_ascii=False)
            for attempt in range(10):
                try:
                    os.replace(tmp, p)
                    return
                except PermissionError:
                    if attempt == 9:
                        raise
                    time.sleep(0.05 * (attempt + 1))
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


# --- modo bash do composer ("!cmd", como no TUI) -------------------------------------------
BANG_TIMEOUT_S = 120
BANG_OUT_MAX = 8000       # por comando, na tela e no contexto
BANG_CTX_MAX = 20000      # total guardado pro próximo prompt
STEER_MODES = {"steer": "steer (entra no turno)", "now": "now (corta no próximo fim de tool)",
               "later": "later (fila)"}
INJECT_SETTLE_S = 3.0     # espera o turno que a mensagem injetada pode abrir antes de dar Stop
_CWD_MARK = "__CM_CWD__"


def _git_bash() -> str | None:
    """bash do Git for Windows (o mesmo shell do Bash tool). O bash.exe do System32 é o WSL: fora."""
    for c in (os.environ.get("CLAUDE_CODE_GIT_BASH_PATH"), r"C:\Program Files\Git\bin\bash.exe",
              r"C:\Program Files (x86)\Git\bin\bash.exe", shutil.which("bash")):
        if c and os.path.isfile(c) and "system32" not in c.lower():
            return c
    return None


def _run_bang(cmd: str, cwd: str) -> tuple[str, int, str]:
    """Roda `cmd` no Git Bash a partir de `cwd`. Devolve (saída, código, cwd depois), com `cd` valendo."""
    import subprocess
    bash = _git_bash()
    if not bash:
        return "Git Bash não encontrado (CLAUDE_CODE_GIT_BASH_PATH)", 127, cwd
    script = ('cd "$1" || exit 1\n{ ' + cmd + '\n}\n__rc=$?\nprintf "\\n' + _CWD_MARK
              + '%s" "$(pwd -W 2>/dev/null || pwd)"\nexit $__rc')
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_CODE_", "CLAUDECODE"))}
    try:
        r = subprocess.run([bash, "-c", script, "_", cwd], capture_output=True, timeout=BANG_TIMEOUT_S,
                           stdin=subprocess.DEVNULL, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return "tempo esgotado (%ds)" % BANG_TIMEOUT_S, 124, cwd
    except OSError as exc:
        return repr(exc), 126, cwd
    out = r.stdout.decode("utf-8", "replace")
    new_cwd = cwd
    i = out.rfind(_CWD_MARK)
    if i >= 0:
        new_cwd = out[i + len(_CWD_MARK):].strip().replace("/", "\\") or cwd
        out = out[:i].rstrip("\n")
    err = r.stderr.decode("utf-8", "replace").rstrip()
    text = (out + ("\n" if out and err else "") + err).rstrip()
    if len(text) > BANG_OUT_MAX:
        text = text[:BANG_OUT_MAX] + "\n... (cortado)"
    return text, r.returncode, new_cwd


def _short(value, limit: int = INPUT_MAX) -> str:
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, default=str)
        except Exception:
            text = repr(value)
    return text if len(text) <= limit else text[:limit] + " ..."


def _result_text(content) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for c in content:
            if isinstance(c, dict):
                parts.append(c.get("text") or ("[" + str(c.get("type")) + "]"))
            else:
                parts.append(str(c))
        return "\n".join(parts)
    return _short(content)


# Restaurar N abas lê N transcripts: um de cada vez, na ordem de criação (a aba ativa vem
# primeiro, Bridge.open_terminals), em vez de N threads disputando o GIL no boot.
_history_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sdk-history")


def preload_sdk() -> None:
    """Importa o claude_agent_sdk (1 s ou mais) fora do caminho do primeiro prompt."""
    def run():
        try:
            import claude_agent_sdk  # noqa: F401
        except Exception as exc:
            ui_log.log("sdk.preload.failed", src="py", error=repr(exc)[:200])
    threading.Thread(target=run, name="sdk-preload", daemon=True).start()


def _user_settings_env(key: str):
    """Valor de env.<key> no ~/.claude/settings.json (None se não houver ou não abrir)."""
    try:
        with open(os.path.join(os.path.expanduser("~"), ".claude", "settings.json"), encoding="utf-8") as f:
            env = (json.load(f) or {}).get("env") or {}
        value = env.get(key)
        return str(value) if value is not None else None
    except (OSError, ValueError, AttributeError):
        return None


def _strip_terminal_input(data: str) -> str:
    """Texto que chegou como se fosse pro TUI (send_prompt do Hermes): tira o
    bracketed paste e o Enter."""
    return data.replace("\x1b[200~", "").replace("\x1b[201~", "").rstrip("\r\n").replace("\r", "\n")


IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
IMAGE_MAX_B64 = 7_000_000   # ~5 MB de imagem; a API recusa acima disso
IMAGES_MAX = 8
PERMISSION_MODES = ("default", "acceptEdits", "plan", "auto", "bypassPermissions", "dontAsk")
EFFORTS = ("low", "medium", "high", "xhigh", "max")


def _clean_images(raw) -> list:
    """Imagens coladas no composer: [{media_type, data(base64)}], filtradas por tipo e tamanho."""
    out = []
    for im in raw if isinstance(raw, list) else []:
        if not isinstance(im, dict):
            continue
        mt, data = str(im.get("media_type") or ""), im.get("data")
        if mt in IMAGE_TYPES and isinstance(data, str) and 0 < len(data) <= IMAGE_MAX_B64:
            out.append({"media_type": mt, "data": data})
        if len(out) >= IMAGES_MAX:
            break
    return out


DIFF_MAX = 6000


def _diff_of(name, inp) -> list | None:
    """Edit/MultiEdit/Write: [{file, old, new}] pro card mostrar o diff (cortado)."""
    if not isinstance(inp, dict):
        return None
    path = str(inp.get("file_path") or inp.get("path") or "")
    if isinstance(inp.get("old_string"), str) and isinstance(inp.get("new_string"), str):
        return [{"file": path, "old": inp["old_string"][:DIFF_MAX], "new": inp["new_string"][:DIFF_MAX]}]
    if isinstance(inp.get("edits"), list):
        out = [{"file": path, "old": str(e.get("old_string") or "")[:DIFF_MAX], "new": str(e.get("new_string") or "")[:DIFF_MAX]}
               for e in inp["edits"][:10] if isinstance(e, dict)]
        return out or None
    if name == "Write" and isinstance(inp.get("content"), str):
        return [{"file": path, "old": "", "new": inp["content"][:DIFF_MAX]}]
    return None


async def _one(msg: dict):
    yield msg


def _user_msg(text: str, images: list, priority: str | None = None) -> dict:
    """Mensagem de usuário stream-json. priority (medido 2026-12-16, CLI 2.1.348, mandada com o
    turno rodando): sem ela entra no turno atual no próximo fim de tool (steer); "now" fecha o
    turno nesse ponto e abre outro com ela; "later" espera o turno acabar."""
    content = [{"type": "image", "source": {"type": "base64", "media_type": im["media_type"], "data": im["data"]}}
               for im in images]
    if text.strip() or not content:
        content.append({"type": "text", "text": text})
    msg = {"type": "user", "message": {"role": "user", "content": content}, "parent_tool_use_id": None}
    if priority:
        msg["priority"] = priority
    return msg


async def _image_prompt(text: str, images: list):
    """Mensagem de usuário com blocos de imagem (stream-json), pro client.query."""
    content = [{"type": "image", "source": {"type": "base64", "media_type": im["media_type"], "data": im["data"]}}
               for im in images]
    if text.strip():
        content.append({"type": "text", "text": text})
    yield {"type": "user", "message": {"role": "user", "content": content}, "parent_tool_use_id": None}


_WARM = object()   # item da fila: conecta e não manda nada


def _line(item) -> str:
    """Um item da fila de saída: a linha JSON, ou a lista de pedaços de texto (_emit_delta)."""
    return item if isinstance(item, str) else json.dumps({"t": "delta", "text": "".join(item)}, ensure_ascii=False)


class SdkSession:
    mode = "sdk"
    FRAME_S = 0.08   # text comes in pieces of a word or two; the page draws it at the TUI's pace

    def __init__(self, session_id: str, group_name: str, path: str,
                 claude_session_id: str | None = None, session_key: str | None = None,
                 resume: bool = False, options: dict | None = None, mod_bridge=None):
        options = options or {}
        self.id = session_id
        self.group_name = group_name
        self.path = path
        self.terminal_type = "claude"
        self.claude_session_id = claude_session_id or str(uuid.uuid4())
        self.agent_session_id = self.claude_session_id
        self.session_key = session_key or str(uuid.uuid4())
        self.suspended = False
        self.mod = None
        self.usage = None
        # Aba restaurada que nunca recebeu prompt não tem transcript: resume falharia.
        self._transcript = find_transcript(self.claude_session_id, path) if resume else None
        self._resume = self._transcript is not None
        self.on_change = None        # uso/limites mudaram (PtyManager: push pra UI)
        # Nada aqui sobrescreve o settings.json por padrão: a aba SDK tem que ser o mesmo Claude
        # Code do TUI. None = o CLI decide (defaultMode, env do Code Mode); o init devolve o modo.
        self._permission_mode = options.get("permission_mode") if options.get("permission_mode") in PERMISSION_MODES else None
        self._code_mode = options.get("code_mode") if isinstance(options.get("code_mode"), bool) else None
        self._model = options.get("model") or None
        self._effort = options.get("effort") if options.get("effort") in EFFORTS else None
        self._reconnect = False
        self._ctx = None
        self._bang_cwd = path        # cwd do "!cmd" (cd persiste na aba, como no TUI)
        self._bang_ctx: list[str] = []   # saídas do "!" que entram no próximo prompt
        self._bang_lock = threading.Lock()
        # prompt do composer com o turno rodando: steer (entra no turno), now (corta no próximo
        # fim de tool), later (fila, como era). Prompt cru (Hermes) segue sempre na fila.
        self._steer = options.get("steer") if options.get("steer") in STEER_MODES else "steer"
        self._injected = 0           # mensagens injetadas que podem abrir um turno depois do result
        self._commands = []          # slash commands (autocomplete); vem do connect ou do cache em disco
        self._commands_fresh = False
        self._hidden_cmds = set(TUI_ONLY_COMMANDS)    # terminal_slash_commands do init: só existem no TUI
        # Task tools do launcher (terminal/task_tools.py) pelo listener do ModBridgeServer, com
        # token desta aba: o mesmo MCP que o mod declara no .mcp.json, sem carregar o mod.
        self._mcp = None
        if mod_bridge is not None and getattr(mod_bridge, "url", None):
            try:
                token = mod_bridge.tokens.issue(session_id)
                self._mcp = {"launcher": {"type": "http", "url": mod_bridge.url + "/mcp",
                                          "headers": {"X-CM-Tab-Token": token}}}
            except Exception:
                self._mcp = None
        self._out = collections.deque()
        self._listeners: list = []   # avisados quando _out deixa de estar vazio (ws_server)
        self._history: list[dict] = []
        self._lock = threading.Lock()
        self._client = None
        self._busy = False
        # Leitura contínua (medido 2026-12-16): com agent em background o ResultMessage do turno
        # chega logo depois do disparo, e quando o agent acaba o CLI abre um turno SOZINHO (init →
        # assistant → result) sem query nenhuma. Só ler dentro do prompt perdia esse turno e
        # desalinhava o próximo. _bg = agents vivos (background_tasks_changed, a lista do CLI).
        self._reader = None
        self._reader_client = None
        self._turn = None
        self._turn_failed = False
        self._bg: dict[str, str] = {}
        # visão dos agents (Task* do CLI), por task_id; a UI pinta o card a partir disto
        self._agents: dict[str, dict] = {}
        self._agent_types: dict[str, str] = {}   # tool_use_id do Agent -> subagent_type
        self._stop_owed = False
        self._pending: dict[str, tuple] = {}
        self._last_activity = time.monotonic()
        self._closed = False
        self._rate: dict[str, dict] = {}
        self._warming = False        # connect adiantado na fila ou em andamento (_warm)
        self._loop = asyncio.new_event_loop()
        self._queue = None
        self._thread = threading.Thread(target=self._run_loop, name=f"sdk-{session_id}", daemon=True)
        self._thread.start()
        if self._resume:
            _history_pool.submit(self._load_history)

    # ---------- interface do PtySession ----------
    @property
    def resume_id(self):
        return self.claude_session_id

    @property
    def resumable(self) -> bool:
        # A suspensao de aba nao se aplica: a sessao SDK libera o processo sozinha em ocioso.
        return False

    @property
    def is_alive(self) -> bool:
        return not self._closed

    @property
    def cli_pid(self) -> int | None:
        """Pid do processo claude desta aba, se houver um (terminal/priority.py)."""
        proc = getattr(getattr(self._client, "_transport", None), "_process", None)
        return getattr(proc, "pid", None)

    def read(self) -> str:
        with self._lock:
            return _line(self._out.popleft()) if self._out else ""

    def read_batch(self) -> str:
        """Tudo que está na fila numa mensagem só: um evento, ou uma lista JSON deles."""
        with self._lock:
            lines = [_line(item) for item in self._out]
            self._out.clear()
        return lines[0] if len(lines) == 1 else "[" + ",".join(lines) + "]" if lines else ""

    def add_output_listener(self, listener) -> None:
        with self._lock:
            self._listeners.append(listener)

    def remove_output_listener(self, listener) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def _signal(self) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener()
            except Exception:
                pass   # websocket que acabou de fechar

    def _put(self, make, keep: dict | None = None) -> None:
        """Põe na fila de saída `make` (a linha, ou uma função que a monta) e `keep` no histórico.
        Tudo sob o mesmo lock: um evento está no snapshot ou vem depois dele, nunca os dois."""
        with self._lock:
            if keep is not None:
                self._history.append(keep)
                if len(self._history) > HISTORY_MAX:
                    del self._history[: len(self._history) - HISTORY_MAX]
            line = make() if callable(make) else make
            first = not self._out
            self._out.append(line)
        if first:
            self._signal()

    def write(self, data: str):
        if self._closed or not isinstance(data, str) or not data:
            return False
        msg = None
        if data.startswith("{"):
            try:
                msg = json.loads(data)
            except ValueError:
                msg = None
        if not isinstance(msg, dict):
            text = _strip_terminal_input(data)
            if text.strip():
                self._submit(text)
            return True
        kind = msg.get("type")
        if kind == "sdk.hello":
            if not self._commands:
                self._commands = _load_cached_commands(self.path)
            self._put(lambda: json.dumps({
                "t": "snapshot", "events": self._history[-SNAPSHOT_MAX:], "busy": self._busy or bool(self._bg),
                "bg": len(self._bg), "agents": list(self._agents.values()),
                "commands": self._commands}, ensure_ascii=False, default=str))
            self._emit(dict(self._config(), t="config"), keep=False)
            if self._ctx:
                self._emit(dict(self._ctx, t="ctx"), keep=False)
            elif self._client is not None and not self._busy:
                asyncio.run_coroutine_threadsafe(self._context_usage(self._client), self._loop)
        elif kind == "sdk.warm":
            self._warm()
        elif kind == "sdk.config":
            asyncio.run_coroutine_threadsafe(self._configure(msg), self._loop)
        elif kind == "sdk.prompt":
            text = str(msg.get("text") or "")
            images = _clean_images(msg.get("images"))
            if text.lstrip().startswith("!") and not images:
                threading.Thread(target=self._bang, args=(text.lstrip()[1:].strip(),), daemon=True).start()
            elif text.strip() or images:
                if self._steer != "later" and self._busy and self._client is not None:
                    asyncio.run_coroutine_threadsafe(self._inject(text, images), self._loop)
                else:
                    self._submit(text, images)
        elif kind == "sdk.permission":
            self._loop.call_soon_threadsafe(self._decide, str(msg.get("rid") or ""), str(msg.get("decision") or "deny"))
        elif kind == "sdk.answer":
            self._loop.call_soon_threadsafe(self._answer, str(msg.get("rid") or ""), msg.get("answers"))
        elif kind == "sdk.interrupt":
            asyncio.run_coroutine_threadsafe(self._interrupt(), self._loop)
        return True

    def resize(self, cols: int, rows: int):
        return True

    def suspend(self) -> bool:
        return False

    def wake(self, cols=None, rows=None) -> bool:
        return True

    def cpu_snapshot(self):
        return None

    def track_tool(self, event, tool_use_id):
        return None

    def permission_dialog_shown(self, tool_use_id):
        return bool(self._pending)

    def kill(self):
        """Fechar a aba no meio de um turno ou de uma aprovação: nega o pendente, interrompe o
        turno e, se em 10 s o worker não sair, cancela ele (o finally solta o processo)."""
        if self._closed:
            return
        self._closed = True
        self._signal()   # o leitor do websocket acorda e vê a aba fechada
        try:
            self._loop.call_soon_threadsafe(self._abort_for_close)
            self._loop.call_soon_threadsafe(self._queue.put_nowait, None)
        except Exception:
            pass

    def _abort_for_close(self):
        for fut, _ in list(self._pending.values()):
            if not fut.done():
                fut.set_result("deny")
        if self._busy and self._client is not None:
            self._loop.create_task(self._interrupt_quiet())
        self._loop.call_later(10, self._force_stop)

    async def _interrupt_quiet(self):
        try:
            await self._client.interrupt()
        except Exception:
            pass

    def _force_stop(self):
        task = getattr(self, "_worker_task", None)
        if task is not None and not task.done():
            task.cancel()

    # ---------- eventos ----------
    def _emit_delta(self, text: str) -> None:
        """Um pedaço do texto que está chegando. Junta no que ainda não saiu: com a aba fora da
        tela são segundos de pedaços, e virar JSON um por um custava mais que recebê-los."""
        with self._lock:
            first = not self._out
            if not first and isinstance(self._out[-1], list):
                self._out[-1].append(text)
            else:
                self._out.append([text])
        if first:
            self._signal()

    def _emit(self, ev: dict, keep: bool = True) -> None:
        ev.setdefault("ts", time.time())
        line = json.dumps(ev, ensure_ascii=False, default=str)
        self._put(line, ev if keep else None)

    def _state(self, event: str, tool_name: str | None = None, error: bool = False) -> None:
        if self._closed:
            return  # close_session já apagou o state da aba; não recriar
        try:
            write_event(self.claude_session_id, event, tool_name=tool_name, tab_id=self.id,
                        session_key=self.session_key, flags={"aborted": False, "error": error})
        except Exception:
            pass

    # ---------- loop ----------
    def _run_loop(self):
        asyncio.set_event_loop(self._loop)
        self._queue = asyncio.Queue()
        self._worker_task = self._loop.create_task(self._worker())
        try:
            self._loop.run_forever()
        finally:
            try:
                self._loop.close()
            except Exception:
                pass

    def _bang(self, cmd: str) -> None:
        """`!cmd` do composer: roda no shell sem o modelo; a saída entra no contexto do próximo prompt."""
        if not cmd:
            return
        with self._bang_lock:   # em ordem: um `cd` vale pro comando seguinte
            rid = uuid.uuid4().hex[:8]
            self._emit({"t": "bang", "id": rid, "cmd": cmd[:TEXT_MAX], "cwd": self._bang_cwd})
            out, code, new_cwd = _run_bang(cmd, self._bang_cwd)
            moved = new_cwd != self._bang_cwd
            self._bang_cwd = new_cwd
            self._emit({"t": "bang_out", "id": rid, "text": out, "code": code, "cwd": new_cwd if moved else None})
            block = "<bash-input>" + cmd + "</bash-input>\n<bash-stdout>" + out + "</bash-stdout>"
            if code:
                block += "\n(exit " + str(code) + ")"
            if moved:
                block += "\n(cwd do shell do usuário agora: " + new_cwd + ")"
            self._bang_ctx.append(block)
            while sum(len(b) for b in self._bang_ctx) > BANG_CTX_MAX and len(self._bang_ctx) > 1:
                self._bang_ctx.pop(0)

    def _take_bang_ctx(self) -> str:
        with self._bang_lock:
            ctx, self._bang_ctx = self._bang_ctx, []
        if not ctx:
            return ""
        return ("Comandos que o usuário rodou no shell (modo !) desde a última mensagem:\n"
                + "\n\n".join(ctx) + "\n\n")

    def _submit(self, text: str, images: list | None = None) -> None:
        while self._queue is None:
            time.sleep(0.01)
        item = {"text": text, "images": images} if images else text
        self._loop.call_soon_threadsafe(self._queue.put_nowait, item)

    async def _worker(self):
        try:
            await self._work()
        finally:
            if self._client is not None:
                await self._release(None)
            # leitor e settle ainda pendurados: cancela e espera, senão o close do loop reclama
            others = [t for t in asyncio.all_tasks(self._loop) if t is not asyncio.current_task()]
            for t in others:
                t.cancel()
            if others:
                await asyncio.wait(others, timeout=2)
            self._loop.stop()

    async def _work(self):
        while True:
            try:
                # sem processo não há o que soltar: a aba parada não acorda ninguém
                item = await asyncio.wait_for(self._queue.get(), timeout=30 if self._client is not None else None)
            except asyncio.TimeoutError:
                if (self._client is not None and not self._busy and not self._pending and not self._bg
                        and time.monotonic() - self._last_activity > IDLE_RELEASE_S):
                    await self._release("processo liberado (ocioso); o proximo prompt retoma a sessao")
                continue
            if item is None:
                return
            if item is _WARM:
                await self._connect_ahead()
                continue
            await self._run_prompt(item)

    def _warm(self) -> None:
        """O usuário começou a escrever nesta aba: sobe o processo agora, enquanto ele digita, em
        vez de no Enter. Não gasta token (connect não manda mensagem) e o ocioso solta depois."""
        if self._client is None and not self._busy and not self._warming and not self._closed:
            self._warming = True
            self._submit(_WARM)

    async def _connect_ahead(self):
        t0 = time.monotonic()
        try:
            if self._client is None and self._queue.empty():   # prompt já na fila conecta sozinho
                await self._ensure_client()
                self._last_activity = time.monotonic()
                ui_log.log("sdk.warm", src="py", session=self.id, ms=int((time.monotonic() - t0) * 1000))
        except Exception as exc:
            # o prompt tenta de novo e mostra o erro
            ui_log.log("sdk.warm.failed", src="py", session=self.id, error=repr(exc)[:200])
        finally:
            self._warming = False

    async def _release(self, note: str | None):
        client, self._client = self._client, None
        reader, self._reader = self._reader, None
        if reader is not None and not reader.done() and reader is not asyncio.current_task():
            reader.cancel()
        if client is not None:
            # processo foi embora: agent em background morre junto
            if self._bg:
                self._bg = {}
                self._emit_busy()
            for ag in self._agents.values():
                if ag["status"] == "running":
                    ag["status"] = "stopped"
                    self._emit(dict(ag, t="agent"), keep=False)
            self._pay_stop()
            try:
                await client.disconnect()
            except Exception as exc:
                ui_log.log("sdk.disconnect.failed", src="py", session=self.id, error=repr(exc)[:200])
            if note:
                self._emit({"t": "status", "text": note})

    def _options(self):
        from claude_agent_sdk import ClaudeAgentOptions
        cli = shutil.which("claude")
        if not cli:
            # Sem isso o SDK cai no CLI embutido (2.1.191), que recusa o modelo atual.
            raise RuntimeError("claude não está no PATH desta instância (where claude)")
        kwargs = dict(
            cwd=self.path,
            cli_path=cli,
            # system_prompt None faz o SDK mandar --system-prompt "" (sessão sem o prompt do
            # Claude Code: sem output style, sem env). O preset não manda flag nenhuma = o do CLI.
            # setting_sources fica de fora pelo mesmo motivo: sem flag o CLI carrega o que carrega no TUI.
            system_prompt={"type": "preset", "preset": "claude_code"},
            can_use_tool=self._can_use,
            include_partial_messages=True,
            stderr=lambda line: ui_log.log("sdk.stderr", src="py", session=self.id, line=line[:300]),
            env={"CLAUDEMANAGER_TAB": self.id, "CLAUDEMANAGER_SESSION_KEY": self.session_key},
        )
        if self._permission_mode:
            kwargs["permission_mode"] = self._permission_mode
        code_mode = self._code_mode
        if code_mode is None:
            # Medido (2026-12-16): no modo SDK o Code Mode só liga pela flag --settings; o mesmo
            # valor no env do ~/.claude/settings.json ou no env do processo não liga (no TUI liga).
            # Então o valor do settings.json do usuário é repetido na flag: mesmo resultado do TUI.
            code_mode = _user_settings_env("CLAUDE_CODE_EXPERIMENTAL_CODE_MODE") == "1" or None
        if code_mode is not None:
            kwargs["settings"] = json.dumps({"env": {"CLAUDE_CODE_EXPERIMENTAL_CODE_MODE": "1" if code_mode else "0"}})
        if self._model:
            kwargs["model"] = self._model
        if self._effort:
            kwargs["effort"] = self._effort
        if self._mcp:
            kwargs["mcp_servers"] = self._mcp
        if self._resume:
            kwargs["resume"] = self.claude_session_id
        else:
            kwargs["session_id"] = self.claude_session_id
        return ClaudeAgentOptions(**kwargs)

    async def _ensure_client(self):
        if self._client is not None:
            return self._client
        from claude_agent_sdk import ClaudeSDKClient
        self._emit({"t": "status", "text": "retomando sessao..." if self._resume else "iniciando claude..."}, keep=False)
        client = ClaudeSDKClient(options=self._options())
        await client.connect()
        self._client = client
        self._loop.create_task(self._load_commands(client))
        return client

    async def _load_commands(self, client):
        getter = getattr(client, "get_server_info", None)
        if getter is None:
            return
        try:
            info = await asyncio.wait_for(getter(), timeout=COMMANDS_TIMEOUT_S)
            lst = _clean_commands(info, self._hidden_cmds)
        except BaseException as exc:
            ui_log.log("sdk.commands.failed", src="py", session=self.id, error=repr(exc)[:200])
            if isinstance(exc, asyncio.CancelledError):
                raise
            return
        if not lst:
            ui_log.log("sdk.commands.empty", src="py", session=self.id, got=repr(info)[:200])
            return
        self._set_commands(lst)
        try:
            _save_cached_commands(self.path, lst)
        except Exception as exc:
            ui_log.log("sdk.commands.cache_failed", src="py", session=self.id, error=repr(exc)[:200])

    def _set_commands(self, lst):
        self._commands = lst
        self._commands_fresh = True
        self._emit({"t": "commands", "list": lst}, keep=False)

    async def _run_prompt(self, item):
        text, images = (item.get("text") or "", item.get("images") or []) if isinstance(item, dict) else (item, [])
        # turno que o CLI abriu sozinho (agent acabou) ainda rodando: o prompt entra depois dele
        while self._busy and not self._closed:
            await asyncio.sleep(0.2)
        ev = {"t": "user", "text": text[:TEXT_MAX], "ts": time.time()}
        if images:
            ev["images"] = len(images)
        self._emit(ev)
        self._busy = True
        self._interrupted = False
        self._stop_owed = False
        self._last_activity = time.monotonic()
        self._state("UserPromptSubmit")
        failed = False
        try:
            client = await self._ensure_client()
            if self._reader is None or self._reader.done() or self._reader_client is not client:
                if self._reader is not None and not self._reader.done():
                    self._reader.cancel()
                self._reader_client = client
                self._reader = self._loop.create_task(self._read_loop(client))
            self._turn_failed = False
            self._turn = self._loop.create_future()
            sent = self._take_bang_ctx() + text   # saída dos "!" vai junto, a bolha mostra só o texto
            if images:
                await client.query(_image_prompt(sent, images))
            else:
                await client.query(sent)
            # Só agora existe conversa pra retomar: um processo que subiu adiantado (_warm) e foi
            # solto sem prompt não deixa transcript, e o --resume dele falharia pra sempre.
            self._resume = True
            failed = await self._turn
        except Exception as exc:
            failed = True
            self._busy = False
            self._emit({"t": "error", "text": repr(exc)[:800]})
            ui_log.log("sdk.turn.failed", src="py", session=self.id, error=repr(exc)[:300])
            await self._release(None)
        finally:
            self._turn = None
            await self._finish_turn(failed)

    async def _inject(self, text: str, images: list):
        """Prompt mandado com o turno rodando, sem esperar (steer/now). Se o turno acabou nesse
        meio tempo vira prompt normal."""
        client = self._client
        if not self._busy or client is None:
            self._submit(text, images or None)
            return
        mode = self._steer
        ev = {"t": "user", "text": text[:TEXT_MAX], "ts": time.time(), "steer": mode}
        if images:
            ev["images"] = len(images)
        self._emit(ev)
        self._last_activity = time.monotonic()
        self._injected += 1
        try:
            await client.query(_one(_user_msg(self._take_bang_ctx() + text, images,
                                              "now" if mode == "now" else None)))
        except Exception as exc:
            self._injected = max(0, self._injected - 1)
            self._emit({"t": "error", "text": "mensagem no meio do turno falhou: " + repr(exc)[:600]})
            ui_log.log("sdk.inject.failed", src="py", session=self.id, error=repr(exc)[:300])

    async def _read_loop(self, client):
        """Único consumidor das mensagens do processo, do connect ao release. Fecha o turno no
        ResultMessage (o do prompt resolve self._turn; o que o CLI abriu sozinho fecha aqui)."""
        try:
            async for m in client.receive_messages():
                self._last_activity = time.monotonic()
                if not self._busy and self._opens_turn(m):
                    self._busy = True
                    self._stop_owed = False
                    self._turn_failed = False
                    self._interrupted = False
                    self._state("UserPromptSubmit")
                    if self._injected:
                        # a mensagem mandada no meio do turno chegou depois do último fim de
                        # tool (ou era "now"): o CLI abre um turno pra ela
                        self._injected = 0
                    else:
                        self._emit({"t": "status", "text": "continuando sozinho (agent em background terminou)"})
                    self._emit_busy()
                self._turn_failed = self._handle(m) or self._turn_failed
                if type(m).__name__ == "ResultMessage":
                    self._end_turn(self._turn_failed)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            ui_log.log("sdk.reader.failed", src="py", session=self.id, error=repr(exc)[:300])
            self._emit({"t": "error", "text": repr(exc)[:800]})
            self._turn_failed = True
        # processo acabou (ou leitura quebrou) no meio de um turno: fecha como falha
        if self._busy:
            self._end_turn(True)
        if self._client is client:
            self._loop.create_task(self._release(None))

    @staticmethod
    def _opens_turn(m) -> bool:
        # só o init: a mensagem final do subagent chega antes dele e não é turno do loop principal
        return type(m).__name__ == "SystemMessage" and getattr(m, "subtype", "") == "init"

    def _end_turn(self, failed: bool) -> None:
        self._busy = False
        if self._turn is not None and not self._turn.done():
            self._turn.set_result(failed)
        elif self._turn is None:
            self._loop.create_task(self._finish_turn(failed))

    async def _finish_turn(self, failed: bool):
        self._last_activity = time.monotonic()
        if self._busy:
            # o CLI já abriu outro turno sozinho entre o result e aqui: o Stop é dele
            return
        failed = failed and not getattr(self, "_interrupted", False)
        if self._injected and not failed:
            # mensagem injetada pode virar um turno logo depois deste result: sem esperar, a aba
            # piscaria Stop (e o Hermes receberia) entre os dois turnos
            deadline = time.monotonic() + INJECT_SETTLE_S
            while time.monotonic() < deadline and not self._busy and not self._closed:
                await asyncio.sleep(0.1)
            self._injected = 0
            if self._busy:
                return
        if self._bg and not failed:
            # agent em background ainda rodando: a aba continua "trabalhando"; o CLI abre um
            # turno sozinho quando ele acaba, e o Stop sai no fim desse turno
            self._stop_owed = True
        else:
            self._stop_owed = False
            self._state("StopFailure" if failed else "Stop", error=failed)
        self._emit_busy()
        if self._client is not None:
            # depois do Stop: a cor muda na hora e um control request travado não segura a aba
            await self._context_usage(self._client)
        if self._reconnect and not self._bg and not self._busy:
            # effort só entra no connect: solta o processo, o próximo prompt retoma com o novo
            self._reconnect = False
            await self._release(None)

    def _pay_stop(self) -> None:
        """Stop que ficou devendo porque havia agent: sai quando não há mais nenhum e nenhum
        turno abriu (agent morto/parado nem sempre gera o turno automático)."""
        if self._stop_owed and not self._busy and not self._bg:
            self._stop_owed = False
            self._state("Stop")
            self._emit_busy()

    def _agent_update(self, m, name: str) -> None:
        """Started/Progress/Updated/Notification -> {"t":"agent"} (live-only; o snapshot leva self._agents)."""
        data = getattr(m, "data", None)
        data = data if isinstance(data, dict) else {}

        def g(k):
            v = getattr(m, k, None)
            return v if v is not None else data.get(k)

        tid = str(g("task_id") or "")
        if not tid:
            return
        a = self._agents.get(tid)
        if a is None:
            # Bash com run_in_background também manda Task*: só vira card o que nasceu de um Agent
            if name != "TaskStartedMessage" or not (
                    str(g("tool_use_id") or "") in self._agent_types or g("task_type") == "local_agent"):
                return
            a = {"task_id": tid, "tool_use_id": None, "name": "", "type": None, "step": "", "last_tool": None,
                 "tokens": None, "tool_uses": None, "ms": None, "status": "running", "summary": "",
                 "started_ts": time.time()}
            self._agents[tid] = a
        if g("tool_use_id"):
            a["tool_use_id"] = str(g("tool_use_id"))
            a["type"] = self._agent_types.get(a["tool_use_id"]) or a["type"]
        desc = str(g("description") or "")
        if name == "TaskStartedMessage":
            a["name"] = desc[:200] or a["name"]
            if g("task_type") and not a["type"]:
                a["type"] = str(g("task_type"))
        elif name == "TaskProgressMessage":
            a["step"] = desc[:200]
            if g("last_tool_name"):
                a["last_tool"] = str(g("last_tool_name"))
        usage = g("usage")
        if isinstance(usage, dict):
            a["tokens"] = usage.get("total_tokens", a["tokens"])
            a["tool_uses"] = usage.get("tool_uses", a["tool_uses"])
            a["ms"] = usage.get("duration_ms", a["ms"])
        status = g("status") or (data.get("patch") or {}).get("status")
        if name == "TaskNotificationMessage":
            if g("summary"):
                a["summary"] = str(g("summary"))[:500]
            a["status"] = str(status or "completed")
        elif name == "TaskUpdatedMessage":
            if status in TASK_DONE:
                a["status"] = str(status)
            else:
                return   # patch sem estado terminal: nada que a UI mostre
        # tira os mais antigos já terminados quando passa do teto
        if len(self._agents) > AGENTS_MAX:
            for k in [k for k, v in self._agents.items() if v["status"] != "running"]:
                if len(self._agents) <= AGENTS_MAX:
                    break
                del self._agents[k]
        self._emit(dict(a, t="agent"), keep=False)

    def _set_bg(self, tasks: dict) -> None:
        if tasks == self._bg:
            return
        self._bg = tasks
        self._emit_busy()
        if not tasks and self._stop_owed:
            self._loop.create_task(self._settle_bg())

    async def _settle_bg(self):
        await asyncio.sleep(BG_SETTLE_S)
        self._pay_stop()

    def _emit_busy(self) -> None:
        self._emit({"t": "busy", "busy": self._busy, "bg": len(self._bg),
                    "tasks": list(self._bg.values())[:5]}, keep=False)

    # ---------- config ao vivo (barra da aba) ----------
    def _config(self) -> dict:
        return {"model": self._model, "mode": self._permission_mode, "effort": self._effort, "steer": self._steer}

    async def _configure(self, msg: dict):
        notes = []
        client = self._client
        if "model" in msg:
            model = str(msg.get("model") or "").strip() or None
            if model != self._model:
                self._model = model
                notes.append("modelo " + (model or "padrão"))
                if client is not None:
                    try:
                        await client.set_model(model)
                    except Exception as exc:
                        ui_log.log("sdk.set_model.failed", src="py", session=self.id, error=repr(exc)[:200])
                        self._reconnect = True
        if "permission_mode" in msg:
            mode = str(msg.get("permission_mode") or "")
            if mode in PERMISSION_MODES and mode != self._permission_mode:
                self._permission_mode = mode
                notes.append("permissão " + mode)
                if client is not None:
                    try:
                        await client.set_permission_mode(mode)
                    except Exception as exc:
                        ui_log.log("sdk.set_mode.failed", src="py", session=self.id, error=repr(exc)[:200])
                        self._reconnect = True
        if "effort" in msg:
            effort = msg.get("effort") or None
            if (effort is None or effort in EFFORTS) and effort != self._effort:
                self._effort = effort
                notes.append("effort " + (effort or "padrão"))
                if client is not None:
                    self._reconnect = True
        if msg.get("steer") in STEER_MODES and msg.get("steer") != self._steer:
            # não mexe no processo: só decide o caminho do próximo prompt com o turno rodando
            self._steer = msg["steer"]
            self._emit({"t": "status", "text": "agora: mensagem durante o turno = " + STEER_MODES[self._steer]})
        if notes and client is None and self._busy:
            # processo subindo agora com os valores velhos: reconecta no fim do turno
            self._reconnect = True
        if self._reconnect and not self._busy and self._client is not None:
            self._reconnect = False
            await self._release(None)
        self._emit(dict(self._config(), t="config"), keep=False)
        if notes:
            self._emit({"t": "status", "text": "agora: " + ", ".join(notes)})

    async def _context_usage(self, client):
        getter = getattr(client, "get_context_usage", None)
        if getter is None:
            return
        try:
            # 15 s: com opus e ~20 MCPs o /context passa dos 5 s de antes (o ctx sumia da barra)
            u = await asyncio.wait_for(getter(), timeout=15)
        except BaseException as exc:  # inclui cancelamento: o ctx sumido tem que deixar rastro
            ui_log.log("sdk.context.failed", src="py", session=self.id, error=repr(exc)[:200])
            if isinstance(exc, asyncio.CancelledError):
                raise
            return
        if isinstance(u, dict) and isinstance(u.get("percentage"), (int, float)):
            self._ctx = {"pct": u["percentage"], "total": u.get("totalTokens"), "max": u.get("maxTokens")}
            self._emit(dict(self._ctx, t="ctx"), keep=False)
        else:
            ui_log.log("sdk.context.empty", src="py", session=self.id, got=repr(u)[:200])

    def _handle(self, m) -> bool:
        """Traduz uma mensagem do SDK. Devolve True se o turno terminou com erro."""
        name = type(m).__name__
        if name == "StreamEvent":
            # include_partial_messages: o texto chega aos pedaços; a mensagem final substitui
            ev = getattr(m, "event", None) or {}
            delta = ev.get("delta") or {} if isinstance(ev, dict) else {}
            if (ev.get("type") == "content_block_delta" and delta.get("type") == "text_delta"
                    and not getattr(m, "parent_tool_use_id", None) and delta.get("text")):
                self._emit_delta(delta["text"])
            return False
        if name == "SystemMessage":
            data = getattr(m, "data", {}) or {}
            if getattr(m, "subtype", "") == "init":
                sid = data.get("session_id")
                if sid and sid != self.claude_session_id:
                    self.claude_session_id = self.agent_session_id = sid
                # o CLI muda o modo sozinho (sair do plan); sem isso o reconnect volta o modo velho
                if data.get("permissionMode") in PERMISSION_MODES and not self._reconnect:
                    self._permission_mode = data["permissionMode"]
                hidden = {str(n).lstrip("/") for n in data.get("terminal_slash_commands") or []}
                if hidden and hidden != self._hidden_cmds:
                    self._hidden_cmds = hidden
                    if self._commands:
                        self._set_commands([c for c in self._commands if c.get("name") not in hidden])
                self._emit({"t": "init", "model": data.get("model"), "tools": len(data.get("tools") or []),
                            "mode": data.get("permissionMode"), "version": data.get("claude_code_version"),
                            "ultrathink": data.get("ultrathink_available")}, keep=False)
            elif getattr(m, "subtype", "") == "thinking_tokens":
                # o texto do thinking vem vazio; só a contagem estimada serve de sinal de vida
                self._emit({"t": "think", "tokens": data.get("estimated_tokens")}, keep=False)
            elif getattr(m, "subtype", "") == "background_tasks_changed" and isinstance(data.get("tasks"), list):
                # a lista inteira de agents vivos do loop principal (a Bash de dentro do subagent não entra)
                self._set_bg({str(t.get("task_id")): str(t.get("description") or t.get("subagent_type") or "agent")
                              for t in data["tasks"] if isinstance(t, dict) and t.get("task_id")})
            return False
        if name in ("TaskNotificationMessage", "TaskUpdatedMessage"):
            # terminal pode vir só no task_updated (TaskStop → killed); a lista acima é a fonte, isto é cinto
            data = getattr(m, "data", {}) or {}
            status = getattr(m, "status", None) or data.get("status") or (data.get("patch") or {}).get("status")
            tid = str(getattr(m, "task_id", None) or data.get("task_id") or "")
            if status in TASK_DONE and tid in self._bg:
                self._set_bg({k: v for k, v in self._bg.items() if k != tid})
        if name in AGENT_MSGS:
            self._agent_update(m, name)
        parent = getattr(m, "parent_tool_use_id", None)
        if name == "AssistantMessage":
            for block in getattr(m, "content", []) or []:
                bname = type(block).__name__
                if bname == "TextBlock" and block.text.strip():
                    self._emit({"t": "text", "text": block.text[:TEXT_MAX], "parent": parent})
                elif bname == "ToolUseBlock":
                    ev = {"t": "tool", "id": block.id, "name": block.name, "input": _short(block.input), "parent": parent}
                    if block.name == "Agent" and isinstance(block.input, dict) and block.input.get("subagent_type"):
                        self._agent_types[block.id] = str(block.input["subagent_type"])[:80]
                    diff = _diff_of(block.name, block.input)
                    if diff:
                        ev["diff"] = diff
                    self._emit(ev)
            if getattr(m, "error", None):
                self._emit({"t": "error", "text": str(m.error)})
            return False
        if name == "UserMessage":
            content = getattr(m, "content", None)
            if isinstance(content, list):
                for block in content:
                    if type(block).__name__ == "ToolResultBlock":
                        self._emit({"t": "tool_result", "id": block.tool_use_id,
                                    "text": _short(_result_text(block.content), 4000),
                                    "is_error": bool(block.is_error), "parent": parent})
            return False
        if name == "ResultMessage":
            usage = getattr(m, "usage", None) or {}
            self._emit({"t": "result", "ts": time.time(), "is_error": bool(m.is_error), "cost": getattr(m, "total_cost_usd", None),
                        "ms": getattr(m, "duration_ms", None), "turns": getattr(m, "num_turns", None),
                        "cache_read": usage.get("cache_read_input_tokens"),
                        "cache_write": usage.get("cache_creation_input_tokens")})
            if getattr(m, "session_id", None):
                self.claude_session_id = self.agent_session_id = m.session_id
            return bool(m.is_error)
        if name == "RateLimitEvent":
            info = getattr(m, "rate_limit_info", None)
            if info is not None:
                kind = str(getattr(info, "rate_limit_type", "") or "")
                util = getattr(info, "utilization", None)
                # Medido (CLI 2026-12-16): o "utilization" de cima vem vazio com status allowed; os
                # números moram em raw.unifiedWindows, com as duas janelas (5h e semana) de uma vez.
                windows = (getattr(info, "raw", None) or {}).get("unifiedWindows") or {}
                if not windows and kind:
                    windows = {kind: {"utilization": util, "resetsAt": getattr(info, "resets_at", None)}}
                for wkind, w in windows.items():
                    if not isinstance(w, dict) or not isinstance(w.get("utilization"), (int, float)):
                        continue
                    resets = w.get("resetsAt")
                    if isinstance(resets, (int, float)):
                        # usage-limits.js faz Date.parse: ISO, como o mod manda
                        resets = datetime.fromtimestamp(resets, timezone.utc).isoformat().replace("+00:00", "Z")
                    self._rate[wkind] = {"kind": wkind, "percentUsed": round(w["utilization"] * 100, 1), "resetsAt": resets}
                if self._rate:
                    self.usage = {"context": {}, "rate_limits": list(self._rate.values())[:4], "cost_usd": None, "ts": time.time()}
                    if self.on_change is not None:
                        self.on_change()
                self._emit({"t": "rate", "kind": kind, "status": str(getattr(info, "status", "")),
                            "util": util, "resets_at": getattr(info, "resets_at", None)}, keep=False)
            return False
        if name in ("TaskStartedMessage", "TaskNotificationMessage", "TaskProgressMessage"):
            data = getattr(m, "data", {}) or {}
            self._emit({"t": "task", "kind": name.replace("Message", ""), "task_id": data.get("task_id"),
                        "description": data.get("description") or data.get("summary"),
                        "status": data.get("status"), "task_type": data.get("task_type")})
            return False
        return False

    # ---------- permissao ----------
    async def _can_use(self, tool_name, input_data, ctx):
        from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny
        rid = uuid.uuid4().hex[:10]
        fut = asyncio.get_running_loop().create_future()
        suggestions = list(getattr(ctx, "suggestions", None) or [])
        self._pending[rid] = (fut, suggestions)
        if tool_name == "AskUserQuestion" and isinstance(input_data, dict):
            return await self._ask_user(rid, fut, input_data)
        self._state("PermissionAsk", tool_name=tool_name)
        self._emit({"t": "perm", "rid": rid, "tool": tool_name, "input": _short(input_data, 4000),
                    "can_always": bool(suggestions)})
        try:
            decision = await fut
        finally:
            self._pending.pop(rid, None)
        self._emit({"t": "perm_done", "rid": rid, "decision": decision})
        self._state("PostToolUse", tool_name=tool_name)
        if decision == "deny":
            return PermissionResultDeny(message="Negado pelo usuario no ClaudeManager.")
        if decision == "always" and suggestions:
            return PermissionResultAllow(updated_permissions=suggestions)
        return PermissionResultAllow()

    async def _ask_user(self, rid, fut, input_data):
        """AskUserQuestion: o Claude pergunta, a UI mostra as opções (roxo = esperando você).
        A resposta volta como updated_input.answers, o formato que a tool espera."""
        from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny
        self._state("Notification", tool_name="AskUserQuestion")
        self._emit({"t": "ask", "rid": rid, "questions": input_data.get("questions") or []})
        try:
            answer = await fut
        finally:
            self._pending.pop(rid, None)
        self._emit({"t": "perm_done", "rid": rid, "decision": "answered" if isinstance(answer, dict) else "deny"})
        self._state("PostToolUse", tool_name="AskUserQuestion")
        if not isinstance(answer, dict):
            return PermissionResultDeny(message="O usuario dispensou a pergunta.")
        return PermissionResultAllow(updated_input={**input_data, "answers": answer})

    def _answer(self, rid: str, answers):
        entry = self._pending.get(rid)
        if entry and not entry[0].done():
            ok = isinstance(answers, dict) and answers
            entry[0].set_result({str(k)[:500]: str(v)[:2000] for k, v in answers.items()} if ok else "deny")

    def _decide(self, rid: str, decision: str):
        entry = self._pending.get(rid)
        if entry and not entry[0].done():
            entry[0].set_result(decision if decision in ("allow", "always", "deny") else "deny")

    async def _interrupt(self):
        client = self._client
        for fut, _ in list(self._pending.values()):
            if not fut.done():
                fut.set_result("deny")
        if client is not None and self._busy:
            try:
                self._interrupted = True   # parar não é erro: fica verde, não vermelho
                await client.interrupt()
                self._emit({"t": "status", "text": "interrompido"})
            except Exception as exc:
                self._emit({"t": "error", "text": "interrupt: " + repr(exc)[:300]}, keep=False)

    # ---------- historico ----------
    def _load_history(self):
        """Aba restaurada: repinta a conversa a partir do transcript (o mesmo que o TUI grava)."""
        if self._closed:
            return
        try:
            msgs = tail_messages(self._transcript, HISTORY_MSGS)
        except Exception as exc:
            ui_log.log("sdk.history.failed", src="py", session=self.id, error=repr(exc)[:200])
            return
        events = []
        for entry in msgs:
            message = entry.get("message") or {}
            content = message.get("content") if isinstance(message, dict) else None
            role = "user" if entry.get("type") == "user" else "assistant"
            if isinstance(content, str):
                if role == "user" and content.strip():
                    events.append({"t": "user", "text": content[:TEXT_MAX]})
                elif content.strip():
                    events.append({"t": "text", "text": content[:TEXT_MAX]})
                continue
            for block in content or []:
                if not isinstance(block, dict):
                    continue
                bt = block.get("type")
                if bt == "text" and (block.get("text") or "").strip():
                    events.append({"t": "user" if role == "user" else "text", "text": block["text"][:TEXT_MAX]})
                elif bt == "image" and role == "user":
                    events.append({"t": "user", "text": "[imagem]"})
                elif bt == "tool_use":
                    tev = {"t": "tool", "id": block.get("id"), "name": block.get("name"),
                           "input": _short(block.get("input"))}
                    diff = _diff_of(block.get("name"), block.get("input"))
                    if diff:
                        tev["diff"] = diff
                    events.append(tev)
                elif bt == "tool_result":
                    events.append({"t": "tool_result", "id": block.get("tool_use_id"),
                                   "text": _short(_result_text(block.get("content")), 4000),
                                   "is_error": bool(block.get("is_error"))})
        if not events:
            return

        def snapshot():
            self._history[:0] = events
            return json.dumps({"t": "snapshot", "events": self._history[-SNAPSHOT_MAX:],
                               "busy": self._busy}, ensure_ascii=False, default=str)

        self._put(snapshot)
