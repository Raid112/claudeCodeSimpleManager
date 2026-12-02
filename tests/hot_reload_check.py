"""Soft reload in a real process: a copy of the repo, a gateway on port 0, a module
edited on disk, Host.soft_reload, and the new code answering on the same port."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CHILD = textwrap.dedent('''
    import json, os, sys, time, urllib.request
    sys.path.insert(0, os.getcwd())
    from terminal import hot_reload, work_items, agent_decisions, services

    class FakePty:
        sessions = {}
        def get_all_sessions(self): return []
        def __getattr__(self, name): return lambda *a, **k: None

    class FakeModBridge:
        mcp = None

    cfg = {"hermes_wake": "off", "groups": []}
    mb = FakeModBridge()
    host = hot_reload.Host(FakePty(), mb, lambda: cfg)
    host.start_services()
    port = host.gateway.actual_port
    mutex, plock = work_items._MUTEX, agent_decisions._PROCESS_LOCK
    first_tools = mb.mcp

    out = {"port": port, "noop": host.soft_reload()}
    p = os.path.join("terminal", "agent_gateway.py")
    src = open(p, encoding="utf-8").read()
    src += "\\nSOFT_RELOAD_MARK = 'v2'\\n"
    time.sleep(0.05)
    open(p, "w", encoding="utf-8").write(src)
    os.utime(p, (time.time() + 5, time.time() + 5))
    out["reload"] = host.soft_reload()
    from terminal import agent_gateway
    out["mark"] = getattr(agent_gateway, "SOFT_RELOAD_MARK", None)
    out["same_port"] = host.gateway.actual_port == port
    out["same_locks"] = work_items._MUTEX is mutex and agent_decisions._PROCESS_LOCK is plock
    out["new_gateway_class"] = type(host.gateway) is agent_gateway.AgentGateway
    out["tools_rebuilt"] = mb.mcp is not first_tools and mb.mcp is not None
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/sessions", timeout=3)
        out["http"] = "200"
    except urllib.error.HTTPError as e:
        out["http"] = str(e.code)
    open(os.path.join("terminal", "hermes_kanban.py"), "a", encoding="utf-8").write("\\nthis is not python(\\n")
    os.utime(os.path.join("terminal", "hermes_kanban.py"), (time.time() + 9, time.time() + 9))
    before = host.gateway
    out["syntax"] = host.soft_reload()
    out["syntax_untouched"] = host.gateway is before
    pm = os.path.join("terminal", "pty_manager.py")
    os.utime(pm, (time.time() + 9, time.time() + 9))
    out["hard_listed"] = "terminal/pty_manager.py" in host.soft_reload()["needs_restart"]
    host.stop_services()
    print("RESULT" + json.dumps(out))
''')


def main():
    tmp = Path(tempfile.mkdtemp())
    try:
        for d in ("terminal", "api"):
            shutil.copytree(ROOT / d, tmp / d, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(ROOT / "main.py", tmp / "main.py")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "HERMES"))}
        env.update(LOCALAPPDATA=str(tmp / "appdata"), CLAUDEMANAGER_AGENT_GATEWAY_PORT="0",
                   PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
        (tmp / "appdata").mkdir()
        proc = subprocess.run([sys.executable, "-c", CHILD], cwd=tmp, env=env,
                              capture_output=True, text=True, timeout=120)
        line = next((l for l in proc.stdout.splitlines() if l.startswith("RESULT")), None)
        assert line, proc.stdout[-2000:] + proc.stderr[-3000:]
        r = json.loads(line[6:])
        assert r["noop"]["summary"] == "nada pra recarregar", r["noop"]
        assert r["reload"]["ok"], r["reload"]
        assert r["reload"]["changed"] == ["terminal/agent_gateway.py"], r["reload"]
        assert r["mark"] == "v2" and r["same_port"] and r["same_locks"], r
        assert r["new_gateway_class"] and r["tools_rebuilt"], r
        assert r["http"] in ("401", "403"), r  # up, on new code, still fail-closed
        assert not r["syntax"]["ok"] and "hermes_kanban.py" in r["syntax"]["summary"], r["syntax"]
        assert r["syntax_untouched"], r
        assert r["hard_listed"], r
        print("hot reload checks passed")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
