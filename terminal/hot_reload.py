"""Soft reload: new Python code for the host services, every tab left running.

The 🔄 soft button calls Bridge.soft_reload -> Host.soft_reload. It reloads, in
dependency order, the modules in RELOADABLE when any of them changed on disk since
the last load, then rebuilds the gateway, the wake publisher and the task tools
(terminal/services.py) and swaps the Bridge instance onto the reloaded class.

Never reloaded (the tabs depend on them, or they are __main__): every other .py and
web/. A change there is listed in `needs_restart` until the next full restart. A
page reload does not help web/ either: the frontend's restore opens new PTYs.

All or nothing as far as Python allows: every file is compiled before any reload,
so a syntax error aborts with nothing touched. A module that raises while it runs
leaves a mixed process: the result says so and asks for the full restart.

This module itself is not reloaded: it holds the services across reloads.
"""
from __future__ import annotations

import importlib
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Dependency order: each module after the ones it from-imports. All of them reload
# together when any changed, so no from-import between them goes stale.
RELOADABLE = [
    "terminal.agent_contracts",
    "terminal.agent_decisions",
    "terminal.work_items",
    "terminal.recent_closed",
    "terminal.agent_sources",
    "terminal.secrets_store",
    "terminal.jira_client",
    "terminal.teams_graph",
    "terminal.hermes_events",
    "terminal.hermes_kanban",
    "terminal.agent_gateway",
    "terminal.task_tools",
    "terminal.services",
    "api.bridge",
]
# Process-wide locks the reload must keep (each module reads them back with
# globals().get so the same object survives) and holds while it runs.
HELD_LOCKS = [("terminal.work_items", "_MUTEX"), ("terminal.agent_decisions", "_PROCESS_LOCK")]
LOCK_WAIT_S = 5.0


def _module_path(name: str) -> Path:
    return ROOT / (name.replace(".", "/") + ".py")


def _watched() -> dict[str, float]:
    """mtime of every source the app runs: python under terminal/, api/, main.py, and web/."""
    out = {}
    paths = [ROOT / "main.py", *(ROOT / "terminal").glob("*.py"), *(ROOT / "api").glob("*.py")]
    web = ROOT / "web"
    if web.exists():
        paths += [p for p in web.rglob("*") if p.is_file() and "vendor" not in p.parts]
    for p in paths:
        try:
            out[str(p.relative_to(ROOT)).replace("\\", "/")] = p.stat().st_mtime
        except OSError:
            pass
    return out


