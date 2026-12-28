"""
WebSocket server bridging xterm.js <-> pywinpty PTY sessions.
"""

import _overlapped
import asyncio
import json
import secrets
import threading
import time
from urllib.parse import urlsplit
import websockets

from terminal import agent_decisions, recent_closed, work_items
from terminal.input_debug import log_input_boundary, log_output_summary
from terminal.pty_manager import PtyManager
from terminal.push import PUSH_ID, TOPICS, PushHub


# Tabs whose session can say "there is output" (PtySession, SdkSession) are never polled: the
# websocket task sleeps until told (_pty_to_ws). The delays below are for a session that
# cannot, where an idle tab backs off instead of waking this loop every 10 ms.
IDLE_POLL_MIN = 0.01
IDLE_POLL_MAX = 0.05


class Pace:
    """How often a tab's output goes to the page: as it comes (0), or at most every `every`
    seconds, which the page asks for when the tab is off screen or the window is not the one in
    use ("view" message). The first output after a quiet spell always goes at once; what piles
    up after it travels as one message."""

    def __init__(self, session):
        self._session = session
        self._own = hasattr(session, "set_pace")    # a PTY slows its reader down instead
        self._least = getattr(session, "FRAME_S", 0.0)
        self._every = 0.0
        self._hurry = asyncio.Event()

    def set(self, every) -> None:
        every = min(10.0, max(0.0, every)) if isinstance(every, (int, float)) else 0.0
        if self._own:
            self._session.set_pace(every)
        elif every < self._every:
            self._hurry.set()
        self._every = every

    async def rest(self, now: float) -> None:
        wait = self._least if self._own or not self._every else self._every - now % self._every
        if wait <= 0:
            return
        self._hurry.clear()
        try:
            await asyncio.wait_for(self._hurry.wait(), wait)
        except asyncio.TimeoutError:
            pass


class OutputLoop(asyncio.ProactorEventLoop):
    """The proactor loop with a cheap wakeup from other threads. Every PTY output crosses
    from its reader thread to this loop, and the stock call_soon_threadsafe does that by
    writing to a loopback socket the loop reads back (two trips through the TCP stack,
    ~0.5 ms of CPU on a busy machine). Posting an empty completion to the loop's own port is
    one kernel call; the proactor skips completions it did not start."""

    def _write_to_self(self):
        try:
            # 1: not an OVERLAPPED the proactor knows, so it only wakes up (NULL is an error)
            _overlapped.PostQueuedCompletionStatus(self._proactor._iocp, 0, 0, 1)
        except Exception:   # private API: fall back to what asyncio does
            super()._write_to_self()


def idle_poll_delay(empty_reads: int) -> float:
    """Seconds to sleep after `empty_reads` consecutive empty PTY reads."""
    return min(IDLE_POLL_MAX, IDLE_POLL_MIN * 2 ** min(empty_reads, 8))


# How often tabs are checked for what nothing announces: a process that died with its pipe
# still held by a grandchild, a mod whose hello never came.
SWEEP_S = 10.0
# Every this many sweeps, all topics are compared with what the page has: the net under a
# file change Windows did not report.
RECHECK_SWEEPS = 6
# What the page may read over the push socket: answers it already gets through the bridge,
# none of which carries an operator capability. Writes stay on the bridge.
PUSH_READS = frozenset({"get_terminals", "list_work_items", "list_closed_tabs",
                        "get_groups", "get_terminal_type"})
# Window of the "[pty->ws.sum]" trail (terminal/input_debug.py).
OUTPUT_SUMMARY_S = 2.0
# A change is rarely one write (temp file, rename, the tab's own notify): wait this long and
# send the result once.
PUSH_SETTLE_S = 0.005
_CONTROL_PREFIXES = ('{"type":"resize"', '{"type": "resize"', '{"type":"view"', '{"type": "view"')


