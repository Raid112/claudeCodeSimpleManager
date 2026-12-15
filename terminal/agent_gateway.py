"""Authenticated, read-only local gateway for the Hermes integration.

The gateway is intentionally a small host boundary.  It receives live dependencies by
injection, exposes only versioned context reads in this checkpoint, and never forwards a
browser WebSocket, PTY handle, filesystem path, or credential to Hermes.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from terminal.agent_contracts import (
    ACTION_LINK_WORK_ITEM, ACTION_OPEN_SESSION, ACTION_SEND_OWNED_PROMPT,
    ACTION_SET_WORK_ITEM_STATE,
    ACTION_CREATE_WORK_ITEM,
)
from terminal.input_protocol import InputProtocolError
from terminal.agent_decisions import AuthorizationError, ConflictError
from terminal import agent_decisions, hermes_events
from terminal.agent_sources import SourcePoller
from terminal.work_items import ref_label, resolve_ref, resolve_work_item_id, task_numbers


class GatewayAuthError(RuntimeError):
    pass


# GET /v1/events (see AgentGateway._handle_events).
EVENTS_DEFAULT_WINDOW_S = 900.0  # missing `since` -> a bounded recent catch-up window,
                                  # not an unbounded replay (work_items.read_events
                                  # tolerates since=None but would then walk up to 60
                                  # days of retained partitions on every call).
EVENTS_MAX_RECORDS = 500  # keeps the response well under max_response_bytes (512KB);
                           # the live log already holds 41k+ raw hook records.


class AgentGateway:
    def __init__(self, pty_manager, work_item_store, jira_adapter, teams_adapter, *,
                 host: str = "127.0.0.1", port: int = 8787,
                 hermes_token: str | None = None, operator_token: str | None = None,
                 groups: list[dict] | None = None,
                 auto_prompt_groups: list[str] | None = None,
                 max_body_bytes: int = 64 * 1024, max_query_chars: int = 256,
                 max_response_bytes: int = 512 * 1024, max_connections: int = 16):
        if host != "127.0.0.1":
            raise ValueError("the host POC must bind to 127.0.0.1")
        if not 0 <= int(port) <= 65535:
            raise ValueError("invalid gateway port")
        if not hermes_token:
            hermes_token = secrets.token_urlsafe(32)
        if not operator_token:
            operator_token = secrets.token_urlsafe(32)
        for name, token in (("hermes_token", hermes_token), ("operator_token", operator_token)):
            if not isinstance(token, str) or len(token) < 16:
                raise ValueError(f"{name} must be a high-entropy token")
        self.pty_manager = pty_manager
        self.work_item_store = work_item_store
        self.jira_adapter = jira_adapter
        self.teams_adapter = teams_adapter
        self.configured_groups = {
            str(item.get("group_id") or item.get("name")): {
                "group_id": str(item.get("group_id") or item.get("name")),
                "name": item.get("name"), "path": item.get("path"),
            }
            for item in (groups or [])
            if isinstance(item, dict) and (item.get("group_id") or item.get("name"))
        }
        # Groups whose Hermes-opened tabs accept prompts with no approval. Empty by
        # default: the lane stays closed until config.json names a group.
        self.auto_prompt_groups = {
            str(name) for name in (auto_prompt_groups or [])
            if str(name) == "*" or str(name) in self.configured_groups
        }
        self.host = host
        self.port = int(port)
        self.max_body_bytes = max(1024, int(max_body_bytes))
        self.max_query_chars = max(32, int(max_query_chars))
        self.max_response_bytes = max(1024, int(max_response_bytes))
        self._max_connections = max(1, int(max_connections))
        self._connection_slots = threading.BoundedSemaphore(self._max_connections)
        self._token_lock = threading.RLock()
        self._hermes_token = hermes_token
        self._operator_token = operator_token
        self._revoked_hermes_tokens: set[str] = set()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._emergency_stopped = False
        # request_id -> {"lock": RLock, "refcount": int}. Refcounted so eviction
        # (see _execution_lock) can never remove an entry a thread is still
        # inside, while still not growing forever like the plain dict it replaced.
        self._execution_locks: dict[str, dict] = {}
        self._execution_locks_guard = threading.Lock()
        self.source_poller = SourcePoller()

    @property
    def actual_port(self) -> int:
        return self._server.server_address[1] if self._server else self.port

    @property
    def emergency_stopped(self) -> bool:
        try:
            return self._emergency_stopped or agent_decisions.is_emergency_stopped()
        except Exception:
            return True

    def rotate_hermes_token(self, token: str | None = None) -> str:
        token = token or secrets.token_urlsafe(32)
        if not isinstance(token, str) or len(token) < 16:
            raise ValueError("Hermes token must be a high-entropy token")
        with self._token_lock:
            self._revoked_hermes_tokens.add(self._hermes_token)
            self._hermes_token = token
        return token

    def set_emergency_stop(self, capability: str) -> bool:
        with self._token_lock:
            if not secrets.compare_digest(str(capability), self._operator_token):
                return False
            self._emergency_stopped = True
            try:
                agent_decisions.set_emergency_stop("local-operator", "operator-capability")
            except Exception:
                return False
            return True

    def clear_emergency_stop(self, capability: str) -> bool:
        with self._token_lock:
            if not secrets.compare_digest(str(capability), self._operator_token):
                return False
            self._emergency_stopped = False
            try:
                agent_decisions.clear_emergency_stop("local-operator", "operator-capability")
            except Exception:
                return False
            return True

    def _is_hermes_token(self, token: str) -> bool:
        with self._token_lock:
            if token in self._revoked_hermes_tokens:
                return False
            return secrets.compare_digest(token, self._hermes_token)

    def _is_operator_token(self, token: str) -> bool:
        with self._token_lock:
            return secrets.compare_digest(token, self._operator_token)

    def start(self) -> None:
        if self._server is not None:
            return
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _format, *args):
                # Never log request headers or query strings: they may contain external text.
                return

            def do_GET(self):
                gateway._dispatch(self, "GET")

            def do_POST(self):
                gateway._dispatch(self, "POST")

            def do_PUT(self):
                gateway._dispatch(self, "PUT")

            def do_DELETE(self):
                gateway._dispatch(self, "DELETE")

        try:
            self._server = ThreadingHTTPServer((self.host, self.port), Handler)
            self._server.daemon_threads = True
            self._thread = threading.Thread(target=self._server.serve_forever,
                                            name="claudemanager-agent-gateway", daemon=True)
            self._thread.start()
        except OSError:
            self._server = None
            self._thread = None
            raise

    def stop(self) -> None:
        server, thread = self._server, self._thread
        self._server = None
        self._thread = None
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2)

    def _dispatch(self, handler: BaseHTTPRequestHandler, method: str) -> None:
        if not self._connection_slots.acquire(blocking=False):
            self._send(handler, 429, {"error": "connection_limit"})
            return
        try:
            path = urlsplit(handler.path)
            query = parse_qs(path.query, keep_blank_values=True)
            if any(key.lower() in {"token", "access_token", "authorization"} for key in query):
                self._send(handler, 400, {"error": "credentials_must_use_authorization_header"})
                return
            token = self._bearer(handler)
            sensitive = path.path in {
                "/v1/proposals/approve", "/v1/proposals/reject", "/v1/execute",
                "/v1/emergency-stop", "/v1/unlock",
            }
            is_hermes = token is not None and self._is_hermes_token(token)
            is_operator = token is not None and self._is_operator_token(token)
            if not (is_hermes or is_operator):
                self._send(handler, 401, {"error": "unauthorized"})
                return
            if sensitive and is_hermes:
                self._send(handler, 403, {"error": "hermes_token_cannot_use_operator_route"})
                return
            if sensitive and not is_operator:
                self._send(handler, 403, {"error": "operator_capability_required"})
                return
            prompt_session_key = self._prompt_session_key(path.path)
            if prompt_session_key is not None and method == "POST":
                # Approval-free lane: Hermes may prompt any managed tab in an
                # allow-listed group ("*" = all), whoever opened it. Emergency stop applies.
                if not is_hermes:
                    self._send(handler, 403, {"error": "hermes_read_token_required"})
                    return
                if self.emergency_stopped:
                    self._send(handler, 503, {"error": "emergency_stop_active"})
                    return
                self._handle_owned_prompt(handler, prompt_session_key)
                return
            if path.path == "/v1/sessions" and method == "POST":
                if not is_hermes:
                    self._send(handler, 403, {"error": "hermes_read_token_required"})
                    return
                if self.emergency_stopped:
                    self._send(handler, 503, {"error": "emergency_stop_active"})
                    return
                self._handle_session_create(handler)
                return
            if path.path == "/v1/work-items/link" and method == "POST":
                if not is_hermes:
                    self._send(handler, 403, {"error": "hermes_read_token_required"})
                    return
                if self.emergency_stopped:
                    self._send(handler, 503, {"error": "emergency_stop_active"})
                    return
                self._handle_link_work_item(handler)
                return
            if path.path == "/v1/work-items" and method == "POST":
                if not is_hermes:
                    self._send(handler, 403, {"error": "hermes_read_token_required"})
                    return
                if self.emergency_stopped:
                    self._send(handler, 503, {"error": "emergency_stop_active"})
                    return
                self._handle_create_work_item(handler)
                return
            if path.path == "/v1/work-items/state" and method == "POST":
                if not is_hermes:
                    self._send(handler, 403, {"error": "hermes_read_token_required"})
                    return
                if self.emergency_stopped:
                    self._send(handler, 503, {"error": "emergency_stop_active"})
                    return
                self._handle_set_work_item_state(handler)
                return
            if path.path == "/v1/proposals" and method == "POST":
                if not is_hermes:
                    self._send(handler, 403, {"error": "hermes_read_token_required"})
                    return
                if self.emergency_stopped:
                    self._send(handler, 503, {"error": "emergency_stop_active"})
                    return
                self._handle_proposal(handler)
                return
            if path.path == "/v1/proposals/pending" and method == "GET":
                if not is_hermes:
                    self._send(handler, 403, {"error": "hermes_read_token_required"})
                    return
                self._send(handler, 200, {"proposals": [
                    self._redact_decision(item)
                    for item in agent_decisions.list_pending_decisions()
                ]})
                return
            if path.path.startswith("/v1/replans/") and method == "GET":
                if not is_hermes:
                    self._send(handler, 403, {"error": "hermes_read_token_required"})
                    return
                decision_id = path.path.split("/", 3)[-1]
                self._handle_replan(handler, decision_id)
                return
            if method == "DELETE" and path.path.startswith("/v1/sessions/"):
                self._send(handler, 403, {"error": "session_delete_disabled_by_policy"})
                return
            if method != "GET":
                self._send(handler, 405, {"error": "method_not_allowed"})
                return
            if not is_hermes:
                self._send(handler, 403, {"error": "hermes_read_token_required"})
                return
            if len(handler.path) > self.max_query_chars + len(path.path) + 1:
                self._send(handler, 413, {"error": "query_limit"})
                return
            result = self._read_route(path.path, query)
            if result is None:
                self._send(handler, 404, {"error": "not_found"})
            else:
                status, body = result
                self._send(handler, status, body)
        finally:
            self._connection_slots.release()

    @staticmethod
    def _prompt_session_key(path: str) -> str | None:
        prefix = "/v1/sessions/"
        suffix = "/prompt"
        if not path.startswith(prefix) or not path.endswith(suffix):
            return None
        key = path[len(prefix):-len(suffix)]
        return key or None

    @contextlib.contextmanager
    def _execution_lock(self, request_id: str):
        """Serialize concurrent requests sharing one request_id, without leaking
        one RLock per distinct request_id forever (the previous behaviour).

        The dict entry is refcounted under _execution_locks_guard: a thread
        registers its use (increments refcount) *before* it can block on the
        actual RLock, and only decrements/evicts after it is fully done with the
        entry (lock released). That refcount -- not whether the RLock happens to
        be acquired at this instant -- is what "held" means here, so an entry can
        never be evicted out from under a thread still using it, and a
        request_id reused later (e.g. a dispatch retry's deterministic id) just
        creates a fresh entry.  Call sites are unchanged: still `with
        self._execution_lock(request_id):`.
        """
        with self._execution_locks_guard:
            entry = self._execution_locks.get(request_id)
            if entry is None:
                entry = {"lock": threading.RLock(), "refcount": 0}
                self._execution_locks[request_id] = entry
            entry["refcount"] += 1
        try:
            with entry["lock"]:
                yield
        finally:
            with self._execution_locks_guard:
                entry["refcount"] -= 1
                if entry["refcount"] == 0 and self._execution_locks.get(request_id) is entry:
                    del self._execution_locks[request_id]

    @staticmethod
    def _safe_configured_path(raw_path: str) -> Path:
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError("configured group path is missing")
        if any(marker in raw_path for marker in ("%", "$", "..")):
            raise ValueError("configured group path contains expansion or traversal")
        if raw_path.startswith(("\\\\", "//", "\\\\.\\", "\\\\?\\")):
            raise ValueError("UNC/device paths are denied")
        if ":" in raw_path[2:]:
            raise ValueError("alternate data streams are denied")
        candidate = Path(raw_path)
        if candidate.is_symlink():
            raise ValueError("reparse/symlink group paths are denied")
        try:
            resolved = candidate.resolve(strict=True)
            if not resolved.is_dir():
                raise ValueError("configured group path is not a directory")
            # Windows reparse-point attribute; harmlessly absent on other platforms.
            if getattr(resolved.stat(), "st_file_attributes", 0) & 0x400:
                raise ValueError("reparse-point group paths are denied")
            return resolved
        except OSError as exc:
            raise ValueError("configured group path cannot be verified") from exc

    def _handle_session_create(self, handler: BaseHTTPRequestHandler) -> None:
        """`open_session` is automatic: no proposal, no approval, no decision at all.

        Only the configured-group check and the emergency stop still gate it. The
        action is journaled via ``record_automatic_action`` (audit, not authorization)
        and made idempotent per ``request_id`` so a replay or a concurrent duplicate
        never opens a second tab.
        """
        payload = self._read_json_body(handler)
        if payload is None:
            return
        required = {"request_id", "group_id"}
        if set(payload) != required or not all(isinstance(payload[key], str) for key in required):
            self._send(handler, 400, {"error": "session_creation_contract"})
            return
        group_id = payload["group_id"]
        if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", group_id)
                or not payload["request_id"]):
            self._send(handler, 400, {"error": "invalid_group_id"})
            return
        group = self.configured_groups.get(group_id)
        if not group:
            self._send(handler, 403, {"error": "group_id_not_configured"})
            return
        try:
            # Keyed by request_id (not decision_id — there is no decision), so two
            # concurrent identical requests serialize here before either touches
            # the PTY manager or the journal.
            with self._execution_lock(payload["request_id"]):
                existing = agent_decisions.find_automatic_action(payload["request_id"])
                if existing is not None:
                    # find_automatic_action matches on request_id alone (Task 4 adds a
                    # second automatic route, link_work_item, sharing the same journal
                    # helper) — guard against a reused request_id replaying the wrong
                    # action's result instead of this route's own.
                    if existing.get("action_type") != ACTION_OPEN_SESSION:
                        raise ConflictError("request_id is already bound to a different automatic action")
                    self._send(handler, 201, {"session": existing.get("result")})
                    return
                root = self._safe_configured_path(group["path"])
                session = self.pty_manager.create_session(
                    group["name"], str(root), terminal_type="claude")
                public = {
                    "session_key": session.session_key,
                    "group_id": group_id,
                    "group_name": group["name"],
                    "terminal_type": "claude",
                    "state": "DISPATCHED",
                }
                # The tab exists before the journal write can name its session_key, so
                # a failed write (emergency stop flipped, audit storage error) would
                # leave an unjournaled tab AND let a replay open a second one. Undo the
                # creation instead: either the action is recorded or it did not happen.
                try:
                    agent_decisions.record_automatic_action(
                        ACTION_OPEN_SESSION, payload["request_id"], public)
                except Exception:
                    try:
                        self.pty_manager.close_session(session.id)
                    except Exception:
                        pass
                    raise
                self._send(handler, 201, {"session": public})
        except AuthorizationError:
            # Emergency stop flipped between the route-level check and this write.
            self._send(handler, 503, {"error": "emergency_stop_active"})
        except ConflictError as exc:
            self._send(handler, 409, {"error": str(exc)})
        except ValueError as exc:
            self._send(handler, 400, {"error": str(exc)})
        except Exception:
            self._send(handler, 503, {"error": "session_creation_unavailable"})

    def _handle_owned_prompt(self, handler: BaseHTTPRequestHandler, session_key: str) -> None:
        """``send_owned_prompt`` is automatic: no proposal, no approval.

        Gates, in order: identifier shape, the tab exists, its group is in
        ``auto_prompt_groups`` ("*" = every group; empty = lane closed). Who opened
        the tab is not checked (Caio, 2026-11-24). The PtyManager still refuses
        PowerShell tabs. Idempotent per ``request_id`` like the other
        automatic routes. The journal write runs
        after the PTY write, so a journal failure is reported as 503 with
        ``written: true`` and the caller must not retry with a new request_id.
        """
        payload = self._read_json_body(handler)
        if payload is None:
            return
        required = {"request_id", "text"}
        if set(payload) != required or not all(isinstance(payload[key], str) for key in required):
            self._send(handler, 400, {"error": "owned_prompt_contract"})
            return
        request_id, text = payload["request_id"], payload["text"]
        identifier = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
        if not identifier.fullmatch(request_id) or not identifier.fullmatch(session_key):
            self._send(handler, 400, {"error": "invalid_identifier"})
            return
        if not text.strip():
            self._send(handler, 400, {"error": "empty_prompt"})
            return
        try:
            with self._execution_lock(request_id):
                existing = agent_decisions.find_automatic_action(request_id)
                if existing is not None:
                    if existing.get("action_type") != ACTION_SEND_OWNED_PROMPT:
                        raise ConflictError("request_id is already bound to a different automatic action")
                    self._send(handler, 201, {"prompt": existing.get("result")})
                    return
                session = self.pty_manager.find_by_session_key(session_key)
                if session is None:
                    self._send(handler, 404, {"error": "session_not_found"})
                    return
                # Opt-in, closed by default: auto_prompt_groups lists the groups
                # Hermes may prompt; "*" opens every group. Ownership is not checked.
                if ("*" not in self.auto_prompt_groups
                        and getattr(session, "group_name", None) not in self.auto_prompt_groups):
                    self._send(handler, 403, {"error": "group_not_enabled_for_auto_prompt"})
                    return
                try:
                    try:
                        # Text first, Enter as its own write (_nudge_submit): see
                        # PtyManager.send_owned_prompt. TypeError = a pty_manager
                        # loaded before `submit` existed (soft reload, no restart).
                        written = self.pty_manager.send_owned_prompt(session_key, text, submit=False)
                    except TypeError:
                        written = self.pty_manager.send_owned_prompt(session_key, text)
                except InputProtocolError as exc:
                    self._send(handler, 400, {"error": f"input_protocol: {exc}"})
                    return
                if written:
                    self._nudge_submit(session_key)
                public = {
                    "session_key": session_key,
                    "state": "SENT" if written else "UNKNOWN",
                    "provider_processed": False,
                    "prompt_length": len(text),
                }
                try:
                    agent_decisions.record_automatic_action(
                        ACTION_SEND_OWNED_PROMPT, request_id, public)
                except Exception:
                    self._send(handler, 503, {"error": "prompt_journal_unavailable", "written": written})
                    return
                self._send(handler, 201 if written else 502, {"prompt": public})
        except ConflictError as exc:
            self._send(handler, 409, {"error": str(exc)})
        except PermissionError as exc:
            self._send(handler, 403, {"error": str(exc)})
        except Exception:
            self._send(handler, 503, {"error": "owned_prompt_unavailable"})

    SUBMIT_NUDGE_DELAY_S = 0.4

    def _nudge_submit(self, session_key: str) -> None:
        """The Enter that submits the prompt, as its own write after a pause.

        The text goes without its \\r (submit=False): in one chunk the Claude TUI
        reads it as a paste, and a long prompt starting with "/" had the \\r stripped
        as an "invisible character" and waited for a manual Enter, even with this
        Enter following (0 of 7 /pr-review and /dev-workflow prompts submitted on
        2026-11-26; text then a separate Enter: 2 of 2). On an empty composer an
        Enter does nothing. Lives here, not in pty_manager, so it ships by soft reload.
        """
        time.sleep(self.SUBMIT_NUDGE_DELAY_S)
        session = self.pty_manager.find_by_session_key(session_key)
        write = getattr(session, "write", None)
        if write is None:
            return
        registry = getattr(self.pty_manager, "registry", None)
        lock = registry.lock_for(session_key) if registry is not None else contextlib.nullcontext()
        try:
            with lock:
                write("\r")
        except Exception:
            pass

    def _handle_link_work_item(self, handler: BaseHTTPRequestHandler) -> None:
        """``link_work_item`` is automatic: no proposal, no approval.

        Order matters and deliberately differs from ``_handle_session_create``:
        here ``work_items.link`` runs BEFORE the journal write, not after. That
        route creates a scarce resource (a PTY tab) it must undo if the journal
        write fails, or a retry opens a second one. ``work_items.link`` is
        idempotent -- relinking the same session to the same Work Item just
        bumps ``ts`` -- so a retry after a journal failure repeats a harmless
        write instead of needing an undo.
        """
        payload = self._read_json_body(handler)
        if payload is None:
            return
        required = {"request_id", "session_key", "work_item_id"}
        if set(payload) != required or not all(isinstance(payload[key], str) for key in required):
            self._send(handler, 400, {"error": "link_work_item_contract"})
            return
        request_id = payload["request_id"]
        session_key = payload["session_key"]
        work_item_id = payload["work_item_id"]
        identifier = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
        if not all(identifier.fullmatch(value) for value in (request_id, session_key, work_item_id)):
            self._send(handler, 400, {"error": "invalid_identifier"})
            return
        try:
            with self._execution_lock(request_id):
                existing = agent_decisions.find_automatic_action(request_id)
                if existing is not None:
                    if existing.get("action_type") != ACTION_LINK_WORK_ITEM:
                        raise ConflictError("request_id is already bound to a different automatic action")
                    self._send(handler, 201, {"link": existing.get("result")})
                    return
                session = self.pty_manager.find_by_session_key(session_key)
                if session is None:
                    self._send(handler, 404, {"error": "session_not_found"})
                    return
                try:
                    store = self.work_item_store.load_store()
                except Exception:
                    self._send(handler, 503, {"error": "work_items_unavailable"})
                    return
                items = store.get("items", []) if isinstance(store, dict) else []
                if not any(isinstance(item, dict) and item.get("id") == work_item_id for item in items):
                    self._send(handler, 404, {"error": "work_item_not_found"})
                    return
                # Mirrors app.js sessionLinkKeyOf exactly: a claude tab's durable
                # work-item key is its claude_session_id (falling back to
                # session_key only if the provider id isn't known yet); other
                # providers key by session_key itself. Writing under the wrong
                # key would create a second link the frontend never reads.
                terminal_type = getattr(session, "terminal_type", None)
                if terminal_type == "powershell":
                    link_key = None
                elif terminal_type == "claude":
                    link_key = getattr(session, "claude_session_id", None) or session_key
                else:
                    link_key = (session_key or getattr(session, "agent_session_id", None)
                                or getattr(session, "claude_session_id", None))
                if not link_key:
                    self._send(handler, 400, {"error": "session_not_linkable"})
                    return
                public = {"session_key": session_key, "work_item_id": work_item_id, "link_key": link_key}
                try:
                    self.work_item_store.link(
                        link_key, work_item_id,
                        group_name=getattr(session, "group_name", None),
                        path=getattr(session, "path", None))
                except Exception:
                    self._send(handler, 503, {"error": "link_unavailable"})
                    return
                try:
                    agent_decisions.record_automatic_action(ACTION_LINK_WORK_ITEM, request_id, public)
                except AuthorizationError:
                    # Emergency stop flipped between the route-level check and this
                    # write. The link above already happened; unlinking it back out
                    # risks clobbering a pre-existing, unrelated link for the same
                    # key (work_items.unlink removes the whole entry, it does not
                    # restore a prior value) -- narrower and safer to leave the link
                    # in place and simply not journal it than to "undo" it.
                    self._send(handler, 503, {"error": "emergency_stop_active"})
                    return
                except Exception:
                    self._send(handler, 503, {"error": "link_persistence_unavailable"})
                    return
                self._send(handler, 201, {"link": public})
        except ConflictError as exc:
            self._send(handler, 409, {"error": str(exc)})
        except Exception:
            self._send(handler, 503, {"error": "link_unavailable"})

    def _handle_create_work_item(self, handler: BaseHTTPRequestHandler) -> None:
        """``create_work_item`` is automatic: a manual task in the sidebar, like
        the tab-side ``create_task``. An open item with the same title is returned
        instead of a twin (``work_items.new_item_once``), so a PR that changes
        again reuses its review task. Idempotent per ``request_id``.
        """
        payload = self._read_json_body(handler)
        if payload is None:
            return
        if not {"request_id", "title"} <= set(payload) <= {"request_id", "title", "description"}:
            self._send(handler, 400, {"error": "create_work_item_contract"})
            return
        request_id, title = payload.get("request_id"), payload.get("title")
        description = payload.get("description")
        identifier = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
        if not isinstance(request_id, str) or not identifier.fullmatch(request_id):
            self._send(handler, 400, {"error": "invalid_identifier"})
            return
        if not isinstance(title, str) or not title.strip() or len(title) > 200:
            self._send(handler, 400, {"error": "invalid_title"})
            return
        if description is not None and (not isinstance(description, str) or len(description) > 4000):
            self._send(handler, 400, {"error": "invalid_description"})
            return
        title = " ".join(title.split())
        try:
            with self._execution_lock(request_id):
                existing = agent_decisions.find_automatic_action(request_id)
                if existing is not None:
                    if existing.get("action_type") != ACTION_CREATE_WORK_ITEM:
                        raise ConflictError("request_id is already bound to a different automatic action")
                    self._send(handler, 201, {"work_item": existing.get("result")})
                    return
                try:
                    item, created = self.work_item_store.new_item_once(
                        "manual", title, description=description, created_by={"kind": "hermes"})
                except Exception:
                    self._send(handler, 503, {"error": "work_items_unavailable"})
                    return
                public = {"work_item_id": item.get("id"), "title": item.get("title"),
                          "workflow_state": item.get("workflow_state") or "active",
                          "created": bool(created)}
                try:
                    agent_decisions.record_automatic_action(ACTION_CREATE_WORK_ITEM, request_id, public)
                except AuthorizationError:
                    self._send(handler, 503, {"error": "emergency_stop_active"})
                    return
                except Exception:
                    self._send(handler, 503, {"error": "create_work_item_journal_unavailable"})
                    return
                self._send(handler, 201, {"work_item": public})
        except ConflictError as exc:
            self._send(handler, 409, {"error": str(exc)})
        except Exception:
            self._send(handler, 503, {"error": "create_work_item_unavailable"})

    def _handle_set_work_item_state(self, handler: BaseHTTPRequestHandler) -> None:
        """``set_work_item_state`` is automatic: active, waiting (aguardando) or done.

        Same transitions as the sidebar buttons (``work_items.set_waiting``,
        ``complete_item``, ``reopen_item``): a parked item's tabs stay alive and the
        frontend moves them in or out of the tab bar on its next work-item
        refresh; a completed item's tabs are closed by the frontend on that same
        refresh (web/js/app.js, as when the button is clicked). `done` on a done
        item is a no-op; `active` on a done item reopens it; `waiting` on a done
        item is refused. `work_item_id` is the wi_ id or a short number ("CM-4",
        "4"; numbers are stored and never reused), resolved here and journaled as the
        id. Idempotent per ``request_id``.
        """
        payload = self._read_json_body(handler)
        if payload is None:
            return
        required = {"request_id", "work_item_id", "state"}
        if set(payload) != required or not all(isinstance(payload[key], str) for key in required):
            self._send(handler, 400, {"error": "work_item_state_contract"})
            return
        request_id, work_item_id, state = payload["request_id"], payload["work_item_id"], payload["state"]
        identifier = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
        if not identifier.fullmatch(request_id) or not identifier.fullmatch(work_item_id):
            self._send(handler, 400, {"error": "invalid_identifier"})
            return
        if state not in ("active", "waiting", "done"):
            self._send(handler, 400, {"error": "invalid_state"})
            return
        try:
            with self._execution_lock(request_id):
                existing = agent_decisions.find_automatic_action(request_id)
                if existing is not None:
                    if existing.get("action_type") != ACTION_SET_WORK_ITEM_STATE:
                        raise ConflictError("request_id is already bound to a different automatic action")
                    self._send(handler, 201, {"work_item": existing.get("result")})
                    return
                try:
                    store = self.work_item_store.load_store()
                except Exception:
                    self._send(handler, 503, {"error": "work_items_unavailable"})
                    return
                items = store.get("items", []) if isinstance(store, dict) else []
                item = resolve_ref(items, work_item_id)
                if item is None:
                    self._send(handler, 404, {"error": "work_item_not_found"})
                    return
                work_item_id = item["id"]
                if item.get("done") and state == "waiting":
                    self._send(handler, 409, {"error": "work_item_done"})
                    return
                try:
                    if state == "done":
                        if not item.get("done"):
                            self.work_item_store.complete_item(work_item_id)
                        workflow_state = "done"
                    elif item.get("done"):
                        updated = self.work_item_store.reopen_item(work_item_id)
                        workflow_state = (updated or {}).get("workflow_state", "active")
                    else:
                        updated = self.work_item_store.set_waiting(work_item_id, state == "waiting")
                        workflow_state = (updated or {}).get("workflow_state", state)
                except Exception:
                    self._send(handler, 503, {"error": "work_item_state_unavailable"})
                    return
                public = {"work_item_id": work_item_id, "title": item.get("title"),
                          "workflow_state": workflow_state}
                try:
                    number = task_numbers(self.work_item_store.load_store().get("items", [])).get(work_item_id)
                except Exception:
                    number = None
                if number is not None:
                    public["number"], public["ref"] = number, ref_label(number)
                try:
                    agent_decisions.record_automatic_action(ACTION_SET_WORK_ITEM_STATE, request_id, public)
                except AuthorizationError:
                    self._send(handler, 503, {"error": "emergency_stop_active"})
                    return
                except Exception:
                    self._send(handler, 503, {"error": "work_item_state_journal_unavailable"})
                    return
                self._send(handler, 201, {"work_item": public})
        except ConflictError as exc:
            self._send(handler, 409, {"error": str(exc)})
        except Exception:
            self._send(handler, 503, {"error": "work_item_state_unavailable"})

    @staticmethod
    def _bearer(handler: BaseHTTPRequestHandler) -> str | None:
        value = handler.headers.get("Authorization")
        if not value or not value.startswith("Bearer "):
            return None
        token = value[7:].strip()
        return token or None

    def _read_route(self, path: str, query: dict[str, list[str]]) -> tuple[int, dict] | None:
        if path == "/v1/health":
            return 200, {
                "ok": True,
                "version": "v1",
                "status": "stopped" if self.emergency_stopped else "running",
                "model_requirement": "gpt-5.6-luna",
                "read_only": not self.auto_prompt_groups,
                "auto_prompt_groups": sorted(self.auto_prompt_groups),
            }
        if path == "/v1/sessions":
            return 200, {"sessions": self._sessions()}
        if path == "/v1/events":
            return self._handle_events(query)
        prefix = "/v1/proposals/"
        if path.startswith(prefix):
            decision_id = path[len(prefix):]
            if not decision_id or "/" in decision_id:
                return 404, {"error": "decision_not_found"}
            decision = agent_decisions.get_decision(decision_id)
            if decision is None:
                return 404, {"error": "decision_not_found"}
            return 200, {"decision": self._redact_decision(decision)}
        if path == "/v1/work-items":
            # Open items only unless ?all=1: done items made this answer ~100k chars.
            include_done = (query.get("all") or ["0"])[0] in {"1", "true"}
            return 200, {"items": self._work_items(include_done)}
        if path.startswith("/v1/sessions/") and path.endswith("/last-answer"):
            key = path[len("/v1/sessions/"):-len("/last-answer")]
            return self._last_answer(key)
        if path == "/v1/jira/mine":
            mine = getattr(self.jira_adapter, "list_my_open_issues", None)
            if mine is None:
                return 503, {"error": "source_unavailable"}
            try:
                return 200, {"results": mine(50)}
            except Exception:
                return 503, {"error": "source_unavailable"}
        if path == "/v1/work-overview":
            try:
                return 200, self.work_item_store.work_overview(2)
            except Exception:
                return 503, {"error": "work_overview_unavailable"}
        if path == "/v1/agent-sources":
            try:
                return 200, self.source_poller.poll(self.jira_adapter, self.teams_adapter)
            except Exception:
                return 503, {"error": "source_poll_unavailable"}
        if path in {"/v1/jira/search", "/v1/teams/search"}:
            value = (query.get("q") or [""])[0]
            if not value or len(value) > self.max_query_chars:
                return 413 if len(value) > self.max_query_chars else 400, {"error": "invalid_query"}
            try:
                if path == "/v1/jira/search":
                    return 200, {"results": self.jira_adapter.search_issues(value, 25)}
                return 200, {"results": self.teams_adapter.search_messages(value, 25)}
            except Exception:
                return 503, {"error": "source_unavailable"}
        return None

    @staticmethod
    def _redact_decision(decision: dict) -> dict:
        redacted = json.loads(json.dumps(decision, ensure_ascii=False))
        proposal = redacted.get("proposal") or {}
        action = proposal.get("action") or {}
        parameters = action.get("parameters")
        if isinstance(parameters, dict) and "text" in parameters:
            parameters["text"] = "[REDACTED]"
        return redacted

    def _read_json_body(self, handler: BaseHTTPRequestHandler) -> dict | None:
        try:
            length = int(handler.headers.get("Content-Length", "0"))
        except ValueError:
            self._send(handler, 400, {"error": "invalid_content_length"})
            return None
        if length <= 0 or length > self.max_body_bytes:
            self._send(handler, 413, {"error": "body_limit"})
            return None
        try:
            payload = json.loads(handler.rfile.read(length).decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            self._send(handler, 400, {"error": "invalid_json"})
            return None
        if not isinstance(payload, dict):
            self._send(handler, 400, {"error": "body_must_be_object"})
            return None
        return payload

    def _handle_proposal(self, handler: BaseHTTPRequestHandler) -> None:
        payload = self._read_json_body(handler)
        if payload is None:
            return
        risk = payload.get("risk") or {}
        if risk.get("level") in {"high", "critical"}:
            self._send(handler, 403, {"error": "high_risk_action_requires_explicit_policy_path"})
            return
        try:
            decision = agent_decisions.create_proposal(payload)
            self._send(handler, 201, {"proposal": self._redact_decision(decision)})
        except agent_decisions.AuthorizationError as exc:
            self._send(handler, 403, {"error": str(exc)})
        except agent_decisions.ConflictError as exc:
            self._send(handler, 409, {"error": str(exc)})
        except ValueError as exc:
            self._send(handler, 400, {"error": str(exc)})
        except Exception:
            self._send(handler, 503, {"error": "proposal_persistence_unavailable"})

    def _handle_replan(self, handler: BaseHTTPRequestHandler, decision_id: str) -> None:
        decision = agent_decisions.get_decision(decision_id)
        if decision is None:
            self._send(handler, 404, {"error": "decision_not_found"})
            return
        feedback = decision.get("feedback") or []
        if not feedback:
            self._send(handler, 404, {"error": "replan_not_requested"})
            return
        self._send(handler, 200, {"replan": {
            "decision_id": decision["decision_id"],
            "parent_decision_id": decision["parent_decision_id"],
            "proposal": self._redact_decision(decision)["proposal"],
            "feedback": feedback[-1],
            "replan_request_id": decision.get("replan_request_id"),
            "attempt": decision.get("attempt", 0),
            "status": decision.get("status"),
        }})

    def _handle_events(self, query: dict[str, list[str]]) -> tuple[int, dict]:
        """``GET /v1/events?since=<unix ts>`` -- the reconciliation view of what
        the webhook publisher (``terminal/hermes_events.HermesEventsPublisher``)
        would have sent. Not a second event queue: reads the same append-only
        hook-event log via ``work_items.read_events`` and runs every record
        through ``hermes_events.normalize_event``, the identical pure mapping
        the publisher uses, so the two paths can never disagree on what counts
        as a wake-up.

        Only the three publishable types are returned (``normalize_event``
        returning ``None`` means logged-only -- already on disk via
        ``work_items``, nothing to reconcile). Mixing that raw hook noise into
        this response would make a future reconciliation job double-count
        events the publisher never would have sent in the first place.

        Not gated by the emergency stop: every other GET route
        (``/v1/sessions``, ``/v1/work-items``, ``/v1/work-overview``, ...)
        stays readable while stopped too. The stop is a kill-switch for
        autonomous WRITES (``/v1/sessions`` POST, ``/v1/work-items/link``
        POST, and the always-403 prompt route), not for reading already-logged,
        side-effect-free metadata.

        ``since`` is a float unix timestamp, matching ``work_items.read_events``.
        A missing ``since`` defaults to ``EVENTS_DEFAULT_WINDOW_S`` seconds
        before now rather than an unbounded replay. A malformed ``since`` is a
        400, not a silent fallback.

        The response is capped at ``EVENTS_MAX_RECORDS`` publishable events
        (well under ``max_response_bytes`` -- the live log already holds 41k+
        raw records) and always carries ``next_since`` plus ``truncated`` so a
        caller pages instead of assuming one call drains the log. When a page
        is NOT truncated, ``next_since`` is the query time captured before the
        read (or the newest record actually scanned, if that is later) --
        never just the last event returned -- so a window with zero
        publishable events (e.g. only PreToolUse/PostToolUse activity) still
        advances instead of being re-read forever. A truncated page instead
        anchors ``next_since`` to its last returned event's timestamp so the
        caller resumes exactly where the cap cut off; per work_items' own
        cursor-resume note, several records can share one float `ts`, so a
        caller must dedup by `event_id` across pages -- the same guarantee the
        publisher's cursor already relies on.
        """
        raw_since = (query.get("since") or [None])[0]
        query_ts = time.time()
        if raw_since is None:
            since = query_ts - EVENTS_DEFAULT_WINDOW_S
        else:
            try:
                since = float(raw_since)
            except (TypeError, ValueError):
                return 400, {"error": "invalid_since"}
            if since != since or since in (float("inf"), float("-inf")) or since < 0:
                return 400, {"error": "invalid_since"}

        # Widen the read slightly for disambiguation context only (mirrors the
        # publisher's own OVERLAP_WINDOW_S use): a Notification landing right at
        # the `since` boundary needs its preceding same-session raw event to
        # tell permission_requested apart from a logged-only status_changed.
        # Never surfaced itself -- filtered back out by the `ts < since` check.
        lookback = max(0.0, since - hermes_events.OVERLAP_WINDOW_S)
        try:
            records = self.work_item_store.read_events(since=lookback)
        except Exception:
            return 503, {"error": "events_unavailable"}
        try:
            session_links = self.work_item_store.load_store().get("session_links", {})
        except Exception:
            session_links = {}

        prev_event_by_session: dict[str, str] = {}
        scanned_max_ts = since
        normalized_events: list[tuple[float, dict]] = []
        for rec in records:  # work_items.read_events returns ts-ascending
            ts = rec.get("ts")
            if not isinstance(ts, (int, float)):
                continue
            session_key = rec.get("session_key")
            prev_event = prev_event_by_session.get(session_key) if session_key else None
            try:
                normalized = hermes_events.normalize_event(rec, prev_event)
            except Exception:
                normalized = None
            # Update ordering context for every in-window-or-lookback record,
            # even one that turns out logged-only, or the next record for this
            # session would be disambiguated against a stale prev_event.
            if session_key:
                prev_event_by_session[session_key] = rec.get("event")
            if ts < since:
                continue  # context-only: seeded prev_event above, never surfaced
            if ts > scanned_max_ts:
                scanned_max_ts = ts
            if normalized is None:
                continue
            normalized["work_item_id"] = resolve_work_item_id(
                session_links, session_key, rec.get("claude_session_id"))
            normalized_events.append((float(ts), normalized))

        normalized_events.sort(key=lambda pair: pair[0])
        truncated = len(normalized_events) > EVENTS_MAX_RECORDS
        page = normalized_events[:EVENTS_MAX_RECORDS]
        next_since = page[-1][0] if truncated else max(scanned_max_ts, query_ts)
        return 200, {
            "events": [item for _, item in page],
            "next_since": next_since,
            "truncated": truncated,
            "cap": EVENTS_MAX_RECORDS,
        }

    def _sessions(self) -> list[dict]:
        try:
            sessions = self.pty_manager.get_all_sessions()
        except Exception:
            return []
        try:
            store = self.work_item_store.load_store()
        except Exception:
            store = {}
        links = store.get("session_links", {}) if isinstance(store, dict) else {}
        items = {it.get("id"): it for it in (store.get("items", []) if isinstance(store, dict) else [])
                 if isinstance(it, dict)}

        def task_of(item):
            # Same key order as app.js sessionLinkKeyOf: provider id first, then session_key.
            for key in (item.get("claude_session_id"), item.get("agent_session_id"), item.get("session_key")):
                entry = links.get(key) if key else None
                if isinstance(entry, dict) and entry.get("wi_id") in items:
                    wi = items[entry["wi_id"]]
                    # The tab has no state of its own: it follows its task.
                    state = "done" if wi.get("done") else (wi.get("workflow_state") or "active")
                    return wi.get("id"), state, wi.get("title")
            return None, None, None

        out = []
        for item in sessions:
            if not item.get("session_key"):
                continue
            wi_id, wi_state, wi_title = task_of(item)
            out.append({
                "session_key": item.get("session_key"),
                "group_name": item.get("group_name"),
                "terminal_type": item.get("terminal_type"),
                "is_alive": bool(item.get("is_alive")),
                "state": item.get("state"),
                "state_ts": item.get("state_ts"),
                # "alive" = the mod said hello: claude booted and takes input. A
                # prompt sent before that (a tab opened seconds ago) can be lost.
                "mod_state": item.get("mod_state"),
                "work_item_id": wi_id,
                "work_item_title": wi_title,
                "workflow_state": wi_state,
            })
        return out

    def _last_answer(self, session_key: str) -> tuple[int, dict]:
        """The tab's last assistant text, read from its Claude Code transcript.

        The kanban card only says a tab finished; this is how Hermes reads what it
        said without a mod change. Text blocks only (no tool calls), main loop only
        (no subagent sidechains), capped at 6000 chars from the end.
        """
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", session_key or ""):
            return 400, {"error": "invalid_identifier"}
        session = self.pty_manager.find_by_session_key(session_key)
        if session is None:
            return 404, {"error": "session_not_found"}
        if getattr(session, "terminal_type", None) != "claude":
            return 400, {"error": "not_a_claude_tab"}
        csid = getattr(session, "claude_session_id", None)
        if not csid or not re.fullmatch(r"[A-Za-z0-9-]{8,64}", csid):
            return 404, {"error": "transcript_not_found"}
        root = Path(getattr(self, "transcripts_root", None) or (Path.home() / ".claude" / "projects"))
        try:
            matches = sorted(root.glob(f"*/{csid}.jsonl"), key=lambda p: p.stat().st_mtime)
        except OSError:
            matches = []
        if not matches:
            return 404, {"error": "transcript_not_found"}
        try:
            with open(matches[-1], "rb") as handle:
                handle.seek(0, 2)
                size = handle.tell()
                handle.seek(max(0, size - 4 * 1024 * 1024))
                lines = handle.read().decode("utf-8", errors="replace").splitlines()
        except OSError:
            return 503, {"error": "transcript_unreadable"}
        entries = []
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and not entry.get("isSidechain"):
                entries.append(entry)
        prompts = self._recent_prompts(entries, session_key)
        for entry in reversed(entries):
            if entry.get("type") != "assistant":
                continue
            content = (entry.get("message") or {}).get("content")
            if not isinstance(content, list):
                continue
            text = "\n".join(block.get("text", "") for block in content
                             if isinstance(block, dict) and block.get("type") == "text").strip()
            if text:
                return 200, {"session_key": session_key, "ts": entry.get("timestamp"),
                             "answer": text[-6000:], "truncated": len(text) > 6000,
                             "prompts": prompts}
        if prompts:
            return 200, {"session_key": session_key, "ts": None, "answer": "",
                         "truncated": False, "prompts": prompts}
        return 404, {"error": "no_answer_yet"}

    PROMPTS_MAX = 5
    PROMPT_TEXT_MAX = 1500
    # A transcript prompt this close after a send_owned_prompt journal entry is
    # Hermes's own write; anything else typed in the tab is Caio's.
    OWNED_PROMPT_WINDOW_S = (-3.0, 45.0)

    @staticmethod
    def _prompt_text(entry: dict) -> str | None:
        """The human-typed text of a main-loop user entry, or None for tool
        results, meta/system injections and command output."""
        if entry.get("type") != "user" or entry.get("isMeta"):
            return None
        content = (entry.get("message") or {}).get("content")
        if isinstance(content, list):
            if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
                return None
            content = "\n".join(b.get("text", "") for b in content
                                if isinstance(b, dict) and b.get("type") == "text")
        if not isinstance(content, str):
            return None
        text = content.strip()
        command = re.search(r"<command-name>([^<]*)</command-name>", text)
        if command:
            args = re.search(r"<command-args>([^<]*)</command-args>", text)
            return (command.group(1).strip() + " " + (args.group(1).strip() if args else "")).strip()
        if not text or text.startswith(("<local-command", "<system-reminder>", "<task-notification",
                                        "Caveat:", "[Request interrupted")):
            return None
        return text

    def _owned_prompt_times(self, session_key: str) -> list[float]:
        try:
            events = agent_decisions.read_audit_events()
        except Exception:
            return []
        out = []
        for ev in events:
            payload = ev.get("payload") if isinstance(ev, dict) else None
            if (ev.get("kind") != "automatic_action" or not isinstance(payload, dict)
                    or payload.get("action_type") != ACTION_SEND_OWNED_PROMPT
                    or (payload.get("result") or {}).get("session_key") != session_key):
                continue
            ts = hermes_events._parse_iso(ev.get("ts"))
            if ts is not None:
                out.append(ts)
        return out

    def _recent_prompts(self, entries: list[dict], session_key: str) -> list[dict]:
        """Last user prompts of the tab, oldest first, each tagged by who wrote it:
        `hermes` (send_owned_prompt) or `caio` (typed in the launcher)."""
        found = []
        for entry in reversed(entries):
            text = self._prompt_text(entry)
            if text is None:
                continue
            found.append((entry.get("timestamp"), text))
            if len(found) >= self.PROMPTS_MAX:
                break
        if not found:
            return []
        owned = self._owned_prompt_times(session_key)
        low, high = self.OWNED_PROMPT_WINDOW_S
        out = []
        for ts, text in reversed(found):
            epoch = hermes_events._parse_iso(ts)
            mine = epoch is not None and any(low <= epoch - t <= high for t in owned)
            out.append({"ts": ts, "by": "hermes" if mine else "caio",
                        "text": text[-self.PROMPT_TEXT_MAX:]})
        return out

    def _work_items(self, include_done: bool = False) -> list[dict]:
        try:
            store = self.work_item_store.load_store()
        except Exception:
            return []
        allowed = {
            "id", "source", "external_key", "external_url", "title", "status", "duedate",
            "duedate_has_time", "person", "sort_order", "done", "workflow_state",
            "waiting_since", "woke_at", "woke_by", "created_at", "closed_at", "jira_key",
        }
        numbers = task_numbers([it for it in store.get("items", []) if isinstance(it, dict)])
        out = []
        for item in store.get("items", []):
            if not isinstance(item, dict) or item.get("merged_into"):
                continue
            if item.get("done") and not include_done:
                continue
            view = {key: value for key, value in item.items() if key in allowed}
            if item.get("id") in numbers:
                view["number"], view["ref"] = numbers[item["id"]], ref_label(numbers[item["id"]])
            description = item.get("description")
            if isinstance(description, str) and description:
                view["description"] = description[:300]
            # null = not linked yet, "-" = decided outside any project; always present
            view["project"] = item.get("project")
            out.append(view)
        return out

    def _send(self, handler: BaseHTTPRequestHandler, status: int, body: dict) -> None:
        try:
            encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":"),
                                 allow_nan=False).encode("utf-8")
        except (TypeError, ValueError):
            status, encoded = 503, b'{"error":"response_encoding_failed"}'
        if len(encoded) > self.max_response_bytes:
            status, encoded = 503, b'{"error":"response_limit"}'
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Content-Length", str(len(encoded)))
        handler.end_headers()
        try:
            handler.wfile.write(encoded)
        except OSError:
            pass
