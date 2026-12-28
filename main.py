"""
Claude Code Launcher — Manage multiple Claude Code instances with embedded terminals.
Uses pywebview + xterm.js + pywinpty.
"""

import sys
import os

# Ensure imports work from project root
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# O winrt (do windows_toasts) traz um MSVCP140.dll 14.29 na própria pasta. Se ele carrega
# primeiro (primeiro toast), o ctranslate2 do ditado usa esse velho e o processo morre com
# 0xc0000005 no mutex. Carregar o do System32 antes faz os dois usarem o novo (medido).
try:
    import ctypes
    ctypes.WinDLL(os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "msvcp140.dll"))
except Exception:
    pass


def _read_hook_stdin() -> str:
    """Read the whole hook payload from fd 0.

    We read the raw file descriptor instead of sys.stdin because a windowed
    PyInstaller build (console=False) sets sys.stdin to None even when the
    parent (claude) piped the payload in — fd 0 still carries it.
    """
    chunks = []
    try:
        while True:
            chunk = os.read(0, 65536)
            if not chunk:
                break
            chunks.append(chunk)
    except Exception:
        pass
    return b"".join(chunks).decode("utf-8", "replace")


def _run_hook_notify():
    """Claude Code hook entry point.

    Spawned by the generated --settings hooks (see terminal/hooks_settings.py).
    Reads the hook payload on stdin and records the session's authoritative state.
    MUST NOT fail loudly: a non-zero exit from a UserPromptSubmit hook BLOCKS the
    user's claude turn (validated empirically).
    """
    try:
        import json
        from terminal.hook_state import write_event

        raw = _read_hook_stdin()
        payload = json.loads(raw) if raw.strip() else {}
        # CLAUDEMANAGER_TAB and CLAUDEMANAGER_SESSION_KEY are injected into the pty
        # env at spawn (pty_manager.build_child_env) and inherited down
        # powershell -> claude -> this hook. tab_id identifies the tab regardless of
        # how many /clear or /resume swapped the session_id underneath; session_key
        # is the same stable identity recorded directly, so no tab_id -> session_key
        # mapping is needed when this event is read back.
        tab_id = os.environ.get("CLAUDEMANAGER_TAB")
        session_key = os.environ.get("CLAUDEMANAGER_SESSION_KEY")
        # tool_name is only present on Pre/PostToolUse payloads; None elsewhere.
        write_event(payload.get("session_id"), payload.get("hook_event_name"),
                    tool_name=payload.get("tool_name"), tab_id=tab_id, session_key=session_key)
    except Exception:
        pass
    sys.exit(0)


# Handle the hook invocation before importing webview / heavy modules so it stays
# fast and never boots the GUI when frozen (sys.executable is the GUI exe).
if "--hook-notify" in sys.argv:
    _run_hook_notify()

# Instância SDK (segundo atalho, ClaudeCodeLauncherSDK.vbs): abas claude rodam pelo Claude
# Agent SDK em vez de TUI num PTY (Docs/plans/2026-12-14-cm-sdk.md). Uma instância por vez
# (normal ou SDK), com o mesmo sessions.json: _ensure_single_instance.
SDK_MODE = "--sdk" in sys.argv
if SDK_MODE:
    os.environ["CLAUDEMANAGER_INSTANCE"] = "sdk"


import socketserver
import threading
import time


def _load_dotnet():
    """pywebview's .NET side is most of the import time and runs outside the GIL: load it
    beside our own modules. main() meets it again in _patch_clipboard_permissions."""
    try:
        import webview.platforms.edgechromium  # noqa: F401
    except Exception:
        pass   # the real import reports it


import webview

if __name__ == "__main__":
    threading.Thread(target=_load_dotnet, name="load-dotnet", daemon=True).start()

from terminal import pty_manager as pty_manager_module
from terminal.pty_manager import PtyManager
from terminal.ws_server import WebSocketServer
from terminal.hot_reload import Host
from terminal.hooks_settings import generate_hooks_settings
from terminal.hook_state import gc_orphans, get_data_dir
from terminal import priority, push, work_items, ui_log
from api.bridge import Bridge, _load_config


def _patch_clipboard_permissions():
    """pywebview never wires up WebView2's PermissionRequested event, so
    Windows silently denies clipboard access (no prompt, no error) —
    see github.com/r0x0r/pywebview/issues/1561. Wrap on_webview_ready to
    auto-allow ClipboardRead so terminal copy/paste actually reaches the
    OS clipboard."""
    try:
        from webview.platforms.edgechromium import EdgeChrome
    except ImportError:
        return

    original_on_webview_ready = EdgeChrome.on_webview_ready

    def patched_on_webview_ready(self, sender, args):
        original_on_webview_ready(self, sender, args)
        if args.IsSuccess:
            def on_permission_requested(_, perm_args):
                if perm_args.PermissionKind == perm_args.PermissionKind.ClipboardRead:
                    perm_args.State = perm_args.State.Allow
            sender.CoreWebView2.PermissionRequested += on_permission_requested

    EdgeChrome.on_webview_ready = patched_on_webview_ready