class WsCapabilityStore:
    """Short-lived, one-use capabilities bound to one managed PTY tab."""

    def __init__(self, ttl_seconds: float = 60.0, allowed_origins: set[str] | None = None):
        self.ttl_seconds = float(ttl_seconds)
        self._allow_loopback_http = allowed_origins is None
        self.allowed_origins = set(
            {"", "null", "file://", "file:///"}
            if allowed_origins is None else allowed_origins
        )
        self._records: dict[str, dict] = {}
        self._lock = threading.RLock()

    def issue(self, session_id: str, ttl_seconds: float | None = None, now: float | None = None) -> str:
        if not isinstance(session_id, str) or not session_id or "/" in session_id:
            raise ValueError("invalid session id")
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._records[token] = {
                "session_id": session_id,
                "expires_at": (time.time() if now is None else now) +
                               (self.ttl_seconds if ttl_seconds is None else float(ttl_seconds)),
                "used": False,
                "revoked": False,
            }
        return token

    def consume(self, token: str, session_id: str, origin: str | None,
                now: float | None = None) -> bool:
        if not isinstance(token, str) or not token:
            return False
        with self._lock:
            record = self._records.get(token)
            current = time.time() if now is None else now
            if not record or record["revoked"] or record["used"]:
                return False
            if record["session_id"] != session_id or record["expires_at"] <= current:
                return False
            if not self._origin_allowed(origin):
                return False
            record["used"] = True
            return True

    def _origin_allowed(self, origin: str | None) -> bool:
        value = origin or ""
        if value in self.allowed_origins:
            return True
        if not self._allow_loopback_http:
            return False

        # With JS API enabled, pywebview serves local files from a random
        # http://127.0.0.1:<port> origin. The WebSocket server is also loopback-only,
        # so accept that local origin without allowing arbitrary web pages.
        parsed = urlsplit(value)
        return (
            parsed.scheme == "http"
            and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
            and not parsed.path
            and not parsed.query
            and not parsed.fragment
        )

    def revoke(self, token: str) -> None:
        with self._lock:
            if token in self._records:
                self._records[token]["revoked"] = True

    def revoke_session(self, session_id: str) -> None:
        with self._lock:
            for record in self._records.values():
                if record["session_id"] == session_id:
                    record["revoked"] = True


