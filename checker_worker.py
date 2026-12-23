"""Local JSON pipe transport for the persistent Go discovery worker."""
import json
import subprocess
import threading
from concurrent.futures import Future


class CheckerWorker:
    def __init__(self, executable):
        self.executable = executable
        self.proc = None
        self.lock = threading.Lock()
        self.lifecycle = threading.RLock()
        self.pending = {}
        self.sequence = 0
        self.reader = None

    def _read(self, proc):
        try:
            for line in proc.stdout:
                message = json.loads(line)
                with self.lock:
                    if self.proc is not proc:
                        return
                    future = self.pending.pop(message["id"], None)
                if future is not None:
                    if "error" in message:
                        future.set_exception(ValueError(message["error"]))
                    else:
                        future.set_result(message)
        except (OSError, ValueError, KeyError):
            if proc.poll() is None:
                proc.terminate()
        finally:
            with self.lock:
                if self.proc is not proc:
                    return
                abandoned = list(self.pending.values())
                self.pending.clear()
            for future in abandoned:
                future.set_exception(RuntimeError("Discovery worker exited"))

    def request(self, action, **values):
        with self.lifecycle, self.lock:
            if self.proc is None or self.proc.poll() is not None:
                if action != "sample":
                    future = Future()
                    if action == "drop":
                        future.set_result({"dropped": True})
                    else:
                        future.set_exception(RuntimeError("Discovery worker stopped. Compare again."))
                    return 0, future
                for abandoned in self.pending.values():
                    abandoned.set_exception(RuntimeError("Discovery worker exited"))
                self.pending.clear()
                self.proc = subprocess.Popen([str(self.executable), "-worker"],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    text=True, encoding="utf-8", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                self.reader = threading.Thread(target=self._read, args=(self.proc,), daemon=True)
                self.reader.start()
            self.sequence += 1
            identifier = self.sequence
            future = Future()
            self.pending[identifier] = future
            try:
                self.proc.stdin.write(json.dumps(dict(id=identifier, action=action, **values)) + "\n")
                self.proc.stdin.flush()
            except OSError as exc:
                self.pending.pop(identifier)
                future.set_exception(exc)
        return identifier, future

    def start_session(self, row, args):
        values = {args[index][1:]: args[index+1] for index in range(0,len(args),2)}
        identifier, future = self.request("sample", **values)
        handle = WorkerTrial(self, identifier)
        try:
            return dict(row, report=future.result(timeout=20)["report"], process=handle)
        except BaseException:
            handle.terminate()
            raise

    def close(self):
        with self.lifecycle:
            with self.lock:
                proc = self.proc
            if proc is None:
                return
            try:
                proc.stdin.close()
                proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                proc.kill()
                proc.wait()
            # Let the reader settle all waiting requests before a later restart.
            with self.lock:
                self.proc = None
                abandoned = list(self.pending.values())
                self.pending.clear()
            for future in abandoned:
                future.set_exception(RuntimeError("Discovery worker closed"))
            if self.reader is not None:
                self.reader.join(timeout=1)
            proc.stdout.close()


class WorkerTrial:
    """Retain the session operations used by the companion and benchmark."""
    def __init__(self, worker, identifier):
        self.worker = worker
        self.identifier = identifier
        self.closed = False

    def poll(self):
        return 0 if self.closed else None

    def attach_metadata(self, path):
        _, future = self.worker.request("metadata", sample=self.identifier, torrent=path)
        return future.result(timeout=5)["report"]

    def terminate(self):
        if not self.closed:
            self.closed = True
            try:
                _, future = self.worker.request("drop", sample=self.identifier)
                future.result(timeout=2)
            except (OSError, ValueError, RuntimeError, TimeoutError):
                self.worker.close()

    def communicate(self, data=None, timeout=None):
        if data == "verify\n" and not self.closed:
            try:
                _, future = self.worker.request("verify", sample=self.identifier)
                return json.dumps(future.result(timeout=timeout)["trial"]), ""
            finally:
                self.terminate()
        self.terminate()
        return "", ""