# WebView2 runs Edge's component updater and background requests in every app that embeds it, for a
# profile that is thrown away when the window closes. This one only shows its own local page:
# without them the idle browser process costs an eighth (0.13 instead of 1.0 ms of CPU a second).
_BROWSER_ARGS = "--disable-component-update --disable-background-networking"


def _start_window(debug: bool) -> None:
    """webview.start() with _BROWSER_ARGS, through the variable WebView2 reads when it creates its
    environment. Gone once the page is up: the tabs' programs inherit ours."""
    name = "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"
    before = os.environ.get(name)
    os.environ[name] = f"{before} {_BROWSER_ARGS}" if before else _BROWSER_ARGS

    def restore():
        if before is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = before

    webview.windows[0].events.loaded += restore
    webview.start(debug=debug)


WINDOW_TITLES = ("Claude Code Launcher", "Claude Code Launcher (SDK)")
_INSTANCE_LOCK = None  # handle aberto pela vida do processo


def _ensure_single_instance() -> bool:
    """Uma instância por vez: as duas leem e gravam o mesmo sessions.json, e a mesma sessão
    claude retomada em dois processos estraga o transcript. Lock de arquivo, mais a busca da
    janela pelo título (pega uma instância antiga, de antes deste lock)."""
    global _INSTANCE_LOCK
    import ctypes
    other = any(ctypes.windll.user32.FindWindowW(None, t) for t in WINDOW_TITLES)
    if not other:
        try:
            import msvcrt
            from terminal.hook_state import get_data_dir
            fh = open(get_data_dir() / "instance.lock", "a+b")
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            _INSTANCE_LOCK = fh
        except OSError:
            other = True
        except Exception:
            pass  # sem lock não é motivo pra não abrir
    if other:
        ctypes.windll.user32.MessageBoxW(
            None, "Já tem um Claude Code Launcher aberto (normal ou SDK). Feche ele e abra de novo.",
            "Claude Code Launcher", 0x40)
        return False
    return True


# Chores no one waits for start once the tabs of the last session are up.
AFTER_BOOT_S = 15.0


def _after_boot():
    if SDK_MODE:
        # The first prompt needs the SDK, and importing it takes seconds on a busy machine.
        from terminal.sdk_session import preload_sdk
        preload_sdk()
    time.sleep(AFTER_BOOT_S)
    try:
        work_items.gc_events()  # drop event partitions older than 60 days
    except Exception:
        pass
    ui_log.gc()  # UI diagnostics: keep a week (see terminal/ui_log.py)

    # Warm up the Teams Graph token so a fresh machine (no MSAL cache) gets its one-time
    # device-code login without blocking app boot. With a valid cache this is a silent
    # refresh; with none it prints the device-flow prompt to the console. No-op when Graph
    # creds are absent.
    try:
        from terminal import teams_graph
        if teams_graph.available():
            teams_graph.ensure_auth()
            teams_graph.list_recent()  # warm the link-popover cache so first open is instant
    except Exception:
        pass


