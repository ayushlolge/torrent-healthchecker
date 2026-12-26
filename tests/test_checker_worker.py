import io
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from thc.paths import EXE
from thc.worker_client import CheckerWorker, WorkerTrial, close_proc


class _BlockingStdout:
    def __init__(self, lines=()):
        self._lines = list(lines)
        self._done = threading.Event()

    def __iter__(self):
        return self

    def __next__(self):
        if self._lines:
            return self._lines.pop(0)
        self._done.wait(2)
        raise StopIteration

    def readline(self, size=-1):
        try:
            return self.__next__()
        except StopIteration:
            return ""

    def close(self):
        self._done.set()


class _FakePipeProc:
    def __init__(self, stdout_lines=(), stderr_text="", returncode=None, block_stdout=False):
        self.stdin = io.StringIO()
        self.stdout = _BlockingStdout(stdout_lines) if block_stdout else io.StringIO("".join(stdout_lines))
        self.stderr = io.StringIO(stderr_text)
        self._rc = returncode
        self.terminated = False
        self.killed = False

    def poll(self):
        return self._rc

    def terminate(self):
        self.terminated = True
        self._rc = -15
        if isinstance(self.stdout, _BlockingStdout):
            self.stdout.close()

    def kill(self):
        self.killed = True
        self._rc = -9
        if isinstance(self.stdout, _BlockingStdout):
            self.stdout.close()

    def wait(self, timeout=None):
        if self._rc is None:
            self._rc = 0
        return self._rc

    def communicate(self, input=None, timeout=None):
        if self._rc is None:
            self._rc = 0
        return "", ""


@unittest.skipUnless(EXE.exists(), "build the Go helper for pipe integration tests")
class WorkerPipeTests(unittest.TestCase):
    def test_new_request_waits_for_worker_shutdown(self):
        worker = CheckerWorker(EXE)
        _, future = worker.request("sample", magnet="invalid")
        with self.assertRaises(ValueError):
            future.result(timeout=4)
        original = worker.proc
        wait = original.wait
        closing = threading.Event()
        release = threading.Event()
        requested = threading.Event()
        errors = []

        def delayed_wait(timeout):
            closing.set()
            if not release.wait(3):
                raise RuntimeError("test shutdown was not released")
            return wait(timeout=timeout)

        def request():
            try:
                _, pending = worker.request("sample", magnet="invalid")
                with self.assertRaises(ValueError):
                    pending.result(timeout=4)
            except BaseException as exc:
                errors.append(exc)
            finally:
                requested.set()

        closer = threading.Thread(target=worker.close)
        sender = threading.Thread(target=request)
        try:
            with patch.object(original, "wait", side_effect=delayed_wait):
                closer.start()
                self.assertTrue(closing.wait(2))
                sender.start()
                self.assertFalse(requested.wait(0.05))
                release.set()
                closer.join(4)
                sender.join(5)
            self.assertTrue(requested.is_set())
            self.assertFalse(errors, errors)
            self.assertIsNot(worker.proc, original)
            self.assertIsNone(worker.proc.poll())
        finally:
            release.set()
            worker.close()

    def test_errors_keep_same_worker_and_close_is_idempotent(self):
        worker = CheckerWorker(EXE)
        try:
            _, future = worker.request("sample", magnet="invalid")
            with self.assertRaises(ValueError):
                future.result(timeout=4)
            process = worker.proc
            _, future = worker.request("sample", magnet="also invalid")
            with self.assertRaises(ValueError):
                future.result(timeout=4)
            self.assertIs(worker.proc, process)
            self.assertIsNone(process.poll())
        finally:
            worker.close()
            worker.close()
        self.assertIsNotNone(process.poll())

    def test_stale_trial_does_not_restart_worker(self):
        worker = CheckerWorker(EXE)
        trial = WorkerTrial(worker, 1)
        with self.assertRaises(RuntimeError):
            trial.communicate("verify\n", timeout=1)
        self.assertIsNone(worker.proc)
        trial.terminate()
        self.assertTrue(trial.closed)

    def test_identify_over_live_pipe_reuses_worker_process(self):
        worker = CheckerWorker(EXE)
        key = "a" * 40
        try:
            actual = worker.identify(magnet="magnet:?xt=urn:btih:" + key)
            self.assertEqual(actual, key)
            first_proc = worker.proc
            self.assertIsNotNone(first_proc)
            actual2 = worker.identify(magnet="magnet:?xt=urn:btih:" + "b" * 40)
            self.assertEqual(actual2, "b" * 40)
            self.assertIs(worker.proc, first_proc)
        finally:
            worker.close()


