import copy
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from integrations.hermes.mcp_server import McpServer, RuntimeAttestation, McpProtocolError


def attestation():
    return RuntimeAttestation(
        hermes_profile="claudemanager",
        hermes_version="0.19.0",
        provider="openai-codex",
        model="gpt-5.6-luna",
        config_hash="a" * 64,
        session_id="runtime-1",
    )


def test_tool_surface_is_narrow_and_protocol_errors_are_distinct():
    server = McpServer("http://127.0.0.1:1", "token", attestation(), request_fn=lambda *args: (200, {}))
    names = {tool["name"] for tool in server.tools()}
    assert "list_sessions" in names and "submit_proposal" in names
    assert "approve" not in names and "execute" not in names and "raw_websocket" not in names
    # Task 2: dispatch is host-owned, so there is no tool that can trigger a
    # PTY write -- only a read of the host's own dispatch receipt.
    assert "send_prompt" not in names and "get_execution_receipt" in names
    result = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    assert "result" in result
    try:
        server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {}})
    except McpProtocolError:
        pass
    else:
        raise AssertionError("malformed MCP call must be a protocol error")


def test_mcp_lifecycle_notifications_do_not_emit_responses_and_ping_is_supported():
    server = McpServer("http://127.0.0.1:1", "token", attestation(), request_fn=lambda *args: (200, {}))
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}) is None
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {}}) is None
    assert server.handle({"jsonrpc": "2.0", "id": 7, "method": "ping", "params": {}}) == {
        "jsonrpc": "2.0", "id": 7, "result": {}
    }


def test_business_rejection_is_mcp_is_error_and_second_cycle_can_submit():
    calls = []

    def request(method, path, payload=None):
        calls.append((method, path, payload))
        if len(calls) == 1:
            return 403, {"error": "wrong_scope", "decision_id": "v1"}
        return 201, {"proposal": {"decision_id": "v2", "status": "awaiting_approval"}}

    server = McpServer("http://127.0.0.1:1", "token", attestation(), request_fn=request)
    first = {"decision_id": "v1", "model": {"provider": "openai-codex", "name": "gpt-5.6-luna",
             "attestation": {"hermes_profile": "x", "hermes_version": "x", "config_hash": "b" * 64,
                              "session_id": "x"}}}
    rejected = server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                              "params": {"name": "submit_proposal", "arguments": {"proposal": first}}})
    assert rejected["result"]["isError"] is True
    assert "decision_id" in rejected["result"]["structuredContent"]
    second = copy.deepcopy(first)
    second["decision_id"] = "v2"
    accepted = server.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                              "params": {"name": "submit_proposal", "arguments": {"proposal": second}}})
    assert accepted["result"]["isError"] is False
    assert len(calls) == 2
    replan = server.handle({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                            "params": {"name": "get_replan", "arguments": {"decision_id": "v1"}}})
    assert replan["result"]["isError"] is True


def test_attestation_must_be_effective_luna():
    try:
        RuntimeAttestation("profile", "0.1", "other", "auto", "a" * 64, "s").verify()
    except ValueError:
        pass
    else:
        raise AssertionError("alternate model must be denied")


def test_execution_tools_have_strict_contracts_and_call_semantic_routes():
    calls = []

    def request(method, path, payload=None):
        calls.append((method, path, payload))
        if path.startswith("/v1/proposals/"):
            return 200, {"decision": {"decision_id": "d-1", "status": "approved",
                                       "execution": {"state": "SENT", "request_id": "r-2"}}}
        if path == "/v1/sessions":
            return 201, {"session": {"session_key": "new-session", "state": "DISPATCHED"}}
        if path == "/v1/work-items/link":
            return 201, {"link": {"session_key": payload["session_key"],
                                   "work_item_id": payload["work_item_id"], "link_key": "csid-1"}}
        return 200, {}

    server = McpServer("http://127.0.0.1:1", "token", attestation(), request_fn=request)
    tools = {tool["name"]: tool for tool in server.tools()}
    assert "send_prompt" not in tools
    for name, fields in {
        "get_decision": {"decision_id"},
        "open_session": {"request_id", "group_id"},
        "link_work_item": {"request_id", "session_key", "work_item_id"},
        "get_execution_receipt": {"decision_id"},
    }.items():
        schema = tools[name]["inputSchema"]
        assert set(schema["required"]) == fields
        assert schema.get("additionalProperties") is False

    def call(name, arguments):
        return server.handle({"jsonrpc": "2.0", "id": name, "method": "tools/call",
                              "params": {"name": name, "arguments": arguments}})

    assert call("get_decision", {"decision_id": "d-1"})["result"]["isError"] is False
    assert call("open_session", {"request_id": "r-1",
                                  "group_id": "group-1"})["result"]["isError"] is False
    link_call = call("link_work_item", {"request_id": "r-3", "session_key": "session-1",
                                        "work_item_id": "wi_1"})
    assert link_call["result"]["isError"] is False
    assert link_call["result"]["structuredContent"] == {
        "link": {"session_key": "session-1", "work_item_id": "wi_1", "link_key": "csid-1"}}
    receipt_call = call("get_execution_receipt", {"decision_id": "d-1"})
    assert receipt_call["result"]["isError"] is False
    assert receipt_call["result"]["structuredContent"] == {
        "decision_id": "d-1", "request_id": "r-2",
        "state": "HOST_WRITE_ACCEPTED", "retryable": False,
    }
    assert calls == [
        ("GET", "/v1/proposals/d-1", None),
        ("POST", "/v1/sessions", {"request_id": "r-1", "group_id": "group-1"}),
        ("POST", "/v1/work-items/link",
         {"request_id": "r-3", "session_key": "session-1", "work_item_id": "wi_1"}),
        ("GET", "/v1/proposals/d-1", None),
    ]
    try:
        call("link_work_item", {"request_id": "r-4", "session_key": "session-1",
                                "work_item_id": "wi_1", "extra": True})
    except McpProtocolError:
        pass
    else:
        raise AssertionError("link_work_item must reject unknown arguments")
    try:
        call("get_execution_receipt", {"decision_id": "d-1", "extra": True})
    except McpProtocolError:
        pass
    else:
        raise AssertionError("get_execution_receipt must reject unknown arguments")
    # open_session no longer accepts decision_id/proposal_hash: it isn't a proposal.
    try:
        call("open_session", {"request_id": "r-4", "group_id": "group-1", "decision_id": "d-1"})
    except McpProtocolError:
        pass
    else:
        raise AssertionError("open_session must reject decision_id/proposal_hash now")