def main():
    if not _ensure_single_instance():
        return
    _patch_clipboard_permissions()

    # Generate the per-session hooks settings (points at this executable) and
    # sweep stale hook-state files left by crashed/old sessions. Never let this
    # setup take down the app: on failure, claude just spawns without --settings
    # and falls back to the output heuristic for status.
    try:
        hooks_settings_path = generate_hooks_settings()
    except Exception as e:
        print(f"Hook settings setup failed; status falls back to heuristic: {e}")
        hooks_settings_path = None
    ui_log.log("app.start", src="py")
    config = _load_config()
    boost = config.get("priority_boost") is not False
    if boost:
        priority.raise_self()   # see terminal/priority.py

    # Claude Code mod (Docs/plans/2026-10-19-ClaudeManagerMod.md): with
    # config.json -> claude_mod.enabled, claude tabs load mods/claudemanager-bridge
    # and report state over a loopback endpoint instead of the --settings hooks.
    # Any failure here leaves every tab on the hooks path.
    mod_bridge, mod_dir, hello_timeout_s = None, None, 30.0
    claude_mod = config.get("claude_mod") or {}
    # Na instância SDK o listener sobe sempre: é ele que serve as task tools (POST /mcp) pras
    # abas SDK, passadas como mcp_servers (sdk_session._options). O mod em si não é carregado.
    if claude_mod.get("enabled") or SDK_MODE:
        try:
            from terminal.mod_bridge import ModBridgeServer
            candidate = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mods", "claudemanager-bridge")
            if not os.path.isfile(os.path.join(candidate, ".claude-plugin", "plugin.json")):
                raise FileNotFoundError(candidate)
            hello_timeout_s = float(claude_mod.get("hello_timeout_s", 30))
            mod_bridge = ModBridgeServer()
            mod_bridge.start()
            mod_dir = candidate.replace("\\", "/")
            print(f"Claude mod bridge running at {mod_bridge.url}")
        except Exception as exc:
            print(f"Claude mod bridge unavailable; claude tabs use hooks: {exc}")
            mod_bridge, mod_dir = None, None
    if SDK_MODE:
        mod_dir = None  # abas powershell/codex seguem no PTY com hooks

    # Initialize PTY manager and WebSocket server
    pty_manager_module.USE_CONPTY = config.get("pty_backend") != "winpty"
    sdk_options = None
    if SDK_MODE:
        # config.json -> "sdk": {"permission_mode", "code_mode", "model", "effort"}: tudo opcional e
        # só pra contrariar o ~/.claude/settings.json; sem nada a aba SDK é o mesmo Claude Code do TUI.
        sdk_options = dict(config.get("sdk") or {})
    pty_manager = PtyManager(hooks_settings_path=hooks_settings_path, mod_bridge=mod_bridge,
                             mod_dir=mod_dir, hello_timeout_s=hello_timeout_s,
                             sdk_options=sdk_options)
    ws_server = WebSocketServer(pty_manager, host="127.0.0.1", port=0)
    ws_server.booster = priority.Booster(enabled=boost)
    ws_server.start()

    print(f"WebSocket server running on port {ws_server.actual_port}")

    # Hermes gateway, wake publisher and task tools: terminal/services.py, held by
    # terminal/hot_reload.Host so the "soft" button can rebuild them on new code
    # without touching the tabs. Each one fails closed on its own: the desktop app
    # stays usable with the agent path off. Tokens are never printed.
    host = Host(pty_manager, mod_bridge, lambda: sys.modules["api.bridge"]._load_config())

    # Create bridge (JS API)
    bridge = Bridge(pty_manager, ws_server)
    bridge.set_host(host)
    host.bridge = bridge

    # Changes go to the page as they happen (terminal/push.py): tab lifecycle from the
    # manager, everything on disk (hook states, work items, decisions) from the watcher.
    # The reads go through the bridge by name so a soft reload's new code answers them.
    ws_server.reader = lambda name: getattr(bridge, name)()
    ws_server.log_sink = ui_log.append
    pty_manager.on_change = lambda: ws_server.hub.notify("terminals")
    watcher = push.watch_data_dir(ws_server.hub, get_data_dir())
    host.events_watched = watcher is not None
    ws_server.watched = lambda: watcher is not None and watcher.running
    if watcher is None:
        ui_log.log("push.watch.failed", src="py")
    ws_server.hub.subscribe(lambda topic: host.event_logged() if topic == push.EVENTS else None)

    # The services start beside the window; tabs wait for them (Bridge.services_ready).
    bridge.services_ready = threading.Event()

    def start_services():
        try:
            gc_orphans()   # before any tab exists: it also removes stray temp files
            host.start_services()
            # The publisher fails closed and *stays* closed on a configuration error (a wrong
            # secret or a missing route cannot be fixed by retrying). That is only an
            # improvement over silent retries if the operator can see it, so hand the
            # instance to the bridge for read-only status exposure.
            bridge.set_hermes_publisher(host.publisher)
        except Exception as exc:
            print(f"Services failed to start: {exc}")
        finally:
            bridge.services_ready.set()

    services_thread = threading.Thread(target=start_services, name="services", daemon=True)
    services_thread.start()
    threading.Thread(target=_after_boot, name="after-boot", daemon=True).start()

    # pywebview's page server wakes twice a second to see whether it should stop. Nobody asks
    # it to; ours have their own way (terminal/quiet_server.py).
    socketserver.BaseServer.serve_forever.__defaults__ = (3600.0,)

    # Create pywebview window
    web_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
    window = webview.create_window(
        "Claude Code Launcher (SDK)" if SDK_MODE else "Claude Code Launcher",
        url=os.path.join(web_dir, "index.html"),
        js_api=bridge,
        width=1200,
        height=800,
        min_size=(900, 500),
        background_color="#0a0a0a",
        text_select=True,
    )

    bridge.set_window(window)

    def on_closing():
        try:
            bridge.save_sessions_from_backend()
        except Exception:
            pass
        services_thread.join(5)
        host.stop_services()
        if watcher is not None:
            watcher.stop()
        try:
            ws_server.stop()
        except Exception:
            pass
        pty_manager.close_all()
        if mod_bridge is not None:
            try:
                mod_bridge.stop()
            except Exception:
                pass

    window.events.closing += on_closing

    # Parked ("aguardando") items come back on their own when the person answers — that poll
    # lives in Bridge.poll_wake, called from the frontend's refresh tick (see web/js/app.js),
    # not in a thread here: a background timer rewriting work_items.json unattended can bury
    # a change the user just made.

    # DevTools only when asked for (CLAUDEMANAGER_DEBUG=1). It used to open with every
    # window, which is a request inspector nobody asked for on every launch; the UI log
    # in %LOCALAPPDATA%\ClaudeManager\logs covers the diagnostics it was there for.
    _start_window(debug=os.environ.get("CLAUDEMANAGER_DEBUG") == "1")


if __name__ == "__main__":
    main()