class WebSocketServer:
    """Runs a WebSocket server that bridges PTY I/O to xterm.js clients."""

    def __init__(self, pty_manager: PtyManager, host: str = "127.0.0.1", port: int = 0,
                 capability_ttl: float = 60.0, allowed_origins: set[str] | None = None,
                 handshake_timeout: float = 3.0):
        self.pty_manager = pty_manager
        self.host = host
        self.port = port
        self._actual_port: int | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._server = None
        self.handshake_timeout = float(handshake_timeout)
        self.capabilities = WsCapabilityStore(capability_ttl, allowed_origins)
        self.hub = PushHub()
        # read(name) -> JSON-ready answer, for PUSH_READS; main.py points it at the bridge.
        self.reader = None
        # append(records): the frontend's diagnostics (terminal/ui_log.py), same.
        self.log_sink = None
        self._sums: dict[str, list] = {}   # tab -> [first, chunks, chars] of the open window
        self.watched = lambda: True   # False: nobody announces writes on disk, look every sweep
        self.booster = None   # terminal/priority.Booster: told which tab is on screen

    def issue_capability(self, session_id: str) -> str:
        return self.capabilities.issue(session_id)

    def revoke_capability(self, capability: str) -> None:
        self.capabilities.revoke(capability)

    def revoke_session(self, session_id: str) -> None:
        self.capabilities.revoke_session(session_id)

    def revoke_all(self) -> None:
        with self.capabilities._lock:
            for record in self.capabilities._records.values():
                record["revoked"] = True

    @property
    def actual_port(self) -> int:
        return self._actual_port or self.port

    def start(self):
        self._thread = threading.Thread(target=self._run, name="ws-server", daemon=True)
        self._thread.start()
        # Wait for server to be ready
        while self._actual_port is None:
            time.sleep(0.002)

    def _run(self):
        self._loop = OutputLoop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._serve())
        finally:
            self._loop.close()

    async def _serve(self):
        self._server = await websockets.serve(
            self._handler,
            self.host,
            self.port,
            # imagem colada numa aba SDK vem em base64 num frame só (o padrão é 1 MiB)
            max_size=16 * 1024 * 1024,
            # Loopback: deflate burns CPU on both ends to save bytes nobody pays for, and a
            # ping finds nothing a closed socket does not (on a starved machine it closes good
            # connections). The wider window keeps a burst of output from waiting per frame.
            compression=None,
            ping_interval=None,
            write_limit=1024 * 1024,
        )
        # Get the actual port (useful when port=0)
        self._actual_port = self._server.sockets[0].getsockname()[1]
        sweep = asyncio.create_task(self._sweep())
        try:
            await self._server.wait_closed()
        finally:
            sweep.cancel()

    async def _sweep(self):
        """The slow check behind the events (SWEEP_S): wakes the reader of a tab that died
        quietly and pushes a mod that turned from pending to missing."""
        last, publisher, sweeps = None, None, 0
        while True:
            await asyncio.sleep(SWEEP_S)
            now = []
            for s in list(getattr(self.pty_manager, "sessions", {}).values()):
                alive, mod = s.is_alive, getattr(s, "mod", None)
                now.append((s.id, alive, mod.state() if mod is not None else None))
                if not alive and hasattr(s, "_signal"):
                    s._signal()
            sweeps += 1
            if sweeps % RECHECK_SWEEPS == 0 or not self.watched():
                for topic in TOPICS:
                    self.hub.notify(topic)
            elif last is not None and now != last:
                self.hub.notify("terminals")
            last = now
            if self.reader is not None:   # nothing announces it either; three fields in memory
                try:
                    seen = self._publisher()
                except Exception:
                    seen = publisher
                if publisher is not None and seen != publisher:
                    self.hub.notify("decisions")
                publisher = seen
            if self.booster is not None:
                self.booster.recheck(getattr(self.pty_manager, "sessions", None))

    def stop(self):
        loop, server, thread = self._loop, self._server, self._thread
        if loop and server:
            loop.call_soon_threadsafe(server.close)
        if thread and thread is not threading.current_thread():
            thread.join(timeout=2)
        self._server = None
        self._loop = None
        self._thread = None

    @staticmethod
    def _request_path(websocket) -> str:
        request = getattr(websocket, "request", None)
        path = getattr(request, "path", "") if request else ""
        if not path:
            path = getattr(websocket, "path", "")
        return urlsplit(path).path.strip("/")

    @staticmethod
    def _request_origin(websocket) -> str:
        request = getattr(websocket, "request", None)
        headers = getattr(request, "headers", None) if request else None
        if headers is None:
            headers = getattr(websocket, "request_headers", {})
        try:
            return headers.get("Origin", "") or ""
        except AttributeError:
            return ""

    async def authenticate_handshake(self, websocket) -> bool:
        session_id = self._request_path(websocket)
        try:
            raw = await asyncio.wait_for(websocket.recv(), timeout=self.handshake_timeout)
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            message = json.loads(raw)
            capability = message.get("capability")
            valid = (
                message.get("type") == "handshake"
                and message.get("session_id") == session_id
                and self.capabilities.consume(capability, session_id, self._request_origin(websocket))
            )
        except (asyncio.TimeoutError, json.JSONDecodeError, UnicodeDecodeError,
                AttributeError, TypeError, ValueError):
            valid = False
        if not valid:
            try:
                await websocket.close(1008, "Handshake rejected")
            except Exception:
                pass
        return valid

    async def _handler(self, websocket):
        session_id = self._request_path(websocket)
        if session_id == PUSH_ID:
            if await self.authenticate_handshake(websocket):
                await self._push(websocket)
            return

        session = self.pty_manager.get_session(session_id)
        if not session:
            await websocket.close(1008, "Session not found")
            return

        # No PTY reader or writer exists until the first-message capability handshake
        # succeeds. A client that knows only the private tab ID cannot touch the PTY.
        if not await self.authenticate_handshake(websocket):
            return

        # Two concurrent tasks: PTY -> WS and WS -> PTY.
        pace = Pace(session)
        pace.set(0.0)   # until this page says otherwise
        await self._until_either(session_id,
                                 self._pty_to_ws(session, websocket, pace),
                                 self._ws_to_pty(session, websocket, pace))

    @staticmethod
    async def _until_either(session_id, sender, receiver):
        """Run both halves of a connection until one ends, then stop the other: a sender asleep
        with nothing to send would otherwise outlive the socket, and swallow the output meant
        for the next one."""
        tasks = [asyncio.create_task(sender), asyncio.create_task(receiver)]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                exc = task.exception()
                if isinstance(exc, websockets.exceptions.ConnectionClosed):
                    print(f"[ws] session={session_id} closed code={exc.code} reason={exc.reason!r}")
                elif exc is not None:
                    print(f"[ws] session={session_id} handler stopped ({type(exc).__name__})")
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    # ---------- push (terminal/push.py) ----------
    async def _push(self, websocket):
        """What the UI used to poll for, sent when it changes. Everything once on connect."""
        loop = asyncio.get_running_loop()
        dirty, wake = set(TOPICS), asyncio.Event()
        wake.set()

        def mark(topic):
            dirty.add(topic)
            wake.set()

        def on_change(topic):   # any thread -> this loop
            if topic in TOPICS:
                loop.call_soon_threadsafe(mark, topic)

        self.hub.subscribe(on_change)
        try:
            await self._until_either(PUSH_ID, self._push_changes(websocket, dirty, wake),
                                     self._push_requests(websocket))
        finally:
            self.hub.unsubscribe(on_change)

    async def _push_changes(self, websocket, dirty, wake):
        sigs, sent = {}, {}
        while True:
            await wake.wait()
            await asyncio.sleep(PUSH_SETTLE_S)
            wake.clear()
            topics = [t for t in TOPICS if t in dirty]
            dirty.clear()
            for topic in topics:
                text = await asyncio.to_thread(self._push_text, topic, sigs)
                if text is not None and sent.get(topic) != text:
                    sent[topic] = text
                    await websocket.send(text)

    _TOPIC_READS = {"terminals": "get_terminals", "work_items": "list_work_items",
                    "closed_tabs": "list_closed_tabs"}

    def _push_text(self, topic: str, sigs: dict) -> str | None:
        """The topic's message, or None when its files are the ones already sent (`sigs`)."""
        if self.reader is None:
            return None
        try:
            sig = self._topic_sig(topic)
            if sig is not None and sigs.get(topic) == sig:
                return None
            if topic == "decisions":
                # How many there are, never which: the list carries one-use operator
                # capabilities, which leave this process through the bridge and nowhere else.
                data = {"pending": len(agent_decisions.list_pending_decisions()),
                        "control": self.reader("get_agent_control_state"),
                        "publisher": self._publisher(),
                        "version": repr(sig)}
            else:
                data = self.reader(self._TOPIC_READS[topic])
                if topic == "work_items" and data.get("_load_failed"):
                    # Read in the middle of a replace: an empty list that is not true. Again soon.
                    retry = threading.Timer(0.5, self.hub.notify, (topic,))
                    retry.daemon = True
                    retry.start()
                    return None
            text = json.dumps({"t": topic, "data": data}, ensure_ascii=False)
            sigs[topic] = sig
            return text
        except Exception as exc:
            print(f"[push] {topic} failed ({type(exc).__name__})")
            return None

    def _topic_sig(self, topic: str):
        """What a topic's content comes from on disk; None for the tabs, which live in memory."""
        if topic == "work_items":
            return work_items.store_sig()
        if topic == "closed_tabs":
            return recent_closed.sig() or "none"
        if topic == "decisions":
            return agent_decisions.journal_sig(), repr(self._publisher())
        return None

    def _publisher(self) -> dict:
        """The part of the Hermes publisher's status the UI shows (its counters always move)."""
        status = self.reader("get_hermes_publisher_status") or {}
        return {k: status.get(k) for k in ("state", "reason", "last_error")}

    async def _push_requests(self, websocket):
        async for message in websocket:
            try:
                msg = json.loads(message)
                if msg.get("type") == "read":
                    await websocket.send(await asyncio.to_thread(self._push_answer, msg))
                elif msg.get("type") == "log" and self.log_sink is not None:
                    await asyncio.to_thread(self.log_sink, msg.get("records"))
            except (ValueError, AttributeError):
                continue   # not a message of ours

    def _push_answer(self, msg: dict) -> str:
        name = msg.get("name")
        try:
            if name not in PUSH_READS or self.reader is None:
                raise PermissionError(f"not readable here: {name}")
            return json.dumps({"id": msg.get("id"), "ok": True, "data": self.reader(name)},
                              ensure_ascii=False)
        except Exception as exc:
            return json.dumps({"id": msg.get("id"), "ok": False, "error": f"{type(exc).__name__}: {exc}"})

    async def _pty_to_ws(self, session, websocket, pace=None):
        """Read from PTY, send to WebSocket."""
        loop = asyncio.get_running_loop()
        wake = asyncio.Event()

        def on_output():   # reader thread -> this loop
            loop.call_soon_threadsafe(wake.set)

        evented = hasattr(session, "add_output_listener")
        if evented:
            session.add_output_listener(on_output)
        read = getattr(session, "read_batch", session.read)
        empty_reads = 0
        try:
            while True:
                wake.clear()   # before the read: output landing after it sets the event again
                data = read()
                if data:
                    empty_reads = 0
                    self._count_output(loop, session.id, len(data))
                    log_input_boundary("pty->ws", data, session_id=session.id)
                    await websocket.send(data)
                    if pace is not None:
                        await pace.rest(loop.time())
                elif hasattr(session, "is_alive") and not session.is_alive:
                    print(f"[ws] session={session.id} PTY exited")
                    await websocket.close(1011, "PTY exited")
                    break
                elif evented:
                    await wake.wait()
                else:
                    await asyncio.sleep(idle_poll_delay(empty_reads))
                    empty_reads += 1
        except Exception as exc:
            print(f"[ws] session={session.id} PTY->WS stopped ({type(exc).__name__})")
        finally:
            if evented:
                session.remove_output_listener(on_output)

    def _count_output(self, loop, session_id: str, chars: int) -> None:
        """The "[pty->ws.sum]" trail: one line per tab per window with traffic, all written by
        one timer that exists only while there is something to write."""
        if not self._sums:
            loop.call_later(OUTPUT_SUMMARY_S, self._log_sums)
        entry = self._sums.setdefault(session_id, [time.monotonic(), 0, 0])
        entry[1] += 1
        entry[2] += chars

    def _log_sums(self) -> None:
        sums, self._sums = self._sums, {}
        now = time.monotonic()
        for session_id, (first, chunks, chars) in sums.items():
            log_output_summary(session_id, chunks, chars, now - first)

    async def _ws_to_pty(self, session, websocket, pace=None):
        """Read from WebSocket, write to PTY."""
        async for message in websocket:
            try:
                # Control messages. By prefix (JSON.stringify keeps the key order): an SDK tab's
                # own messages are JSON too, up to 16 MB of pasted images, and are parsed once,
                # by the session.
                if isinstance(message, str) and message.startswith(_CONTROL_PREFIXES):
                    msg = json.loads(message)
                    if msg.get("type") == "resize":
                        session.resize(msg["cols"], msg["rows"])
                    elif pace is not None:
                        pace.set(msg.get("every"))
                        if self.booster is not None:
                            (self.booster.show if msg.get("visible") else self.booster.hide)(session)
                    continue
                text = message if isinstance(message, str) else message.decode()
                log_input_boundary("ws->pty", text, session_id=session.id)
                session.write(text)
            except Exception as exc:
                print(f"[ws] session={session.id} WS->PTY stopped ({type(exc).__name__})")
                break
