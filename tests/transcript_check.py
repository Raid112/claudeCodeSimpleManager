"""terminal/transcript.tail_messages must answer what the SDK's get_session_messages answers, only
sooner: the two run over the same random transcripts (branches, side chains, meta entries, tool
progress, broken lines, parents that are gone).

python tests/transcript_check.py
"""
import json
import os
import random
import sys
import tempfile
import uuid
from pathlib import Path

os.environ["CLAUDE_CONFIG_DIR"] = CONFIG = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from claude_agent_sdk import get_session_messages  # noqa: E402

from terminal import transcript  # noqa: E402

CWD = tempfile.mkdtemp()


def random_transcript(rnd: random.Random) -> bytes:
    lines, uuids = [], []
    side_only = rnd.random() < 0.05
    for i in range(rnd.randrange(0, 60)):
        kind = rnd.choices(["user", "assistant", "progress", "system", "attachment", "file-history-snapshot", "garbage"],
                           [30, 40, 12, 5, 5, 5, 3])[0]
        if kind == "garbage":
            lines.append(rnd.choice(['{"uuid": "cut', "", "not json", '["uuid"]', '{"type":"user","uuid":7}']))
            continue
        if kind == "file-history-snapshot":
            lines.append(json.dumps({"type": kind, "messageId": rnd.choice(uuids) if uuids else "x"}, separators=(",", ":")))
            continue
        uid = str(uuid.UUID(int=rnd.getrandbits(128)))
        roll = rnd.random()
        parent = (None if not uuids or roll < 0.04 else rnd.choice(uuids) if roll < 0.14
                  else str(uuid.UUID(int=rnd.getrandbits(128))) if roll < 0.16 else uuids[-1])
        entry = {"parentUuid": parent, "isSidechain": side_only or rnd.random() < 0.06, "type": kind}
        if rnd.random() < 0.05:
            entry["isMeta"] = True
        if rnd.random() < 0.02:
            entry["teamName"] = "t"
        if kind in ("user", "assistant"):
            text = "m%d " % i + "ção " * rnd.randrange(0, 80)
            if uuids and rnd.random() < 0.1:   # a message that quotes another entry
                text += json.dumps({"uuid": rnd.choice(uuids), "parentUuid": uuids[-1]}, separators=(",", ":"))
            entry["message"] = {"role": kind, "content": text}
        entry["uuid"] = uid
        entry["sessionId"] = "s"
        lines.append(json.dumps(entry, separators=(",", ":"), ensure_ascii=rnd.random() < 0.5))
        uuids.append(uid)
    end = "\n" if rnd.random() < 0.9 else ""
    return ("\n".join(lines) + end).encode("utf-8")


def brief(kind, uid, message):
    return kind, uid, json.dumps(message, sort_keys=True)


def test_same_answer_as_the_sdk():
    session = str(uuid.uuid4())
    folder = Path(CONFIG) / "projects" / "".join(c if c.isalnum() else "-" for c in str(Path(CWD).resolve()))
    folder.mkdir(parents=True)
    path = folder / f"{session}.jsonl"
    assert transcript.find_transcript(session, CWD) is None
    rnd, shown = random.Random(20261222), 0
    for n in range(500):
        data = random_transcript(rnd)
        path.write_bytes(data)
        transcript.FIRST_BLOCK = rnd.choice([64, 300, 5000, 512 * 1024])   # cuts lines everywhere
        want = [brief(m.type, m.uuid, m.message) for m in get_session_messages(session, directory=CWD)]
        shown += len(want)
        for limit in (1, 3, 400):
            got = [brief(e["type"], e["uuid"], e.get("message")) for e in transcript.tail_messages(str(path), limit)]
            assert got == want[-limit:], (n, limit, transcript.FIRST_BLOCK, len(got), len(want))
    assert shown > 2000, shown   # the generator still makes conversations


def test_finding_the_file():
    session = str(uuid.uuid4())
    other = Path(CONFIG) / "projects" / "-another-folder"
    other.mkdir(parents=True, exist_ok=True)
    (other / f"{session}.jsonl").write_text("{}\n")
    assert transcript.find_transcript(session, CWD) == str(other / f"{session}.jsonl")
    assert transcript.find_transcript(str(uuid.uuid4()), CWD) is None
    for bad in ("", "../" + session, "x", None, session + "/.."):
        assert transcript.find_transcript(bad, CWD) is None


if __name__ == "__main__":
    test_same_answer_as_the_sdk()
    test_finding_the_file()
    print("transcript_check: ok")