class Host:
    def __init__(self, pty_manager, mod_bridge, load_config):
        self.pty_manager = pty_manager
        self.mod_bridge = mod_bridge
        self.load_config = load_config
        self.gateway = None
        self.publisher = None
        self.publisher_note = "not started"
        self.events_watched = False   # event_logged() will be called (main.py)
        self.bridge = None
        self._lock = threading.Lock()
        self._baseline = _watched()
        self._reloadable_files = {str(_module_path(m).relative_to(ROOT)).replace("\\", "/") for m in RELOADABLE}
        self.last_result: dict | None = None

    # ---- boot / shutdown ----
    def start_services(self) -> None:
        from terminal import services
        try:
            self.gateway = services.start_gateway(self.pty_manager, self.load_config)
            print(f"Agent gateway running on port {self.gateway.actual_port}")
        except Exception as exc:
            # The desktop app must stay usable with the agent path off. No tokens logged.
            print(f"Agent gateway unavailable; Hermes integration disabled: {exc}")
            self.gateway = None
        try:
            self.publisher, self.publisher_note = services.start_publisher(self.load_config)
            self._tell_publisher()
            print(f"Hermes event publisher: {self.publisher_note}")
        except Exception as exc:
            print(f"Hermes event publisher unavailable: {exc}")
            self.publisher, self.publisher_note = None, f"error: {exc}"
        try:
            note = services.attach_task_tools(self.mod_bridge, self.pty_manager)
            if note != "ok":
                print(f"Task tools: {note}")
        except Exception as exc:
            print(f"Task tools unavailable: {exc}")

    def _tell_publisher(self) -> None:
        if self.publisher is not None:
            self.publisher.told = self.events_watched

    def event_logged(self) -> None:
        publisher = self.publisher
        if publisher is not None:
            publisher.event_logged()

    def stop_services(self) -> None:
        for svc in (self.gateway, self.publisher):
            if svc is not None:
                try:
                    svc.stop()
                except Exception:
                    pass

    # ---- the soft reload ----
    def soft_reload(self) -> dict:
        if not self._lock.acquire(blocking=False):
            return {"ok": False, "summary": "já tem um soft reload rodando", "errors": ["busy"]}
        try:
            result = self._soft_reload()
        finally:
            self._lock.release()
        result["at"] = time.strftime("%H:%M:%S")
        self.last_result = result
        return result

    def _changes(self) -> tuple[list[str], list[str]]:
        now = _watched()
        changed = [f for f, m in now.items() if self._baseline.get(f) != m]
        changed += [f for f in self._baseline if f not in now]
        soft = sorted(f for f in changed if f in self._reloadable_files)
        hard = sorted(f for f in changed if f not in self._reloadable_files)
        return soft, hard

    def _soft_reload(self) -> dict:
        t0 = time.monotonic()
        soft, hard = self._changes()
        out = {"ok": True, "reloaded": [], "restarted": [], "needs_restart": hard,
               "errors": [], "changed": soft}
        if not soft:
            out["summary"] = "nada pra recarregar"
            out["ms"] = int((time.monotonic() - t0) * 1000)
            return out

        # 1. Compile everything first: a syntax error aborts with nothing touched.
        for name in RELOADABLE:
            path = _module_path(name)
            try:
                compile(path.read_text(encoding="utf-8"), str(path), "exec")
            except SyntaxError as exc:
                out.update(ok=False, summary=f"erro de sintaxe em {path.name}:{exc.lineno}, nada mudou")
                out["errors"].append(f"{path.name}:{exc.lineno}: {exc.msg}")
                return out
            except OSError as exc:
                out.update(ok=False, summary=f"não li {path.name}, nada mudou")
                out["errors"].append(str(exc))
                return out

        # 2. Drain and stop the services built from the old code.
        old_gateway, old_publisher = self.gateway, self.publisher
        old_port = old_gateway.actual_port if old_gateway is not None else None  # same port for Hermes
        if old_publisher is not None and hasattr(old_publisher, "flush_due"):
            try:
                old_publisher.flush_due(force=True)  # the 45s batch must not vanish
            except Exception as exc:
                out["errors"].append(f"flush do publisher: {exc}")
        for svc in (old_publisher, old_gateway):
            if svc is not None:
                try:
                    svc.stop()
                except Exception as exc:
                    out["errors"].append(f"stop {svc.__class__.__name__}: {exc}")

        # 3. Reload, holding the process-wide locks so no mutator runs on half-defined code.
        held = []
        mixed = False
        try:
            for mod_name, attr in HELD_LOCKS:
                lock = getattr(sys.modules.get(mod_name), attr, None)
                if lock is None:
                    continue
                if not lock.acquire(timeout=LOCK_WAIT_S):
                    raise TimeoutError(f"{mod_name}.{attr} ocupado")
                held.append(lock)
            for name in RELOADABLE:
                module = sys.modules.get(name)
                try:
                    if module is None:
                        importlib.import_module(name)
                    else:
                        importlib.reload(module)
                    out["reloaded"].append(name.split(".")[-1])
                except Exception as exc:
                    mixed = True
                    out["errors"].append(f"{name}: {exc.__class__.__name__}: {exc}")
        except TimeoutError as exc:
            out["errors"].append(str(exc))
        finally:
            for lock in reversed(held):
                lock.release()

        # 4. Rebuild the services from the new code (the old ones come back if that fails).
        services = sys.modules.get("terminal.services")
        try:
            self.gateway = services.start_gateway(self.pty_manager, self.load_config,
                                                  previous=old_gateway, port=old_port)
            out["restarted"].append("gateway")
        except Exception as exc:
            out["errors"].append(f"gateway: {exc.__class__.__name__}: {exc}")
            self.gateway = None
            if old_gateway is not None:
                try:
                    old_gateway.port = old_port if old_port is not None else old_gateway.port
                    old_gateway.start()
                    self.gateway = old_gateway
                    out["errors"].append("gateway: voltou o código antigo")
                except Exception:
                    pass
        try:
            self.publisher, self.publisher_note = services.start_publisher(self.load_config, previous=old_publisher)
            self._tell_publisher()
            out["restarted"].append(f"publisher ({self.publisher_note})")
        except Exception as exc:
            out["errors"].append(f"publisher: {exc.__class__.__name__}: {exc}")
            self.publisher, self.publisher_note = None, f"error: {exc}"
        try:
            note = services.attach_task_tools(self.mod_bridge, self.pty_manager)
            out["restarted"].append(f"task_tools ({note})")
        except Exception as exc:
            out["errors"].append(f"task_tools: {exc}")

        # 5. The Bridge instance pywebview holds: methods are looked up by name per
        # call, so moving it onto the reloaded class gives existing methods new code.
        # A method the page did not know at load stays uncallable until the restart.
        if self.bridge is not None:
            try:
                bridge_mod = sys.modules["api.bridge"]
                self.bridge.__class__ = bridge_mod.Bridge
                self.bridge.set_hermes_publisher(self.publisher)
            except Exception as exc:
                out["errors"].append(f"bridge: {exc}")

        if not mixed and not any(e.endswith("ocupado") for e in out["errors"]):
            now = _watched()
            for f in self._reloadable_files:
                if f in now:
                    self._baseline[f] = now[f]
        out["ok"] = not out["errors"]
        if mixed:
            out["needs_restart"] = sorted(set(out["needs_restart"]) | {"(reload falhou no meio)"})
            out["summary"] = "falhou no meio: faça o restart completo"
        elif out["ok"]:
            out["summary"] = f"{len(soft)} arquivo(s) novo(s) no ar"
        else:
            out["summary"] = "recarregou com erro"
        out["ms"] = int((time.monotonic() - t0) * 1000)
        return out
