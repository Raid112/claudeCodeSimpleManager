"""Checks for terminal/task_tools.py (the Work Item tools a managed Claude Code tab
calls) and its /mcp route on terminal/mod_bridge.py. Real loopback HTTP, a fake
PtyManager (no process is spawned) and a temp %LOCALAPPDATA%, so the real store is
never touched.
Run: python tests/task_tools_check.py
"""

import json
import os
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_passed = 0
_failed = 0


def check(name: str, cond: bool, extra="") -> None:
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  ok   {name}")
    else:
        _failed += 1
        print(f"  FAIL {name}  {extra}")


def tab(tab_id: str, kind: str = "claude", claude_id: str | None = None, alive: bool = True):
    return SimpleNamespace(id=tab_id, group_name="clones", path="C:/Users/x/clones",
                           session_key=f"sk-{tab_id}", claude_session_id=claude_id,
                           agent_session_id=None, terminal_type=kind, is_alive=alive)


def http(url: str, method: str = "POST", body=None, token: str | None = None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    if token is not None:
        req.add_header("X-CM-Tab-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw = resp.read()
            return resp.status, dict(resp.headers), (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        return exc.code, dict(exc.headers), (json.loads(raw) if raw else None)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="task_tools_check_"))
    os.environ["LOCALAPPDATA"] = str(tmp)
    from terminal import hook_state, work_items
    from terminal.mod_bridge import ModBridgeServer
    from terminal.task_tools import PROTOCOL_VERSIONS, TOOLS, TaskTools

    manager = SimpleNamespace(sessions={
        "tabA": tab("tabA", claude_id="claude-A"),
        "tabB": tab("tabB"),
        "tabP": tab("tabP", kind="powershell"),
        "tabX": tab("tabX", claude_id="claude-X", alive=False),
    })
    tools = TaskTools(manager)
    seq = [0]

    def rpc(method: str, params=None, tab_id: str = "tabA"):
        seq[0] += 1
        return tools.handle(tab_id, {"jsonrpc": "2.0", "id": seq[0], "method": method,
                                     "params": params or {}})

    def call(name: str, args=None, tab_id: str = "tabA"):
        """(payload, is_error) of a tools/call."""
        result = rpc("tools/call", {"name": name, "arguments": args or {}}, tab_id)["result"]
        return json.loads(result["content"][0]["text"]), result["isError"]

    try:
        # ---- 1. protocol ----
        init = rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}})["result"]
        check("1 initialize echoes a version it knows", init["protocolVersion"] == "2025-03-26")
        check("1 initialize answers its newest for one it does not",
              rpc("initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"]
              == PROTOCOL_VERSIONS[0])
        check("1 initialize declares tools and carries instructions",
              "tools" in init["capabilities"] and "Claude Code Launcher" in init["instructions"])
        check("1 a notification gets no answer",
              tools.handle("tabA", {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None)
        check("1 ping answers empty", rpc("ping")["result"] == {})
        check("1 unknown method is -32601", rpc("server/discover")["error"]["code"] == -32601)
        check("1 a non-object message is -32600", tools.handle("tabA", "x")["error"]["code"] == -32600)
        batch = tools.handle("tabA", [
            {"jsonrpc": "2.0", "id": "a", "method": "ping"},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        ])
        check("1 a batch answers only its requests", isinstance(batch, list) and len(batch) == 1
              and batch[0]["id"] == "a")
        listed = rpc("tools/list")["result"]["tools"]
        check("1 tools/list has the five tools",
              [t["name"] for t in listed] == ["list_tasks", "create_task", "update_task",
                                              "complete_task", "reopen_task"])
        check("1 every schema refuses unknown arguments",
              all(t["inputSchema"].get("additionalProperties") is False for t in TOOLS))
        check("1 unknown tool is a protocol error",
              rpc("tools/call", {"name": "delete_everything"})["error"]["code"] == -32602)

        # ---- 2. create_task ----
        made, err = call("create_task", {"title": "  revisar   o retry  ", "description": "linha 1\r\nlinha 2"})
        item = next(i for i in work_items.list_items() if i["id"] == made["task"]["id"])
        check("2 create_task creates a manual item", not err and made["created"] is True
              and item["source"] == "manual" and item["workflow_state"] == "active")
        check("2 title whitespace is collapsed", item["title"] == "revisar o retry", item["title"])
        check("2 description is stored normalized", item["description"] == "linha 1\nlinha 2")
        check("2 the item says a claude tab made it",
              item.get("created_by") == {"kind": "claude_tab", "group": "clones", "session_key": "sk-tabA"},
              item.get("created_by"))
        check("2 no link unless asked", work_items.load_store()["session_links"] == {})
        twin, err = call("create_task", {"title": "Revisar o Retry", "description": "outra"})
        check("2 a repeated title returns the first task", not err and twin["created"] is False
              and twin["task"]["id"] == made["task"]["id"] and twin["task"]["description"] == "linha 1\nlinha 2")
        check("2 ...and the store has one item", len(work_items.list_items()) == 1)
        for label, args in (("missing title", {}), ("blank title", {"title": "   "}),
                            ("title not a string", {"title": 7}),
                            ("title too long", {"title": "x" * 201}),
                            ("unknown argument", {"title": "ok", "source": "jira"}),
                            ("flag not a boolean", {"title": "ok", "link_this_tab": "yes"})):
            payload, err = call("create_task", args)
            check(f"2 refused: {label}", err is True and "error" in payload, payload)
        check("2 a refusal writes nothing", len(work_items.list_items()) == 1)

        linked, err = call("create_task", {"title": "com aba", "link_this_tab": True})
        links = work_items.load_store()["session_links"]
        check("2 link_this_tab links under the key app.js uses (claude session id)",
              not err and linked["linked"] is True and links.get("claude-A", {}).get("wi_id") == linked["task"]["id"]
              and links["claude-A"].get("group_name") == "clones" and links["claude-A"].get("path"))
        fresh, _ = call("create_task", {"title": "aba sem session id", "link_this_tab": True}, tab_id="tabB")
        check("2 a claude tab with no session id yet links under its session_key",
              work_items.load_store()["session_links"].get("sk-tabB", {}).get("wi_id") == fresh["task"]["id"])
        shell, err = call("create_task", {"title": "de um powershell", "link_this_tab": True}, tab_id="tabP")
        check("2 a tab that cannot be linked still creates the task and says so",
              not err and shell["created"] is True and shell["linked"] is False and "note" in shell)

        # ---- 3. list_tasks ----
        parked = work_items.new_item("jira", "issue parada", external_key="DS-9", status="In Review",
                                     external_url="https://example.invalid/DS-9")
        work_items.set_waiting(parked["id"], True)
        closed = work_items.new_item("manual", "já feita")
        work_items.complete_item(closed["id"])
        gone = work_items.new_item("manual", "cópia consolidada")
        store = work_items.load_store()
        next(i for i in store["items"] if i["id"] == gone["id"])["merged_into"] = parked["id"]
        work_items.save_store(store)
        work_items.link("claude-X", parked["id"], name="aba morta")
        state_file = hook_state.state_path("tabA")
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(json.dumps({"status": "running"}), encoding="utf-8")

        listing, err = call("list_tasks")
        by_title = {t["title"]: t for t in listing["tasks"]}
        check("3 list_tasks leaves out done and merged items", not err
              and "já feita" not in by_title and "cópia consolidada" not in by_title)
        check("3 states are active / waiting", by_title["revisar o retry"]["state"] == "active"
              and by_title["issue parada"]["state"] == "waiting")
        active = [t for t in listing["tasks"] if t["state"] == "active"]
        check("3 active tasks carry the sidebar's position, in order",
              [t["position"] for t in active] == list(range(1, len(active) + 1))
              and active[0]["title"] == "revisar o retry")
        check("3 a waiting task has no position", "position" not in by_title["issue parada"])
        check("3 jira fields ride along", by_title["issue parada"].get("key") == "DS-9"
              and by_title["issue parada"].get("jira_status") == "In Review"
              and by_title["issue parada"].get("url", "").endswith("DS-9"))
        check("3 a manual task has no jira fields", "key" not in by_title["com aba"]
              and "jira_status" not in by_title["com aba"])
        check("3 the calling tab is marked on its task, with its live status",
              by_title["com aba"].get("tabs") == [{"group": "clones", "status": "running", "this_tab": True}],
              by_title["com aba"].get("tabs"))
        check("3 this_tab_task_id is the caller's task", listing["this_tab_task_id"] == linked["task"]["id"])
        check("3 a dead tab reads exited and keeps its name",
              by_title["issue parada"].get("tabs") == [{"group": "clones", "name": "aba morta", "status": "exited"}],
              by_title["issue parada"].get("tabs"))
        other, _ = call("list_tasks", tab_id="tabB")
        check("3 another tab sees its own link, not the caller's",
              other["this_tab_task_id"] == fresh["task"]["id"]
              and "this_tab" not in next(t for t in other["tasks"] if t["title"] == "com aba")["tabs"][0])
        with_done, _ = call("list_tasks", {"include_done": True})
        check("3 include_done adds the closed ones, after the open ones",
              with_done["tasks"][-1]["title"] == "já feita" and with_done["tasks"][-1]["state"] == "done")
        check("3 unknown argument is refused", call("list_tasks", {"filter": "x"})[1] is True)

        # ---- 4. update_task ----
        task_id = made["task"]["id"]
        changed, err = call("update_task", {"id": task_id, "description": "texto novo"})
        check("4 update_task replaces the description", not err and changed["task"]["description"] == "texto novo")
        cleared, err = call("update_task", {"id": task_id, "description": ""})
        check("4 an empty description clears it", not err and "description" not in cleared["task"])
        renamed, err = call("update_task", {"id": task_id, "title": "revisar o retry do faturamento"})
        check("4 update_task renames a manual task", not err
              and renamed["task"]["title"] == "revisar o retry do faturamento")
        payload, err = call("update_task", {"id": parked["id"], "title": "outro nome"})
        check("4 a jira title is refused", err is True and "Jira" in payload["error"])
        described, err = call("update_task", {"id": parked["id"], "description": "contexto"})
        check("4 ...but its description can change", not err and described["task"]["description"] == "contexto")
        check("4 unknown id is refused", call("update_task", {"id": "wi_nope", "title": "x"})[1] is True)
        check("4 a merged item is not addressable",
              call("update_task", {"id": gone["id"], "description": "x"})[1] is True)
        check("4 nothing to change is refused", call("update_task", {"id": task_id})[1] is True)

        # ---- 5. a store that cannot be read ----
        store_file = work_items._store_path()
        good = store_file.read_text(encoding="utf-8")
        store_file.write_text("{ not json", encoding="utf-8")
        payload, err = call("list_tasks")
        check("5 list_tasks says the list could not be read", err is True and "try again" in payload["error"])
        payload, err = call("create_task", {"title": "não pode gravar"})
        check("5 create_task fails as a tool error, without echoing input",
              err is True and "não pode gravar" not in payload["error"], payload)
        check("5 the unreadable store was not overwritten",
              store_file.read_text(encoding="utf-8") == "{ not json")
        store_file.write_text(good, encoding="utf-8")

        # ---- 6. over HTTP, behind the tab token ----
        bridge = ModBridgeServer(mcp=tools)
        bridge.start()
        try:
            url = bridge.url + "/mcp"
            token_a = bridge.tokens.issue("tabA")
            token_b = bridge.tokens.issue("tabB")
            ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
            check("6 no token is 401", http(url, body=ping)[0] == 401)
            check("6 a wrong token is 401", http(url, body=ping, token="nope")[0] == 401)
            status, _, body = http(url, body=ping, token=token_a)
            check("6 a request gets its JSON-RPC answer", status == 200 and body == {"jsonrpc": "2.0", "id": 1, "result": {}})
            status, _, body = http(url, body={"jsonrpc": "2.0", "method": "notifications/initialized"}, token=token_a)
            check("6 a notification is 202 with no body", status == 202 and body is None)
            status, headers, _ = http(url, method="GET", token=token_a)
            check("6 GET is 405 (no stream), POST allowed", status == 405 and headers.get("Allow") == "POST")
            check("6 DELETE is 405 (no session)", http(url, method="DELETE", token=token_a)[0] == 405)
            mine = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "list_tasks", "arguments": {}}}
            seen_a = json.loads(http(url, body=mine, token=token_a)[2]["result"]["content"][0]["text"])
            seen_b = json.loads(http(url, body=mine, token=token_b)[2]["result"]["content"][0]["text"])
            check("6 the calling tab comes from the token",
                  seen_a["this_tab_task_id"] == linked["task"]["id"]
                  and seen_b["this_tab_task_id"] == fresh["task"]["id"])
            status, _, body = http(url, body=[ping, {"jsonrpc": "2.0", "method": "notifications/initialized"}],
                                   token=token_a)
            check("6 a batch body is accepted", status == 200 and isinstance(body, list) and len(body) == 1)
            check("6 the event routes still want an object",
                  http(bridge.url + "/v1/hello", body=[1], token=token_a)[0] == 400
                  and http(bridge.url + "/v1/hello", body={"session_id": "s"}, token=token_a)[0] == 200)
            bridge.tokens.revoke("tabA")
            check("6 a revoked tab is 401", http(url, body=ping, token=token_a)[0] == 401)
        finally:
            bridge.stop()

        bare = ModBridgeServer()
        bare.start()
        try:
            token = bare.tokens.issue("tabA")
            check("6 a bridge without the tools answers 404",
                  http(bare.url + "/mcp", body={"jsonrpc": "2.0", "id": 1, "method": "ping"}, token=token)[0] == 404)
        finally:
            bare.stop()

        # ---- 7. numbers, refs, complete/reopen ----
        listing, _ = call("list_tasks")
        open_tasks = listing["tasks"]
        check("7 every open task carries number and ref, unique",
              len({t["number"] for t in open_tasks}) == len(open_tasks)
              and all(t["ref"] == f"CM-{t['number']}" for t in open_tasks), open_tasks)
        check("7 the numbering note says how numbers behave", "numbering" in listing and "CM-" in listing["numbering"])
        first, second = open_tasks[0], open_tasks[1]
        work_items.set_waiting(first["id"], True)
        listing, _ = call("list_tasks")
        by_id = {t["id"]: t for t in listing["tasks"]}
        actives = [t for t in listing["tasks"] if t["state"] == "active"]
        waiting = [t for t in listing["tasks"] if t["state"] == "waiting"]
        check("7 parking a task does not change any number",
              all(by_id[t["id"]]["number"] == t["number"] for t in open_tasks),
              [(t["ref"], t["state"]) for t in listing["tasks"]])
        check("7 position stays an active-only field, 1..N in priority order",
              [t["position"] for t in actives] == list(range(1, len(actives) + 1)) and "position" not in waiting[0])
        work_items.set_waiting(first["id"], False)

        renamed, err = call("update_task", {"id": second["ref"], "description": "pelo número"})
        check("7 update_task takes CM-n", not err and renamed["task"]["id"] == second["id"]
              and renamed["task"]["description"] == "pelo número", renamed)
        by_number, err = call("update_task", {"id": str(second["number"]), "description": "pelo dígito"})
        check("7 update_task takes the bare number", not err and by_number["task"]["id"] == second["id"])

        done, err = call("complete_task", {"id": second["ref"]})
        stored = next(i for i in work_items.list_items() if i["id"] == second["id"])
        check("7 complete_task by CM-n marks it done and echoes id and title",
              not err and stored["done"] is True and done["task"]["id"] == second["id"]
              and done["task"]["state"] == "done" and done["task"]["title"] == second["title"], done)
        check("7 ...with the note about the tabs", "tabs" in done.get("note", ""))
        again, err = call("complete_task", {"id": second["id"]})
        check("7 completing a done task is a no-op, not an error",
              not err and again["task"]["state"] == "done" and again.get("changed") is False, again)
        log = [r for r in work_items.read_work_log() if r.get("kind") == "complete" and r.get("wi") == second["id"]]
        check("7 completion is logged once", len(log) == 1, log)
        check("7 a done task keeps its number", again["task"].get("number") == second["number"], again)
        gone, err = call("complete_task", {"id": "CM-99"})
        check("7 an unknown number is a refusal that names list_tasks", err and "list_tasks" in gone["error"], gone)
        check("7 DS-4 is not read as a number", call("complete_task", {"id": "DS-4"})[1] is True)
        reopened, err = call("reopen_task", {"id": second["id"]})
        stored = next(i for i in work_items.list_items() if i["id"] == second["id"])
        check("7 reopen_task brings it back active with the same number",
              not err and stored["done"] is False and reopened["task"]["state"] == "active"
              and reopened["task"]["number"] == second["number"], reopened)
        check("7 reopen on a task that is not done is refused",
              call("reopen_task", {"id": second["id"]})[1] is True)
        call("complete_task", {"id": second["id"]})
        by_ref, err = call("reopen_task", {"id": second["ref"]})
        check("7 reopen_task takes CM-n", not err and by_ref["task"]["id"] == second["id"], by_ref)

        # ---- 7b. jira: the issue a manual task is the work, or a step, of ----
        made, err = call("create_task", {"title": "papel Partner", "jira": "ds-491"})
        check("7b create_task stores jira and list shows it as key",
              not err and made["task"].get("key") == "DS-491", made)
        cleared, err = call("update_task", {"id": made["task"]["ref"], "jira": ""})
        check("7b update_task with an empty jira clears it", not err and "key" not in cleared["task"], cleared)
        set_again, err = call("update_task", {"id": made["task"]["id"], "jira": "DS-716"})
        check("7b update_task sets jira alone", not err and set_again["task"].get("key") == "DS-716", set_again)
        refused, err = call("update_task", {"id": made["task"]["id"], "jira": "https://x/browse/DS-1"})
        check("7b a value that is not a Jira key is refused", err and "Jira key" in refused["error"], refused)
        # ---- 7c. project: where a task belongs ("-" = decided outside any project) ----
        made, err = call("create_task", {"title": "dashboard do onboarding", "project": " Onboarding "})
        check("7c create_task stores the project trimmed", not err and made["task"]["project"] == "Onboarding", made)
        bare, err = call("create_task", {"title": "sem projeto ainda"})
        check("7c a task not linked yet says so: project is null, not absent",
              not err and "project" in bare["task"] and bare["task"]["project"] is None, bare)
        listing, _ = call("list_tasks")
        by_title = {t["title"]: t for t in listing["tasks"]}
        check("7c list_tasks returns the project of each task",
              by_title["dashboard do onboarding"]["project"] == "Onboarding"
              and by_title["sem projeto ainda"]["project"] is None, by_title)
        out, err = call("update_task", {"id": bare["task"]["ref"], "project": "-"})
        check("7c update_task takes '-' (decided: outside any project)", not err and out["task"]["project"] == "-", out)
        listing, _ = call("list_tasks")
        check("7c '-' is what list_tasks shows afterwards",
              {t["id"]: t for t in listing["tasks"]}[bare["task"]["id"]]["project"] == "-")
        out, err = call("update_task", {"id": bare["task"]["id"], "project": ""})
        check("7c an empty project clears it back to not linked", not err and out["task"]["project"] is None, out)
        out, err = call("update_task", {"id": made["task"]["id"], "project": "NfceAtivacao"})
        check("7c update_task switches the project and logs it",
              not err and out["task"]["project"] == "NfceAtivacao"
              and any(r.get("kind") == "project" and r.get("wi") == made["task"]["id"] for r in work_items.read_work_log()))
        out, err = call("update_task", {"id": made["task"]["id"], "title": "dashboard onboarding v2"})
        check("7c editing another field leaves the project alone", not err and out["task"]["project"] == "NfceAtivacao", out)
        refused, err = call("update_task", {"id": made["task"]["id"], "project": "x" * 200})
        check("7c an over-long project is refused", err and "80" in refused["error"], refused)
        refused, err = call("update_task", {"id": made["task"]["id"], "project": 7})
        check("7c a project that is not text is refused", err, refused)
        refused, err = call("update_task", {"id": made["task"]["id"]})
        check("7c update_task with nothing to change names project among the options",
              err and "project" in refused["error"], refused)
        jira_task = work_items.new_item("jira", "issue do jira", external_key="DS-9002")
        out, err = call("update_task", {"id": jira_task["id"], "project": "TdtGuild"})
        check("7c a Jira task can have a project too (unlike jira)", not err and out["task"]["project"] == "TdtGuild", out)
        schemas = {t["name"]: t for t in rpc("tools/list")["result"]["tools"]}
        check("7c create_task and update_task declare project, and say what '-' means",
              all("project" in schemas[n]["inputSchema"]["properties"]
                  and '"-"' in schemas[n]["inputSchema"]["properties"]["project"]["description"]
                  for n in ("create_task", "update_task")))
        check("7c list_tasks says what project null and '-' mean",
              "project" in schemas["list_tasks"]["description"] and '"-"' in schemas["list_tasks"]["description"])
        check("7 tools/list now has five tools",
              [t["name"] for t in rpc("tools/list")["result"]["tools"]]
              == ["list_tasks", "create_task", "update_task", "complete_task", "reopen_task"])

        print(f"\n{_passed} passed, {_failed} failed")
        return 1 if _failed else 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
