"""
Work Item tools for the Claude Code session running inside a managed tab: list the
launcher's tasks with their state and short number, create one, edit its title and
description, complete or reopen one.

Served as an MCP server on the mod bridge's loopback listener (POST /mcp in
terminal/mod_bridge.py), behind the same per-tab token. The mod wires it with a
static mods/claudemanager-bridge/.mcp.json that reads the tab's
CLAUDEMANAGER_BRIDGE_URL / CLAUDEMANAGER_BRIDGE_TOKEN from its env, so the tab a
call comes from is always the token's, never something the session says.

Why MCP and not `$.tool.register` in the mod: a registered tool is answered by a
`tool.run` hook on its own name, and `claude plugin validate` (2.1.331) lists that
hook as a gating hook. The mod's rule is to carry none, because the engine refuses
Code Mode while a plugin has a hook that may check a tool call (CLAUDE.md, "Claude
Code mod"). Whether the engine would also refuse for this particular hook was not
tried. An MCP server needs no hook at all.

Transport: MCP Streamable HTTP cut down to what a tools-only server needs. Every
request is one POST answered by one JSON body. No SSE stream (GET is 405) and no
session id: a call depends on nothing but its token.

Not on terminal/agent_gateway.py on purpose (plan D1): that boundary and its
credential belong to Hermes.
"""

import json

from terminal import work_items
from terminal.hook_state import read_state

SERVER_NAME = "claudemanager"
SERVER_VERSION = "1.0.0"
# Newest first. The client's own version is echoed when it is one of these.
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
TITLE_MAX = 200
DONE_LIMIT = 20

INSTRUCTIONS = (
    "These tools read and write the task list (Work Items) of the Claude Code Launcher, "
    "the desktop app this session's tab runs in. The user sees that list in the "
    "launcher's sidebar and calls its entries tarefas, tasks or work items. They are "
    "not this session's own todo list. Use create_task when the user asks to create, "
    "register or note a task there, or to leave a follow-up for later; call list_tasks "
    "first when a similar task may already exist. Write each description to be read "
    "later without this conversation: what has to be done, why, where (repo, file, "
    "issue) and the next step. Every task has a short number the user says out loud: "
    "\"CM-4\" or \"tarefa 4\". Tools that take an `id` accept the wi_ id or that number."
)

NUMBERING = (
    "Numbers are the user's short names, shown in the sidebar. A task gets its number when it is "
    "created and keeps it for good (reordered, parked, completed or reopened), and numbers are "
    "never reused, so CM-12 written in a plan or a doc still names the same task later. The number "
    "says nothing about priority: that is `position`. A task from before numbering that was "
    "already done gets one when reopened."
)

ID_SCHEMA = {"type": ["string", "integer"], "description": "wi_ id, or the short number: \"CM-4\" or 4"}

