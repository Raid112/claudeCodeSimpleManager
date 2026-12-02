import multiprocessing
import inspect
import os
import tempfile
import unittest
from pathlib import Path

from terminal.agent_decisions import _FileLock


def _increment_in_child(folder, count, legacy=False):
    os.environ["CLAUDEMANAGER_AGENT_DECISIONS_DIR"] = folder
    counter = Path(folder) / "counter"
    lock = _FileLock
    if legacy:
        from terminal import agent_decisions
        source = inspect.getsource(_FileLock)
        marker = "os.fstat(self._handle.fileno()).st_size"
        if source.count(marker) != 1:
            raise AssertionError("cannot reconstruct the legacy lock")
        source = source.replace(marker, "self._handle.tell()")
        namespace = dict(vars(agent_decisions))
        exec(source, namespace)
        lock = namespace["_FileLock"]
    for _ in range(count):
        with lock():
            current = int(counter.read_text())
            counter.write_text(str(current + 1))


class FileLockRegressionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="cm-lock-test-")
        self.previous = os.environ.get("CLAUDEMANAGER_AGENT_DECISIONS_DIR")
        os.environ["CLAUDEMANAGER_AGENT_DECISIONS_DIR"] = self.temp.name
        self.root = Path(self.temp.name)

    def tearDown(self):
        if self.previous is None:
            os.environ.pop("CLAUDEMANAGER_AGENT_DECISIONS_DIR", None)
        else:
            os.environ["CLAUDEMANAGER_AGENT_DECISIONS_DIR"] = self.previous
        self.temp.cleanup()

    def test_existing_lock_does_not_grow(self):
        path = self.root / ".lock"
        path.write_bytes(b"0")
        for _ in range(3):
            with _FileLock():
                pass
        self.assertEqual(path.read_bytes(), b"0")

    def test_missing_lock_is_initialized_and_reused(self):
        path = self.root / ".lock"
        self.assertFalse(path.exists())
        with _FileLock():
            self.assertTrue(path.exists())
        with _FileLock():
            pass
        self.assertEqual(path.read_bytes(), b"0")

    def test_lock_serializes_processes_without_growth(self):
        path = self.root / ".lock"
        path.write_bytes(b"0" * 1024)
        (self.root / "counter").write_text("0")
        workers = [multiprocessing.Process(target=_increment_in_child, args=(self.temp.name, 20)) for _ in range(4)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(30)
            self.assertEqual(worker.exitcode, 0)
        self.assertEqual((self.root / "counter").read_text(), "80")
        self.assertEqual(path.stat().st_size, 1024)

    def test_concurrent_first_use_serializes_processes(self):
        path = self.root / ".lock"
        (self.root / "counter").write_text("0")
        workers = [multiprocessing.Process(target=_increment_in_child, args=(self.temp.name, 20)) for _ in range(4)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(30)
            self.assertEqual(worker.exitcode, 0)
        self.assertEqual((self.root / "counter").read_text(), "80")
        self.assertGreaterEqual(path.stat().st_size, 1)
        self.assertLessEqual(path.stat().st_size, 4)

    def test_old_and_new_processes_serialize_together(self):
        path = self.root / ".lock"
        path.write_bytes(b"0")
        (self.root / "counter").write_text("0")
        workers = [multiprocessing.Process(target=_increment_in_child, args=(self.temp.name, 20, i < 2)) for i in range(4)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(30)
            self.assertEqual(worker.exitcode, 0)
        self.assertEqual((self.root / "counter").read_text(), "80")


if __name__ == "__main__":
    unittest.main()