class WorkerUnitTests(unittest.TestCase):
    def test_sends_protocol_v1_and_pops_pending_on_send_failure(self):
        worker = CheckerWorker(Path("unused"))
        proc = _FakePipeProc(block_stdout=True)
        with patch("thc.worker_client.subprocess.Popen", return_value=proc):
            _, fut = worker.request("identify", magnet="magnet:?xt=urn:btih:" + "a" * 40)
            sent = json.loads(proc.stdin.getvalue().splitlines()[0])
            self.assertEqual(sent["v"], 1)
            self.assertEqual(sent["action"], "identify")
            self.assertIn(sent["id"], worker.pending)

            # Unserializable payload triggers TypeError; pending must be popped.
            _, bad_fut = worker.request("identify", magnet=object())
            with self.assertRaises(TypeError):
                bad_fut.result(timeout=1)
            self.assertEqual(list(worker.pending.keys()), [sent["id"]])
            worker.close()
            with self.assertRaises(RuntimeError):
                fut.result(timeout=1)

    def test_malformed_json_closes_worker_and_surfaces_bounded_stderr_tail(self):
        for bad_line in ("[]\n", "123\n", "{}\n"):
            with self.subTest(bad_line=bad_line):
                worker = CheckerWorker(Path("unused"))
                stderr_payload = "X" * 5000 + "TAILMARKER"
                proc = _FakePipeProc(stdout_lines=[bad_line], stderr_text=stderr_payload)
                proc.poll = lambda: None
                with patch("thc.worker_client.subprocess.Popen", return_value=proc):
                    _, fut = worker.request("identify", magnet="m")
                    with self.assertRaises(RuntimeError) as ctx:
                        fut.result(timeout=2)
                self.assertTrue(proc.terminated)
                self.assertIn("TAILMARKER", str(ctx.exception))
                self.assertLessEqual(len(worker._stderr_tail), 4096)

    def test_read_rejects_oversize_line_without_newline(self):
        worker = CheckerWorker(Path("unused"))
        oversize = "a" * (1 << 20)
        proc = _FakePipeProc(stdout_lines=[oversize])
        proc.poll = lambda: None
        with patch("thc.worker_client.subprocess.Popen", return_value=proc):
            _, fut = worker.request("identify", magnet="m")
            with self.assertRaises(RuntimeError) as ctx:
                fut.result(timeout=2)
        self.assertTrue(proc.terminated)
        self.assertIn("exceeds limit", str(ctx.exception))

    def test_identify_rejects_non_40_hex_hash(self):
        worker = CheckerWorker(Path("unused"))
        future = Mock()
        future.result.return_value = {"v": 1, "id": 1, "hash": "not-a-hash"}
        worker.request = Mock(return_value=(1, future))
        with self.assertRaises(ValueError):
            worker.identify(magnet="magnet:?xt=urn:btih:bad")

    def test_close_does_not_close_stdout_if_reader_still_alive(self):
        worker = CheckerWorker(Path("unused"))
        proc = Mock()
        proc.stdin = Mock()
        proc.stdout = Mock()
        proc.stderr = Mock()
        proc.wait.return_value = 0
        stuck_reader = Mock()
        stuck_reader.is_alive.return_value = True
        worker.proc = proc
        worker.reader = stuck_reader
        worker.close()
        stuck_reader.join.assert_called_once_with(timeout=2)
        proc.stdout.close.assert_not_called()

    def test_worker_trial_terminate_owner_guard_and_error_handling(self):
        worker = Mock()
        owner = object()
        worker.proc = owner
        trial = WorkerTrial(worker, 7)

        # Restarted worker: terminate must be a no-op and communicate must fail fast.
        worker.proc = object()
        trial.terminate()
        worker.request.assert_not_called()
        worker.close.assert_not_called()
        stale_verify = WorkerTrial(worker, 70)
        worker.proc = object()
        with self.assertRaises(RuntimeError):
            stale_verify.communicate("verify\n", timeout=1)
        worker.request.assert_not_called()
        worker.close.assert_not_called()

        # Protocol error on drop must NOT close healthy worker.
        worker.proc = owner
        trial2 = WorkerTrial(worker, 8)
        bad = Mock()
        bad.result.side_effect = ValueError("unknown sample")
        worker.request.return_value = (2, bad)
        trial2.terminate()
        worker.close.assert_not_called()

        # Transport error on drop MUST close worker.
        trial3 = WorkerTrial(worker, 9)
        broken = Mock()
        broken.result.side_effect = TimeoutError("drop timed out")
        worker.request.return_value = (3, broken)
        trial3.terminate()
        worker.close.assert_called_once()

    def test_request_restarts_when_exited_proc_still_terminating(self):
        worker = CheckerWorker(Path("unused"))
        dead_proc = _FakePipeProc(stdout_lines=["[]\n"])
        dead_proc.poll = lambda: None
        fresh_proc = _FakePipeProc(block_stdout=True)
        with patch("thc.worker_client.subprocess.Popen", side_effect=[dead_proc, fresh_proc]) as popen:
            _, first = worker.request("identify", magnet="m")
            with self.assertRaises(RuntimeError):
                first.result(timeout=2)
            _, second = worker.request("identify", magnet="m2")
            self.assertEqual(popen.call_count, 2)
            self.assertIs(worker.proc, fresh_proc)
            worker.close()
            with self.assertRaises(RuntimeError):
                second.result(timeout=1)

    def test_close_proc_idempotent_and_kills_on_timeout(self):
        proc = Mock()
        proc.poll.return_value = None
        proc.communicate.side_effect = [subprocess.TimeoutExpired("cmd", 5), ("", "")]
        close_proc(proc)
        proc.terminate.assert_called_once()
        proc.kill.assert_called_once()
        self.assertEqual(proc.communicate.call_count, 2)

    def test_start_session_default_timeout_is_30(self):
        worker = Mock()
        worker.proc = object()
        future = Mock()
        future.result.return_value = {"report": {"hash": "a" * 40}}
        worker.request.return_value = (1, future)
        CheckerWorker.start_session(worker, {"fileName": "x"}, ["-magnet", "m"])
        future.result.assert_called_once_with(timeout=30)