def test_execution_errors_and_unknown_receipts_are_visible_without_sensitive_fields():
    def error_request(method, path, payload=None):
        return 503, {"error": "gateway_unavailable", "token": "secret", "path": r"C:\private"}

    server = McpServer("http://127.0.0.1:1", "token", attestation(), request_fn=error_request)
    result = server.handle({"jsonrpc": "2.0", "id": 10, "method": "tools/call",
                            "params": {"name": "get_execution_receipt",
                                       "arguments": {"decision_id": "d-1"}}})
    assert result["result"]["isError"] is True
    encoded = json.dumps(result)
    assert "secret" not in encoded and "C:\\private" not in encoded

    server = McpServer("http://127.0.0.1:1", "token", attestation(),
                       request_fn=lambda *args: (200, {"decision": {
                           "decision_id": "d-1", "status": "unknown",
                           "execution": {"state": "UNKNOWN", "request_id": "r-1"}}}))
    result = server.handle({"jsonrpc": "2.0", "id": 11, "method": "tools/call",
                            "params": {"name": "get_execution_receipt",
                                       "arguments": {"decision_id": "d-1"}}})
    assert result["result"]["isError"] is True
    assert result["result"]["structuredContent"]["state"] == "PROVIDER_PROCESSING_UNKNOWN"


def test_adapter_runs_as_documented_direct_script():
    env = os.environ.copy()
    env.update({
        "CLAUDEMANAGER_HERMES_TOKEN": "test-token-not-a-secret-1234567890",
        "HERMES_PROFILE": "claudemanager-test", "HERMES_VERSION": "0.19.0",
        "HERMES_PROVIDER": "openai-codex", "HERMES_MODEL": "gpt-5.6-luna",
        "HERMES_CONFIG_HASH": "a" * 64, "HERMES_SESSION_ID": "stdio-test",
    })
    process = subprocess.run(
        [sys.executable, str(ROOT / "integrations" / "hermes" / "mcp_server.py")],
        input='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n'
              '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}\n',
        text=True, capture_output=True, cwd=str(ROOT.parent), env=env, timeout=10,
    )
    assert process.returncode == 0, process.stderr
    responses = [json.loads(line) for line in process.stdout.splitlines() if line.strip()]
    assert responses[0]["result"]["serverInfo"]["name"] == "claudemanager-hermes-bridge"
    assert "get_decision" in {tool["name"] for tool in responses[1]["result"]["tools"]}


def test_task_tools_route_and_validate():
    calls = []

    def request(method, path, payload=None):
        calls.append((method, path, payload))
        return 201 if method == "POST" else 200, {"ok": True}

    server = McpServer("http://127.0.0.1:1", "token", attestation(), request_fn=request)

    def call(name, arguments):
        return server.handle({"jsonrpc": "2.0", "id": name, "method": "tools/call",
                              "params": {"name": name, "arguments": arguments}})

    assert call("list_work_items", {})["result"]["isError"] is False
    call("list_work_items", {"include_done": True})
    call("list_my_jira", {})
    call("create_work_item", {"request_id": "c-1", "title": "PR billing#1792", "description": "review"})
    assert calls == [
        ("GET", "/v1/work-items", None),
        ("GET", "/v1/work-items?all=1", None),
        ("GET", "/v1/jira/mine", None),
        ("POST", "/v1/work-items", {"request_id": "c-1", "title": "PR billing#1792", "description": "review"}),
    ]
    for bad in ({"request_id": "c-2"}, {"request_id": "c-2", "title": " "},
                {"request_id": "c-2", "title": "x", "extra": 1}):
        try:
            call("create_work_item", bad)
        except McpProtocolError:
            pass
        else:
            raise AssertionError(f"create_work_item must reject {bad}")


