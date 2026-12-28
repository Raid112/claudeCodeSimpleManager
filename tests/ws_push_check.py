"""The push socket (terminal/push.py, WebSocketServer._push) over a real connection: who gets in,
what is sent and when, what may be read. And what a tab's own socket does with "view".

python tests/ws_push_check.py
"""
import asyncio
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ["LOCALAPPDATA"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import websockets  # noqa: E402

from terminal import push, work_items  # noqa: E402
from terminal.hook_state import get_data_dir, write_event  # noqa: E402
from terminal.ws_server import PUSH_READS, WebSocketServer  # noqa: E402


class Session:
    """The part of PtySession the server uses."""

    def __init__(self, sid):
        self.id, self.is_alive, self.pace, self.written = sid, True, None, []
        self._out, self._listeners = [], []

    def add_output_listener(self, listener):
        self._listeners.append(listener)

    def remove_output_listener(self, listener):
        self._listeners.remove(listener)

    def set_pace(self, every):
        self.pace = every

    def put(self, text):
        self._out.append(text)
        for listener in list(self._listeners):
            listener()

    def read(self):
        out, self._out = "".join(self._out), []
        return out

    def write(self, text):
        self.written.append(text)

    def resize(self, cols, rows):
        self.size = (cols, rows)


class Manager:
    def __init__(self):
        self.sessions = {"tab1": Session("tab1")}

    def get_session(self, sid):
        return self.sessions.get(sid)


class Backend:
    """Stands for the bridge: answers by name, and says what was asked."""

    def __init__(self):
        self.terminals, self.asked = [{"id": "tab1", "state": "ready"}], []

    def __call__(self, name):
        self.asked.append(name)
        return {"get_terminals": self.terminals,
                "list_work_items": work_items.load_store(),
                "list_closed_tabs": [],
                "get_agent_control_state": {"paused": False},
                "get_hermes_publisher_status": {"state": "running", "sent": time.time()}}.get(name, name)


def start():
    server = WebSocketServer(Manager())
    server.reader = Backend()
    server.start()
    return server


async def join(server, path, capability):
    ws = await websockets.connect(f"ws://127.0.0.1:{server.actual_port}/{path}", compression=None)
    await ws.send(json.dumps({"type": "handshake", "session_id": path, "capability": capability}))
    return ws


async def next_message(ws, seconds=5.0):
    return json.loads(await asyncio.wait_for(ws.recv(), seconds))


async def nothing_comes(ws, seconds=0.4):
    try:
        message = await asyncio.wait_for(ws.recv(), seconds)
    except asyncio.TimeoutError:
        return True
    raise AssertionError(message)


async def test_only_its_own_capability_opens_it(server):
    for path, capability in ((push.PUSH_ID, "nope"), (push.PUSH_ID, server.issue_capability("tab1")),
                             ("tab1", server.issue_capability(push.PUSH_ID))):
        ws = await join(server, path, capability)
        try:
            await asyncio.wait_for(ws.recv(), 5)
            raise AssertionError("let in")
        except websockets.exceptions.ConnectionClosed as exc:
            assert exc.code == 1008


async def test_everything_once_then_only_changes(server):
    ws = await join(server, push.PUSH_ID, server.issue_capability(push.PUSH_ID))
    first = [await next_message(ws) for _ in push.TOPICS]
    assert sorted(m["t"] for m in first) == sorted(push.TOPICS)
    decisions = next(m["data"] for m in first if m["t"] == "decisions")
    # One-use operator capabilities come with the list, and never leave through here.
    assert set(decisions) == {"pending", "control", "publisher", "version"}, decisions
    assert decisions["publisher"] == {"state": "running", "reason": None, "last_error": None}

    for topic in push.TOPICS:
        server.hub.notify(topic)   # nothing changed: nothing is sent
    await nothing_comes(ws)

    server.reader.terminals = [{"id": "tab1", "state": "running"}]
    for _ in range(20):
        server.hub.notify("terminals")   # a burst is one message
    assert await next_message(ws) == {"t": "terminals", "data": server.reader.terminals}
    await nothing_comes(ws)
    await ws.close()


async def test_reads_are_a_closed_list(server):
    ws = await join(server, push.PUSH_ID, server.issue_capability(push.PUSH_ID))
    for _ in push.TOPICS:
        await next_message(ws)
    await ws.send(json.dumps({"type": "read", "id": 1, "name": "list_closed_tabs"}))
    assert await next_message(ws) == {"id": 1, "ok": True, "data": []}
    server.reader.asked.clear()
    for name in ("list_pending_agent_decisions", "approve_agent_decision", "close_terminal", "__class__", None):
        assert name not in PUSH_READS
        await ws.send(json.dumps({"type": "read", "id": 2, "name": name}))
        answer = await next_message(ws)
        assert answer["ok"] is False and "data" not in answer
    assert server.reader.asked == [], "a refused name never reaches the bridge"
    for junk in ("not json", "[]", "7", '{"type":"other"}'):
        await ws.send(junk)
    logged = []
    server.log_sink = logged.append
    await ws.send(json.dumps({"type": "log", "records": [{"event": "x"}]}))
    await ws.send(json.dumps({"type": "read", "id": 3, "name": "get_terminals"}))
    assert (await next_message(ws))["id"] == 3
    assert logged == [[{"event": "x"}]]
    await ws.close()


async def test_a_write_on_disk_reaches_the_page(server):
    watcher = push.watch_data_dir(server.hub, get_data_dir())
    assert watcher is not None
    ws = await join(server, push.PUSH_ID, server.issue_capability(push.PUSH_ID))
    for _ in push.TOPICS:
        await next_message(ws)
    server.reader.terminals = [{"id": "tab1", "state": "waiting"}]
    write_event("s1", "Stop", tab_id="tab1", session_key="k1")   # what a hook process does
    assert (await next_message(ws))["t"] == "terminals"
    item = work_items.new_item("manual", "nova tarefa")
    while (message := await next_message(ws))["t"] != "work_items":
        pass
    assert item["id"] in json.dumps(message["data"])
    watcher.stop()
    await ws.close()


async def test_a_store_read_halfway_is_not_sent_as_empty(server):
    ws = await join(server, push.PUSH_ID, server.issue_capability(push.PUSH_ID))
    for _ in push.TOPICS:
        await next_message(ws)
    item = work_items.new_item("manual", "outra tarefa")
    good, answers = work_items.load_store, []
    work_items.load_store = lambda: answers.append(1) or ({**work_items._empty_store(), "_load_failed": True} if len(answers) == 1 else good())
    try:
        server.hub.notify("work_items")
        message = await next_message(ws)   # half a second later, without anybody asking
    finally:
        work_items.load_store = good
    assert message["t"] == "work_items" and item["id"] in json.dumps(message["data"]) and len(answers) == 2
    await ws.close()


async def test_a_tab_says_how_often_it_wants_its_output(server):
    session = server.pty_manager.sessions["tab1"]
    ws = await join(server, "tab1", server.issue_capability("tab1"))
    session.put("olá")
    assert await asyncio.wait_for(ws.recv(), 5) == "olá"
    assert session.pace == 0.0, "a page that never says gets it as it comes"
    for view, pace in (({"visible": False, "every": 5}, 5), ({"visible": True, "every": 0}, 0),
                       ({"visible": False, "every": 99}, 10), ({"visible": True, "every": "x"}, 0),
                       ({"visible": True}, 0)):
        await ws.send(json.dumps({"type": "view", **view}, separators=(",", ":")))
        await ws.send("k")
        while not session.written:
            await asyncio.sleep(0.005)
        assert session.written.pop() == "k", "a control message is not typed into the program"
        assert session.pace == pace, (view, session.pace)
    await ws.close()
    while session._listeners:
        await asyncio.sleep(0.01)   # the connection's reader goes with it


def test_what_belongs_to_which_topic():
    for path, topic in (("state\\ab12.json", "terminals"), ("work_items.json", "work_items"),
                        ("recent_closed.json", "closed_tabs"), ("events\\events-2026-12-22-k.jsonl", push.EVENTS),
                        ("agent-decisions\\events-2026-12-22.jsonl", "decisions"),
                        ("state\\ab12.json.tmp", None), ("logs\\ui-2026-12-22.jsonl", None), ("x\\work_items.json", None)):
        assert push.topic_of(path) == topic, path


if __name__ == "__main__":
    server = start()
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            asyncio.run(test(server)) if asyncio.iscoroutinefunction(test) else test()
            print("ok", name)
    server.stop()
    assert not [t for t in threading.enumerate() if t.name == "ws-server"], "stop() ends the loop"
    print("ws_push_check: ok")