TOOLS = [
    {
        "name": "list_tasks",
        "description": (
            "List the tasks (Work Items) of the Claude Code Launcher with their state: "
            "`active` (on the user's plate, in priority order by `position`), `waiting` "
            "(parked until someone answers) or `done`. Each task has its id, title, "
            "description, source (`manual` TODO, `jira` issue, `teams` message) and the "
            "launcher tabs linked to it with each tab's live status (`running`, `ready`, "
            "`tooluse`, `waiting`, `exited`). `this_tab_task_id` is the task this "
            "session's own tab is linked to. Done tasks are left out unless "
            "`include_done` is true (the 20 closed last). Tasks carry `number` and `ref` "
            "(\"CM-4\"): the short name the user says out loud; see `numbering` in the answer. "
            "`key` is the Jira issue of the task (its own for a Jira task, `jira` for a manual one). "
            "`project` is the project it belongs to: a name, \"-\" when decided outside any project, null when not linked yet."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"include_done": {"type": "boolean"}},
            "additionalProperties": False,
        },
    },
    {
        "name": "create_task",
        "description": (
            "Create a task (a manual TODO) in the Claude Code Launcher. It shows up in "
            "the sidebar within a few seconds. `title` is one short line. `description` "
            "is free text shown under the title: write it to be read later without this "
            "conversation. An open task with the same title is returned instead of a "
            "duplicate (`created: false`). `link_this_tab: true` also moves this "
            "session's tab under the new task; leave it out for a follow-up to pick up "
            "later. `jira`, `project`: see their schemas."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "minLength": 1, "maxLength": TITLE_MAX},
                "description": {"type": "string", "maxLength": work_items.DESCRIPTION_MAX},
                "link_this_tab": {"type": "boolean"},
                "jira": {"type": "string", "maxLength": 32, "description": "The Jira issue this task is the work, or a step, of (\"DS-491\"); the plan of the day joins the task to that issue and its dev-workflow feature by it. Not for an issue the task only mentions."},
                "project": {"type": "string", "maxLength": work_items.PROJECT_MAX, "description": "The project this task belongs to: a name from Docs/Projetos (\"Onboarding\"). \"-\" = decided, outside any project (not the same as unset). Empty string clears it (not linked yet)."},
            },
            "required": ["title"],
            "additionalProperties": False,
        },
    },
    {
        "name": "update_task",
        "description": (
            "Change a task's title and/or description by id or number (`id` is the wi_ id, "
            "\"CM-4\" or 4; both come from list_tasks and create_task). `description` replaces the whole text; an empty string "
            "clears it. The title of a Jira task comes from Jira and cannot be changed "
            "here. `jira` sets the issue of a manual task (an empty string clears it). `project` sets the project "
            "(\"-\" = outside any project, an empty string clears it)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": ID_SCHEMA,
                "title": {"type": "string", "minLength": 1, "maxLength": TITLE_MAX},
                "description": {"type": "string", "maxLength": work_items.DESCRIPTION_MAX},
                "jira": {"type": "string", "maxLength": 32, "description": "The Jira issue this task is the work, or a step, of (\"DS-491\"); the plan of the day joins the task to that issue and its dev-workflow feature by it. Not for an issue the task only mentions."},
                "project": {"type": "string", "maxLength": work_items.PROJECT_MAX, "description": "The project this task belongs to: a name from Docs/Projetos (\"Onboarding\"). \"-\" = decided, outside any project (not the same as unset). Empty string clears it (not linked yet)."},
            },
            "required": ["id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "complete_task",
        "description": (
            "Mark a task done (concluir), exactly like the check button in the launcher's "
            "sidebar: the task leaves the open list and the launcher closes every tab linked "
            "to it within a few seconds, THIS session's tab included when it is one of them. "
            "Use it when the work of the task is finished or the user asks. `id` is the wi_ id, "
            "\"CM-4\" or 4. Completing a task that is already done changes nothing."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"id": ID_SCHEMA},
            "required": ["id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "reopen_task",
        "description": (
            "Bring a done task back to the active list (at the end of the priority order). "
            "`id` is the wi_ id or the number (\"CM-4\"; a done task keeps its number). "
            "Tabs closed when it was completed are not reopened."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"id": ID_SCHEMA},
            "required": ["id"],
            "additionalProperties": False,
        },
    },
]


class ToolError(Exception):
    """A refusal the calling model should read: its text is the tool's error result."""


def _state_of(item: dict) -> str:
    if item.get("done"):
        return "done"
    return "waiting" if item.get("workflow_state") == "waiting" else "active"



def _jira(args: dict) -> str | None:
    """The `jira` argument as a clean Jira key; blank or absent is None."""
    value = args.get("jira")
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 32:
        raise ToolError("jira must be a Jira key like \"DS-491\"")
    try:
        return work_items.clean_jira_key(value)
    except ValueError:
        raise ToolError(f"jira is not a Jira key: {value!r} (expected like \"DS-491\")")


def _project(args: dict) -> str | None:
    """The `project` argument as a clean project name ("-" kept); blank or absent is None."""
    value = args.get("project")
    if value is None:
        return None
    try:
        return work_items.clean_project(value)
    except ValueError as exc:
        raise ToolError(str(exc))


