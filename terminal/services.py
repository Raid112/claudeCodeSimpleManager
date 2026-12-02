"""Host services the soft reload can rebuild without touching the tabs.

The PTYs, the browser WebSocket and the mod bridge live for the whole process: a
claude tab is a child of this process, so restarting it kills every tab. What sits
on top of them (the Hermes gateway, the wake publisher, the task tools) is rebuilt
from here, by main.py at boot and by terminal/hot_reload.py on the soft reload.
This module is reloaded with them, so a wiring change here needs no restart either.
"""
from __future__ import annotations

import os


def start_gateway(pty_manager, load_config, previous=None, port=None):
    """The Hermes gateway (127.0.0.1:8787). Carries tokens and the emergency stop
    over from `previous`: a reload must never clear a stop or revive a revoked token."""
    from terminal import agent_gateway, work_items, jira_client, teams_graph
    from terminal.hermes_runtime import read_hermes_token
    cfg = load_config()
    gateway = agent_gateway.AgentGateway(
        pty_manager, work_items, jira_client, teams_graph,
        host="127.0.0.1",
        port=int(port if port is not None else os.environ.get("CLAUDEMANAGER_AGENT_GATEWAY_PORT", "8787")),
        hermes_token=read_hermes_token(),
        operator_token=os.environ.get("CLAUDEMANAGER_OPERATOR_CAPABILITY"),
        groups=cfg.get("groups", []),
        auto_prompt_groups=cfg.get("hermes_auto_prompt_groups", []),
    )
    if previous is not None:
        with previous._token_lock:
            gateway._hermes_token = previous._hermes_token
            gateway._operator_token = previous._operator_token
            gateway._revoked_hermes_tokens = set(previous._revoked_hermes_tokens)
            gateway._emergency_stopped = previous._emergency_stopped
    gateway.start()
    return gateway


def start_publisher(load_config, previous=None):
    """Tab events -> Hermes. config.json "hermes_wake": "kanban" (default) wakes the
    open desktop chat through a kanban task; "webhook" is the old route (needs Hermes'
    webhook platform on); "off" disables wake-ups. Returns (publisher | None, note)."""
    from terminal import hermes_events, hermes_kanban, secrets_store
    mode = str(load_config().get("hermes_wake", "kanban"))
    publisher = None
    if mode == "kanban" and hermes_kanban.hermes_exe(hermes_kanban.hermes_home()).exists():
        publisher = hermes_kanban.KanbanEventsPublisher()
        # Which finish answered Hermes is decided by order; without the last finish per
        # tab the next card would call Caio's turn "seu".
        if previous is not None and hasattr(previous, "_last_finish"):
            publisher._last_finish.update(previous._last_finish)
    elif mode == "webhook":
        secret = secrets_store.hermes_webhook_secret()
        if secret:
            publisher = hermes_events.HermesEventsPublisher(secret)
    if publisher is None:
        return None, f"disabled (hermes_wake={mode})"
    publisher.start()
    return publisher, mode


def attach_task_tools(mod_bridge, pty_manager) -> str:
    """The Work Item tools a tab's session calls, on the mod bridge's listener."""
    if mod_bridge is None:
        return "no mod bridge"
    from terminal import task_tools
    mod_bridge.mcp = task_tools.TaskTools(pty_manager)
    return "ok"