def test_stdio_survives_non_cp1252_text():
    # A Teams message with an emoji killed the process on Windows (cp1252 pipe).
    import http.server
    import threading
    emoji = chr(0x1F600)

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"results": [{"text": "oi " + emoji}]}, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    env = os.environ.copy()
    env.update({
        "CLAUDEMANAGER_HERMES_TOKEN": "test-token-not-a-secret-1234567890",
        "CLAUDEMANAGER_AGENT_GATEWAY_URL": f"http://127.0.0.1:{httpd.server_address[1]}",
        "HERMES_PROFILE": "claudemanager-test", "HERMES_VERSION": "0.19.0",
        "HERMES_PROVIDER": "openai-codex", "HERMES_MODEL": "gpt-5.6-luna",
        "HERMES_CONFIG_HASH": "a" * 64, "HERMES_SESSION_ID": "stdio-test",
    })
    env.pop("PYTHONIOENCODING", None)
    env.pop("PYTHONUTF8", None)
    lines = ('{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"poll_sources","arguments":{}}}\n'
             '{"jsonrpc":"2.0","id":2,"method":"ping"}\n')
    try:
        process = subprocess.run(
            [sys.executable, str(ROOT / "integrations" / "hermes" / "mcp_server.py")],
            input=lines.encode("utf-8"), capture_output=True, cwd=str(ROOT.parent), env=env, timeout=30,
        )
    finally:
        httpd.shutdown()
    assert process.returncode == 0, process.stderr
    responses = [json.loads(line) for line in process.stdout.decode("utf-8").splitlines() if line.strip()]
    assert [r["id"] for r in responses] == [1, 2], responses
    assert emoji in json.dumps(responses[0], ensure_ascii=False)



def test_claude_code_client_runs_without_attestation_and_hides_proposals():
    calls = []
    server = McpServer("http://127.0.0.1:1", "token", None,
                       request_fn=lambda *args: (calls.append(args), (200, {"ok": True}))[1])
    listed = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    names = {tool["name"] for tool in listed["result"]["tools"]}
    assert "list_sessions" in names and "send_owned_prompt" in names
    assert not names & McpServer.PROPOSAL_TOOLS, names
    try:
        server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                       "params": {"name": "submit_proposal", "arguments": {"proposal": {}}}})
    except McpProtocolError:
        pass
    else:
        raise AssertionError("proposal tool must be refused without attestation")
    server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                   "params": {"name": "get_health", "arguments": {}}})
    assert calls and calls[-1][1] == "/v1/health"


def test_set_work_item_state_done_is_claude_code_only_and_takes_short_refs():
    calls = []

    def request(method, path, payload=None):
        calls.append((method, path, payload))
        return 201, {"work_item": {"ok": True}}

    def call(server, arguments):
        return server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                              "params": {"name": "set_work_item_state", "arguments": arguments}})

    claude = McpServer("http://127.0.0.1:1", "token", None, request_fn=request)
    schema = next(t for t in claude.tools() if t["name"] == "set_work_item_state")["inputSchema"]
    assert "done" in schema["properties"]["state"]["enum"]
    assert call(claude, {"request_id": "r-1", "work_item_id": "CM-4", "state": "done"})["result"]["isError"] is False
    assert call(claude, {"request_id": "r-2", "work_item_id": 4, "state": "done"})["result"]["isError"] is False
    assert [c[2]["work_item_id"] for c in calls] == ["CM-4", "4"], calls
    assert calls[0][2]["state"] == "done"
    for bad in ({"request_id": "r-3", "work_item_id": True, "state": "done"},
                {"request_id": "r-3", "work_item_id": 4.5, "state": "done"},
                {"request_id": "r-3", "work_item_id": "CM 4;x", "state": "done"},
                {"request_id": "r-3", "work_item_id": "CM-4", "state": "closed"}):
        try:
            call(claude, bad)
        except McpProtocolError:
            pass
        else:
            raise AssertionError(f"must reject {bad}")
    # Hermes (attested) keeps its old vocabulary: it can park, it cannot close
    hermes = McpServer("http://127.0.0.1:1", "token", attestation(), request_fn=request)
    hschema = next(t for t in hermes.tools() if t["name"] == "set_work_item_state")["inputSchema"]
    assert "done" in hschema["properties"]["state"]["enum"]  # one shared schema; the call is what is gated
    before = len(calls)
    try:
        call(hermes, {"request_id": "r-4", "work_item_id": "wi_1", "state": "done"})
    except McpProtocolError:
        pass
    else:
        raise AssertionError("Hermes must not close tasks")
    assert len(calls) == before
    assert call(hermes, {"request_id": "r-5", "work_item_id": "wi_1", "state": "waiting"})["result"]["isError"] is False


if __name__ == "__main__":
    tests = [value for name, value in globals().items() if name.startswith("test_")]
    for test in tests:
        test()
    print(f"{len(tests)} MCP adapter checks passed")