def _text(args: dict, key: str, limit: int, required: bool = False) -> str | None:
    """A string argument, trimmed. None when absent; ToolError when it is not usable."""
    if key not in args:
        if required:
            raise ToolError(f"{key} is required")
        return None
    value = args[key]
    if not isinstance(value, str):
        raise ToolError(f"{key} must be a string")
    value = value.strip()
    if required and not value:
        raise ToolError(f"{key} must not be empty")
    if len(value) > limit:
        raise ToolError(f"{key} is longer than {limit} characters")
    return value


def _flag(args: dict, key: str) -> bool:
    value = args.get(key, False)
    if not isinstance(value, bool):
        raise ToolError(f"{key} must be true or false")
    return value


def _only(args: dict, allowed: tuple[str, ...]) -> None:
    extra = sorted(set(args) - set(allowed))
    if extra:
        raise ToolError(f"unknown argument: {', '.join(extra)}")


class TaskTools:
    """The MCP endpoint's handler: handle(tab_id, message) -> JSON-RPC answer or None."""

    def __init__(self, pty_manager=None):
        self.pty_manager = pty_manager

    # ---------- JSON-RPC ----------
    def handle(self, tab_id: str, message):
        if isinstance(message, list):
            answers = [a for a in (self._handle_one(tab_id, m) for m in message) if a is not None]
            return answers or None
        return self._handle_one(tab_id, message)

    def _handle_one(self, tab_id: str, message):
        if not isinstance(message, dict):
            return self._error(None, -32600, "invalid request")
        method = message.get("method")
        if not isinstance(method, str):
            # A response to a request of ours: this server sends none.
            return None
        if "id" not in message:
            return None  # a notification (notifications/initialized, .../cancelled)
        msg_id = message["id"]
        params = message.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return self._error(msg_id, -32602, "params must be an object")
        if method == "initialize":
            asked = params.get("protocolVersion")
            return self._result(msg_id, {
                "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                "instructions": INSTRUCTIONS,
            })
        if method == "ping":
            return self._result(msg_id, {})
        if method == "tools/list":
            return self._result(msg_id, {"tools": TOOLS})
        if method == "tools/call":
            return self._call(tab_id, msg_id, params)
        return self._error(msg_id, -32601, f"method not found: {method[:80]}")

    def _call(self, tab_id: str, msg_id, params: dict):
        name = params.get("name")
        run = {
            "list_tasks": self.list_tasks,
            "create_task": self.create_task,
            "update_task": self.update_task,
            "complete_task": self.complete_task,
            "reopen_task": self.reopen_task,
        }.get(name) if isinstance(name, str) else None
        if run is None:
            return self._error(msg_id, -32602, "unknown tool")
        args = params.get("arguments")
        if args is None:
            args = {}
        try:
            if not isinstance(args, dict):
                raise ToolError("arguments must be an object")
            payload, is_error = run(tab_id, args), False
        except ToolError as exc:
            payload, is_error = {"error": str(exc)}, True
        except Exception as exc:
            # The store could not be read or written. Name the failure, echo nothing.
            payload, is_error = {"error": f"the launcher could not do this ({type(exc).__name__})"}, True
        return self._result(msg_id, {
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=1)}],
            "isError": is_error,
        })

    @staticmethod
    def _result(msg_id, result: dict) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    @staticmethod
    def _error(msg_id, code: int, text: str) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": text}}

    # ---------- tabs ----------
    def _sessions(self) -> list:
        sessions = getattr(self.pty_manager, "sessions", None)
        return list(sessions.values()) if isinstance(sessions, dict) else []

    @staticmethod
    def _link_keys(session) -> list[str]:
        """The keys a tab's link may be stored under, in the order app.js looks
        (sessionLinkKeyOf, then linkOf's fallbacks)."""
        kind = getattr(session, "terminal_type", None)
        if kind == "powershell":
            return []
        claude_id = getattr(session, "claude_session_id", None)
        key = getattr(session, "session_key", None)
        agent_id = getattr(session, "agent_session_id", None)
        order = (claude_id, key) if kind == "claude" else (key, agent_id, claude_id)
        return [k for k in order if isinstance(k, str) and k]

    def _link_of(self, links: dict, session) -> dict | None:
        for key in self._link_keys(session):
            entry = links.get(key)
            if isinstance(entry, dict) and entry.get("wi_id"):
                return entry
        return None

    def _tabs_by_task(self, links: dict, tab_id: str) -> tuple[dict[str, list[dict]], str | None]:
        """Live tabs grouped by the task they are linked to, and this tab's own task."""
        by_task: dict[str, list[dict]] = {}
        own = None
        for session in self._sessions():
            entry = self._link_of(links, session)
            if entry is None:
                continue
            sid = getattr(session, "id", None)
            state = read_state(sid) or {}
            alive = bool(getattr(session, "is_alive", True))
            tab = {
                "group": getattr(session, "group_name", None),
                "name": entry.get("name"),
                "status": (state.get("status") or "unknown") if alive else "exited",
            }
            if sid == tab_id:
                tab["this_tab"] = True
                own = entry["wi_id"]
            by_task.setdefault(entry["wi_id"], []).append({k: v for k, v in tab.items() if v is not None})
        return by_task, own

    # ---------- tools ----------
    @staticmethod
    def _view(item: dict, numbers: dict[str, int] | None = None) -> dict:
        number = (numbers or {}).get(item.get("id"))
        view = {
            "id": item.get("id"),
            "number": number,
            "ref": work_items.ref_label(number) if number is not None else None,
            "title": item.get("title"),
            "description": item.get("description"),
            "state": _state_of(item),
            "source": item.get("source"),
            "key": item.get("external_key") if item.get("source") == "jira" else item.get("jira_key"),
            "url": item.get("external_url"),
            "jira_status": item.get("status") if item.get("source") == "jira" else None,
            "due": item.get("duedate"),
            "person": item.get("person"),
            "woke_by": item.get("woke_by") if item.get("woke_at") else None,
        }
        view = {k: v for k, v in view.items() if v is not None}
        view["project"] = item.get("project")  # null is information here: not linked yet
        return view

    def list_tasks(self, tab_id: str, args: dict) -> dict:
        _only(args, ("include_done",))
        include_done = _flag(args, "include_done")
        store = work_items.load_store()
        if store.get("_load_failed"):
            raise ToolError("the task list could not be read right now; try again")
        items = [it for it in store["items"] if isinstance(it, dict) and not it.get("merged_into")]
        tabs, own = self._tabs_by_task(store["session_links"], tab_id)
        # Same order as the sidebar: the user's priority (sort_order) among the open ones.
        opened = sorted((it for it in items if not it.get("done")),
                        key=lambda it: it.get("sort_order", 0))
        numbers = work_items.task_numbers(items)
        tasks, position = [], 0
        for it in opened:
            view = self._view(it, numbers)
            if view["state"] == "active":
                position += 1
                view["position"] = position
            if tabs.get(it.get("id")):
                view["tabs"] = tabs[it["id"]]
            tasks.append(view)
        if include_done:
            closed = sorted((it for it in items if it.get("done")),
                            key=lambda it: it.get("closed_at") or 0, reverse=True)
            tasks.extend(self._view(it, numbers) for it in closed[:DONE_LIMIT])
        return {"tasks": tasks, "this_tab_task_id": own, "numbering": NUMBERING}

    def create_task(self, tab_id: str, args: dict) -> dict:
        _only(args, ("title", "description", "link_this_tab", "jira", "project"))
        title = _text(args, "title", TITLE_MAX, required=True)
        description = _text(args, "description", work_items.DESCRIPTION_MAX)
        jira_key = _jira(args)
        project = _project(args)
        link_tab = _flag(args, "link_this_tab")
        session = getattr(self.pty_manager, "sessions", {}).get(tab_id) if self.pty_manager else None
        created_by = {"kind": "claude_tab", "group": getattr(session, "group_name", None),
                      "session_key": getattr(session, "session_key", None)}
        item, created = work_items.new_item_once(
            "manual", " ".join(title.split()), description=description, created_by=created_by,
            jira_key=jira_key, project=project)
        out = {"task": self._view(item, work_items.task_numbers(work_items.list_items())), "created": created}
        if link_tab:
            keys = self._link_keys(session) if session is not None else []
            if not keys:
                out["linked"] = False
                out["note"] = "this tab has no session to link; the task was created without it"
            else:
                work_items.link(keys[0], item["id"], group_name=getattr(session, "group_name", None),
                                path=getattr(session, "path", None))
                out["linked"] = True
        return out

    def update_task(self, tab_id: str, args: dict) -> dict:
        _only(args, ("id", "title", "description", "jira", "project"))
        wi_id = self._ref(args)
        title = _text(args, "title", TITLE_MAX)
        description = _text(args, "description", work_items.DESCRIPTION_MAX)
        jira_given = "jira" in args
        jira_key = _jira(args)
        project_given = "project" in args
        project = _project(args)
        if title is None and description is None and not jira_given and not project_given:
            raise ToolError("give a title, a description, a jira key or a project")
        if title is not None and not title:
            raise ToolError("title must not be empty")
        item = work_items.resolve_ref(work_items.list_items(), wi_id)
        if item is None:
            raise ToolError(f"no task {wi_id}; call list_tasks for the ids and numbers")
        wi_id = item["id"]
        if title is not None and item.get("source") == "jira":
            raise ToolError("the title of a Jira task comes from Jira; only its description can change here")
        if title is not None:
            item = work_items.rename_item(wi_id, " ".join(title.split())) or item
        if description is not None:
            item = work_items.set_description(wi_id, description) or item
        if jira_given:
            if item.get("source") == "jira":
                raise ToolError("a Jira task is that issue already; jira is for manual tasks")
            item = work_items.set_jira_key(wi_id, jira_key) or item
        if project_given:
            item = work_items.set_project(wi_id, project) or item
        return {"task": self._view(item, work_items.task_numbers(work_items.list_items()))}

    def complete_task(self, tab_id: str, args: dict) -> dict:
        _only(args, ("id",))
        ref = self._ref(args)
        item = work_items.resolve_ref(work_items.list_items(), ref)
        if item is None:
            raise ToolError(f"no task {ref}; call list_tasks for the ids and numbers")
        if item.get("done"):
            return {"task": self._view(item, work_items.task_numbers(work_items.list_items())), "changed": False}
        work_items.complete_item(item["id"])
        item = next((it for it in work_items.list_items() if it.get("id") == item["id"]), item)
        return {"task": self._view(item, work_items.task_numbers(work_items.list_items())), "changed": True,
                "note": "the launcher closes this task's tabs within a few seconds (this session's "
                        "tab too, if it is linked to it); reopen_task brings the task back, not the tabs"}

    def reopen_task(self, tab_id: str, args: dict) -> dict:
        _only(args, ("id",))
        wi_id = self._ref(args)
        item = work_items.resolve_ref(work_items.list_items(), wi_id)
        if item is None:
            raise ToolError(f"no task {wi_id}; call list_tasks with include_done for the ids and numbers")
        if not item.get("done"):
            raise ToolError("that task is not done")
        item = work_items.reopen_item(item["id"]) or item
        return {"task": self._view(item, work_items.task_numbers(work_items.list_items()))}

    @staticmethod
    def _ref(args: dict) -> str:
        """The `id` argument as text: a wi_ id, "CM-4", or a bare number."""
        ref = args.get("id")
        if isinstance(ref, int) and not isinstance(ref, bool):
            ref = str(ref)
        if not isinstance(ref, str) or not ref.strip() or len(ref) > 64:
            raise ToolError("id is required: the wi_ id, \"CM-4\" or 4")
        return ref.strip()
