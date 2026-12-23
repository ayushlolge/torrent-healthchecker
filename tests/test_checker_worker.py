import unittest
import sys
import threading
from pathlib import Path
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from checker_worker import CheckerWorker, WorkerTrial
from companion import EXE


@unittest.skipUnless(EXE.exists(), "build the Go helper for pipe integration tests")
class WorkerPipeTests(unittest.TestCase):
    def test_new_request_waits_for_worker_shutdown(self):
        worker=CheckerWorker(EXE)
        _,future=worker.request("sample",magnet="invalid")
        with self.assertRaises(ValueError):future.result(timeout=4)
        original=worker.proc
        wait=original.wait
        closing=threading.Event()
        release=threading.Event()
        requested=threading.Event()
        errors=[]
        def delayed_wait(timeout):
            closing.set()
            if not release.wait(3):raise RuntimeError("test shutdown was not released")
            return wait(timeout=timeout)
        def request():
            try:
                _,pending=worker.request("sample",magnet="invalid")
                with self.assertRaises(ValueError):pending.result(timeout=4)
            except BaseException as exc:errors.append(exc)
            finally:requested.set()
        closer=threading.Thread(target=worker.close)
        sender=threading.Thread(target=request)
        try:
            with patch.object(original,"wait",side_effect=delayed_wait):
                closer.start()
                self.assertTrue(closing.wait(2))
                sender.start()
                self.assertFalse(requested.wait(.05))
                release.set()
                closer.join(4)
                sender.join(5)
            self.assertTrue(requested.is_set())
            self.assertFalse(errors,errors)
            self.assertIsNot(worker.proc,original)
            self.assertIsNone(worker.proc.poll())
        finally:
            release.set()
            worker.close()

    def test_errors_keep_same_worker_and_close_is_idempotent(self):
        worker=CheckerWorker(EXE)
        try:
            _,future=worker.request("sample",magnet="invalid")
            with self.assertRaises(ValueError):future.result(timeout=4)
            process=worker.proc
            _,future=worker.request("sample",magnet="also invalid")
            with self.assertRaises(ValueError):future.result(timeout=4)
            self.assertIs(worker.proc,process)
            self.assertIsNone(process.poll())
        finally:
            worker.close()
            worker.close()
        self.assertIsNotNone(process.poll())

    def test_stale_trial_does_not_restart_worker(self):
        worker=CheckerWorker(EXE)
        trial=WorkerTrial(worker,1)
        with self.assertRaises(RuntimeError):trial.communicate("verify\n",timeout=1)
        self.assertIsNone(worker.proc)
        trial.terminate()
        self.assertTrue(trial.closed)
