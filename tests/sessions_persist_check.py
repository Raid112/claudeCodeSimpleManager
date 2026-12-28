"""sessions.json sobrevive ao desligamento: o closing sem sessões não apaga a lista, ilegível cai
no last-good, e o save do backend mantém nome e timer do frontend. Standalone: python tests/sessions_persist_check.py"""
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from api import bridge as B  # noqa: E402

fails = 0


def check(name, ok):
    global fails
    print(("ok   " if ok else "FAIL ") + name)
    fails += 0 if ok else 1


tmp = Path(tempfile.mkdtemp())
B.SESSIONS_PATH = tmp / "sessions.json"
B.SESSIONS_BACKUP_PATH = tmp / "sessions.json.last-good"

tab = {"group_name": "g", "path": "C:/x", "tab_order": 0, "claude_session_id": "c1",
       "agent_session_id": "c1", "session_key": "k1", "terminal_type": "claude",
       "custom_name": "meu nome", "last_message_time": 123}
B._save_sessions({"tabs": [tab], "active_tab_index": 0})
check("save grava o last-good", json.loads(B.SESSIONS_BACKUP_PATH.read_text("utf-8"))["tabs"][0]["session_key"] == "k1")

# closing de novo depois do close_all: backend vazio não pode apagar a lista
fake = SimpleNamespace(pty_manager=SimpleNamespace(sessions={}))
B.Bridge.save_sessions_from_backend(fake)
check("backend vazio não grava", len(B._load_sessions()["tabs"]) == 1)

# backend com a sessão: preserva custom_name/last_message_time do arquivo
s = SimpleNamespace(group_name="g", path="C:/x", claude_session_id="c2", agent_session_id="c2",
                    session_key="k1", terminal_type="claude")
fake.pty_manager.sessions = {"t1": s}
B.Bridge.save_sessions_from_backend(fake)
t = B._load_sessions()["tabs"][0]
check("backend preserva nome e timer", t["custom_name"] == "meu nome" and t["last_message_time"] == 123 and t["claude_session_id"] == "c2")

# ordem da barra é a do arquivo, não a de abertura (a aba ativa abre primeiro); aba nova vai pro fim
def tab(key):
    return SimpleNamespace(group_name="g", path="C:/x", claude_session_id=key, agent_session_id=key,
                           session_key=key, terminal_type="claude")
B._save_sessions({"tabs": [{"session_key": k} for k in ("a", "b", "c")], "active_tab_index": 0})
fake.pty_manager.sessions = {k: tab(k) for k in ("c", "nova", "b", "a")}
B.Bridge.save_sessions_from_backend(fake)
check("ordem das abas preservada", [t["session_key"] for t in B._load_sessions()["tabs"]] == ["a", "b", "c", "nova"])
B._save_sessions({"tabs": [t], "active_tab_index": 0})

# vazio legítimo (fechou a última aba) continua vazio e não mexe no last-good
B._save_sessions({"tabs": [], "active_tab_index": 0})
check("vazio legítimo carrega vazio", B._load_sessions()["tabs"] == [])
check("vazio não apaga o last-good", len(json.loads(B.SESSIONS_BACKUP_PATH.read_text("utf-8"))["tabs"]) == 1)

# arquivo ilegível ou ausente: cai no last-good
B.SESSIONS_PATH.write_bytes(b"\x00" * 40)
check("ilegível cai no last-good", B._load_sessions()["tabs"][0]["session_key"] == "k1")
B.SESSIONS_PATH.unlink()
check("ausente cai no last-good", B._load_sessions()["tabs"][0]["session_key"] == "k1")
B.SESSIONS_BACKUP_PATH.unlink()
check("sem nenhum: vazio", B._load_sessions() == {"tabs": [], "active_tab_index": 0})

print("FAILED" if fails else "all passed")
sys.exit(1 if fails else 0)