class MetadataProbeTests(unittest.TestCase):
    def test_metadata_probe_isolates_per_magnet_errors_and_validates_hash(self):
        import metadata_probe

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "cache"
            folder = Path(tmp) / "work"
            folder.mkdir()
            rows = [
                {"fileName": "one", "fileUrl": "magnet:?xt=urn:btih:" + "a" * 40},
                {"fileName": "two", "fileUrl": "magnet:?xt=urn:btih:" + "b" * 40},
            ]
            client = Mock()
            client.call.side_effect = lambda route, **kw: (
                b"[]" if route == "torrents/info"
                else b"d8:announce17:http://evil.local4:infodee" if route == "torrents/saveMetadata"
                else b""
            )
            client.check_network.return_value = None
            id_outputs = iter([
                Mock(returncode=0, stdout="a" * 40 + "\n", stderr=""),
                Mock(returncode=0, stdout="b" * 40 + "\n", stderr=""),
            ])
            fake_worker = Mock()
            handle = Mock()
            fake_worker.start_session.side_effect = [
                RuntimeError("boom on first"),
                {"report": {"pieces": 1}, "process": handle},
            ]
            with patch.dict("os.environ", {"THC_CACHE_DIR": str(cache_dir)}), \
                    patch("metadata_probe.subprocess.run", side_effect=lambda *a, **kw: next(id_outputs)), \
                    patch("metadata_probe.CheckerWorker", return_value=fake_worker), \
                    patch("metadata_probe.evict_metadata_cache") as evict:
                out = metadata_probe.probe(client, {"candidates": rows}, folder, window=5)
            samples = out["metadata_backed_peer_samples"]
            self.assertEqual(len(samples), 2)
            self.assertIn("error", samples[0])
            self.assertEqual(samples[1]["report"], {"pieces": 1})
            handle.terminate.assert_called_once()
            self.assertEqual(evict.call_count, 2)
            cached_a = cache_dir / "metadata" / ("a" * 40 + ".torrent")
            self.assertEqual(cached_a.read_bytes(), b"d4:infodee")

            # Invalid hash rejected before writing cache file.
            client.call.side_effect = lambda route, **kw: (
                b"[]" if route == "torrents/info"
                else b"d4:infodee" if route == "torrents/saveMetadata"
                else b""
            )
            with patch.dict("os.environ", {"THC_CACHE_DIR": str(cache_dir)}), \
                    patch("metadata_probe.subprocess.run", return_value=Mock(returncode=0, stdout="../escape\n", stderr="")):
                with self.assertRaises(ValueError):
                    metadata_probe.probe(client, {"candidates": [rows[0]]}, folder, window=5)

