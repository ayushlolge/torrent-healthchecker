"""Local JSON pipe transport (v1) and comparison orchestration for the Go worker."""
from __future__ import annotations

import json
import re
import subprocess
import tempfile
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

from . import paths
from .qbt_client import NoRedirect
from .ranking import (
    merged_metadata,
    normalize_url_scheme,
    provider_fields,
    rank,
    trial_candidates,
)

merge_metadata = merged_metadata

_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
_STDERR_TAIL_BYTES = 4096
_MAX_TORRENT_BYTES = 2 << 20


def close_proc(proc) -> None:
    """Idempotently terminate and reap a subprocess or WorkerTrial handle."""
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
    except OSError:
        pass
    try:
        proc.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.communicate(timeout=2)
        except (OSError, subprocess.TimeoutExpired, ValueError):
            pass
    except (OSError, ValueError):
        pass


class CheckerWorker:
    def __init__(self, executable):
        self.executable = executable
        self.proc = None
        self.lock = threading.Lock()
        self.lifecycle = threading.RLock()
        self.pending: dict[int, Future] = {}
        self.sequence = 0
        self.reader: threading.Thread | None = None
        self._stderr_reader: threading.Thread | None = None
        self._stderr_tail = bytearray()
        self._stderr_lock = threading.Lock()
        self._exited_proc = None
        self._exit_error = "Discovery worker exited"

    def _drain_stderr(self, proc) -> None:
        stream = getattr(proc, "stderr", None)
        if stream is None:
            return
        try:
            while True:
                chunk = stream.read(1024)
                if not chunk:
                    break
                raw = chunk.encode("utf-8", errors="replace") if isinstance(chunk, str) else chunk
                with self._stderr_lock:
                    if self.proc is not proc:
                        return
                    self._stderr_tail.extend(raw)
                    if len(self._stderr_tail) > _STDERR_TAIL_BYTES:
                        del self._stderr_tail[:-_STDERR_TAIL_BYTES]
        except (OSError, ValueError):
            pass

    def _stderr_summary(self) -> str:
        with self._stderr_lock:
            return self._stderr_tail.decode("utf-8", errors="replace").strip()

    def _reap_dead_locked(self, proc) -> None:
        """Called with self.lifecycle held and self.lock NOT held."""
        try:
            proc.wait(timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
                proc.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                pass
        for attr in ("stdin", "stdout", "stderr"):
            stream = getattr(proc, attr, None)
            if stream is not None:
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass

    def _read(self, proc) -> None:
        protocol_error: BaseException | None = None
        try:
            for line in proc.stdout:
                message = json.loads(line)
                if not isinstance(message, dict):
                    raise ValueError("Worker response must be a JSON object")
                msg_id = message["id"]
                if type(msg_id) is not int:
                    raise TypeError("Worker response id must be an integer")
                with self.lock:
                    if self.proc is not proc:
                        return
                    future = self.pending.pop(msg_id, None)
                if future is not None and not future.done():
                    if "error" in message:
                        future.set_exception(ValueError(str(message["error"])))
                    else:
                        future.set_result(message)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            protocol_error = exc
            try:
                if proc.poll() is None:
                    proc.terminate()
            except OSError:
                pass
        finally:
            stderr_reader = self._stderr_reader
            if (
                stderr_reader is not None
                and stderr_reader is not threading.current_thread()
                and stderr_reader.ident is not None
            ):
                stderr_reader.join(timeout=0.1)
            with self.lock:
                if self.proc is not proc:
                    return
                abandoned = list(self.pending.values())
                self.pending.clear()
                base = (
                    f"Discovery worker protocol error: {protocol_error}"
                    if protocol_error is not None
                    else "Discovery worker exited"
                )
                tail = self._stderr_summary()
                msg = f"{base}: {tail}" if tail else base
                self._exited_proc = proc
                self._exit_error = msg
            for future in abandoned:
                if not future.done():
                    future.set_exception(RuntimeError(msg))

    def request(self, action: str, **values):
        abandoned: list[Future] = []
        abandoned_msg = "Discovery worker exited"
        send_error: BaseException | None = None
        future: Future | None = None
        identifier = 0
        with self.lifecycle:
            with self.lock:
                proc = self.proc
                alive = proc is not None and proc.poll() is None and self._exited_proc is not proc
            if not alive:
                if action not in ("sample", "identify"):
                    future = Future()
                    if action == "drop":
                        future.set_result({"dropped": True})
                    else:
                        future.set_exception(RuntimeError("Discovery worker stopped. Compare again."))
                    return 0, future
                if proc is not None:
                    with self.lock:
                        old_reader = self.reader
                        old_stderr = self._stderr_reader
                        self.proc = None
                        self.reader = None
                        self._stderr_reader = None
                        abandoned = list(self.pending.values())
                        self.pending.clear()
                    if old_reader is not None:
                        old_reader.join(timeout=1)
                    if old_stderr is not None:
                        old_stderr.join(timeout=0.5)
                    tail = self._stderr_summary()
                    abandoned_msg = f"Discovery worker exited: {tail}" if tail else "Discovery worker exited"
                    self._reap_dead_locked(proc)
                    for fut in abandoned:
                        if not fut.done():
                            fut.set_exception(RuntimeError(abandoned_msg))
                    abandoned = []
                with self._stderr_lock:
                    self._stderr_tail.clear()
                new_proc = subprocess.Popen(
                    [str(self.executable), "-worker"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                reader = threading.Thread(target=self._read, args=(new_proc,), daemon=True)
                stderr_reader = threading.Thread(target=self._drain_stderr, args=(new_proc,), daemon=True)
                with self.lock:
                    self.proc = new_proc
                    self.reader = reader
                    self._stderr_reader = stderr_reader
                    self._exited_proc = None
                    self._exit_error = "Discovery worker exited"
                stderr_reader.start()
                reader.start()
                proc = new_proc
            with self.lock:
                self.sequence += 1
                identifier = self.sequence
                future = Future()
                if self._exited_proc is proc:
                    send_error = RuntimeError(self._exit_error)
                else:
                    self.pending[identifier] = future
                    try:
                        payload = json.dumps(dict(v=1, id=identifier, action=action, **values)) + "\n"
                        proc.stdin.write(payload)
                        proc.stdin.flush()
                    except (OSError, ValueError, TypeError) as exc:
                        self.pending.pop(identifier, None)
                        send_error = exc
        if send_error is not None:
            future.set_exception(send_error)
        return identifier, future

    def identify(self, magnet: str = "", torrent: str = "", timeout: float = 10) -> str:
        values = {}
        if magnet:
            values["magnet"] = magnet
        if torrent:
            values["torrent"] = torrent
        _, future = self.request("identify", **values)
        reply = future.result(timeout=timeout)
        key = reply.get("hash")
        if not isinstance(key, str) or not _HEX40_RE.fullmatch(key):
            raise ValueError(f"Worker returned invalid info hash: {key!r}")
        return key

    def start_session(self, row: dict, args: list[str], timeout: float = 30) -> dict:
        values = {args[index][1:]: args[index + 1] for index in range(0, len(args), 2)}
        identifier, future = self.request("sample", **values)
        handle = WorkerTrial(self, identifier)
        try:
            return dict(row, report=future.result(timeout=timeout)["report"], process=handle)
        except BaseException:
            handle.terminate()
            raise

    def close(self) -> None:
        abandoned: list[Future] = []
        msg = "Discovery worker closed"
        with self.lifecycle:
            with self.lock:
                proc = self.proc
                reader = self.reader
                stderr_reader = self._stderr_reader
            if proc is None:
                return
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except (OSError, ValueError):
                pass
            try:
                proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=2)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            with self.lock:
                self.proc = None
                self.reader = None
                self._stderr_reader = None
                abandoned = list(self.pending.values())
                self.pending.clear()
            if reader is not None:
                reader.join(timeout=2)
            if stderr_reader is not None:
                stderr_reader.join(timeout=2)
            tail = self._stderr_summary()
            msg = f"Discovery worker closed: {tail}" if tail else "Discovery worker closed"
            if reader is None or not reader.is_alive():
                if proc.stdout is not None:
                    try:
                        proc.stdout.close()
                    except (OSError, ValueError):
                        pass
            if stderr_reader is None or not stderr_reader.is_alive():
                if proc.stderr is not None:
                    try:
                        proc.stderr.close()
                    except (OSError, ValueError):
                        pass
        for future in abandoned:
            if not future.done():
                future.set_exception(RuntimeError(msg))


class WorkerTrial:
    """Retain the session operations used by the companion and scripts."""

    def __init__(self, worker: CheckerWorker, identifier: int):
        self.worker = worker
        self.identifier = identifier
        self.closed = False
        self._owner_proc = worker.proc

    def poll(self):
        return 0 if self.closed else None

    def attach_metadata(self, path: str):
        if self.closed or self._owner_proc is None or self.worker.proc is not self._owner_proc:
            raise RuntimeError("Discovery worker restarted")
        _, future = self.worker.request("metadata", sample=self.identifier, torrent=path)
        return future.result(timeout=5)["report"]

    def terminate(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self._owner_proc is None or self.worker.proc is not self._owner_proc:
            return
        try:
            _, future = self.worker.request("drop", sample=self.identifier)
            future.result(timeout=2)
        except (OSError, TimeoutError):
            self.worker.close()
        except (ValueError, RuntimeError):
            # Protocol error (e.g., unknown sample ID) or stopped worker; never kill healthy worker.
            pass

    def communicate(self, data=None, timeout=None):
        if data == "verify\n" and not self.closed:
            if self._owner_proc is None or self.worker.proc is not self._owner_proc:
                self.closed = True
                raise RuntimeError("Discovery worker restarted")
            try:
                _, future = self.worker.request("verify", sample=self.identifier)
                return json.dumps(future.result(timeout=timeout)["trial"]), ""
            finally:
                self.terminate()
        self.terminate()
        return "", ""


def _identify_args(args: list[str], worker: CheckerWorker | None = None) -> str:
    if worker is not None:
        values = {args[i][1:]: args[i + 1] for i in range(0, len(args), 2)}
        return worker.identify(
            magnet=values.get("magnet", ""),
            torrent=values.get("torrent", ""),
            timeout=10,
        )
    identity = subprocess.run(
        [str(paths.EXE), "-identify", *args],
        capture_output=True,
        text=True,
        timeout=5,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if identity.returncode:
        raise ValueError(identity.stderr.strip() or "Invalid torrent")
    key = identity.stdout.strip()
    if not _HEX40_RE.fullmatch(key):
        raise ValueError(f"Invalid info hash: {key!r}")
    return key


def prepare_candidate(row: dict, folder, number: int, worker: CheckerWorker | None = None):
    url = row["fileUrl"]
    scheme = normalize_url_scheme(url)
    if "_torrent_bytes" in row:
        path = Path(folder) / f"{number}.torrent"
        path.write_bytes(row["_torrent_bytes"])
        args = ["-torrent", str(path)]
        if scheme == "magnet":
            args.extend(["-magnet", url])
    elif scheme == "magnet":
        args = ["-magnet", url]
    elif scheme == "https":
        # Keep the local API cookie jar completely separate from providers.
        with build_opener(ProxyHandler({}), NoRedirect()).open(url, timeout=6) as reply:
            data = reply.read(_MAX_TORRENT_BYTES + 1)
        if len(data) > _MAX_TORRENT_BYTES:
            raise ValueError("Torrent metadata exceeds 2 MiB")
        path = Path(folder) / f"{number}.torrent"
        path.write_bytes(data)
        args = ["-torrent", str(path)]
    else:
        raise ValueError("Expected a magnet or direct HTTPS torrent link")

    key = _identify_args(args, worker=worker)
    if scheme == "magnet" and "-torrent" not in args:
        cached = paths.metadata_cache_dir() / (key + ".torrent")
        if cached.is_file() and cached.stat().st_size <= _MAX_TORRENT_BYTES:
            # Pin the bytes across identification, sampling and adding to the client.
            path = Path(folder) / f"{number}.torrent"
            with cached.open("rb") as cache_file:
                data = cache_file.read(_MAX_TORRENT_BYTES + 1)
            if len(data) > _MAX_TORRENT_BYTES:
                return args, key
            path.write_bytes(data)
            with_metadata = args + ["-torrent", str(path)]
            try:
                validated_key = _identify_args(with_metadata, worker=worker)
            except (OSError, ValueError, RuntimeError, TimeoutError):
                return args, key
            if validated_key == key:
                args = with_metadata
    return args, key


@dataclass
class ComparisonGroup:
    indices: list = field(default_factory=list)
    result: dict | None = None
    metadata: str | None = None
    metadata_priority: tuple = (2, 0)
    applied: str | None = None
    torrent_bytes: bytes | None = None
    applied_bytes: bytes | None = None
    finished_ms: int | None = None
    torrent_sources: list = field(default_factory=list)
    metadata_warning: str | None = None

    def row(self, selected: list[dict]) -> dict:
        indices = sorted(self.indices)
        row = dict(selected[indices[0]], **self.result)
        sources = []
        for i in indices:
            for source in selected[i].get("sources", [provider_fields(selected[i])]):
                if source not in sources:
                    sources.append(source)
        if len(sources) > 1:
            row["sources"] = sources
        if self.applied and "report" in row and self.applied_bytes is not None:
            row["_torrent_bytes"] = self.applied_bytes
            row["_torrent_sources"] = list(self.torrent_sources)
        if self.metadata_warning:
            row["metadata_warning"] = self.metadata_warning
        return row

    def apply_metadata(self) -> None:
        if not self.result or "process" not in self.result or not self.metadata or self.metadata == self.applied:
            return
        handle = self.result["process"]
        try:
            report = handle.attach_metadata(self.metadata)
        except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
            # Keep the live working sample and record the warning instead of failing the group.
            self.metadata_warning = str(exc)
            self.metadata = self.applied
            return
        self.result["report"] = report
        self.applied = self.metadata
        self.applied_bytes = self.torrent_bytes


def compare_candidates(selected, check_network, on_progress=None, workers=3, worker=None, cancel_event=None):
    """Overlap provider preparation with one peer sample per distinct info hash."""
    if not 1 <= len(selected) <= 5 or workers not in (1, 3):
        raise ValueError("Expected one to five candidates and one or three workers")
    started = time.monotonic()
    check_network()
    metrics = {
        "workers": workers,
        "selected": len(selected),
        "first_result_ms": None,
        "first_completion_ms": None,
        "cancelled": False,
    }
    groups: dict[str, ComparisonGroup] = {}
    errors: dict[int, dict] = {}
    completed_at: dict[int, int] = {}
    samples: dict[Future, str] = {}

    owned_worker = worker is None
    active_worker = CheckerWorker(paths.EXE) if owned_worker else worker
    pass_worker_to_prep = callable(getattr(active_worker, "identify", None))
    launch = active_worker.start_session

    cleaned_handles: set[int] = set()

    def close_handle(handle) -> None:
        if handle is None or id(handle) in cleaned_handles:
            return
        cleaned_handles.add(id(handle))
        close_proc(handle)

    def drop_later(fut: Future) -> None:
        if not fut.cancelled() and fut.exception() is None:
            try:
                close_handle(fut.result().get("process"))
            except BaseException:
                pass

    def snapshot() -> list[dict]:
        indexed = dict(errors)
        for group in groups.values():
            if group.result is not None:
                indexed[min(group.indices)] = group.row(selected)
        rows = [indexed[i] for i in sorted(indexed)]
        good = sorted((r for r in rows if "report" in r), key=rank, reverse=True)
        return good + [r for r in rows if "error" in r]

    prep_pool = ThreadPoolExecutor(workers)
    sample_pool = ThreadPoolExecutor(workers)
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            if pass_worker_to_prep:
                preparing = {
                    prep_pool.submit(prepare_candidate, row, folder, i, active_worker): i
                    for i, row in enumerate(selected)
                }
            else:
                preparing = {
                    prep_pool.submit(prepare_candidate, row, folder, i): i
                    for i, row in enumerate(selected)
                }
            pending = set(preparing)
            cancelled = False
            while pending:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    break
                wait_timeout = 0.05 if cancel_event is not None else None
                done, pending = wait(pending, timeout=wait_timeout, return_when=FIRST_COMPLETED)
                if not done:
                    continue
                elapsed = round((time.monotonic() - started) * 1000)
                for future in sorted(done, key=lambda f: preparing.get(f, len(selected))):
                    if future in preparing:
                        i = preparing[future]
                        try:
                            args, key = future.result()
                            path = args[args.index("-torrent") + 1] if "-torrent" in args else None
                            data = Path(path).read_bytes() if path else None
                        except Exception as exc:
                            errors[i] = dict(selected[i], error=str(exc))
                            completed_at[i] = elapsed
                            continue
                        if key not in groups:
                            if cancel_event is not None and cancel_event.is_set():
                                cancelled = True
                                continue
                            group = ComparisonGroup(applied=path, applied_bytes=data)
                            groups[key] = group
                            sample = sample_pool.submit(launch, selected[i], args)
                            samples[sample] = key
                            pending.add(sample)
                        group = groups[key]
                        group.indices.append(i)
                        if data is not None and data not in group.torrent_sources:
                            group.torrent_sources.append(data)
                        priority = (normalize_url_scheme(selected[i].get("fileUrl", "")) != "https", i)
                        if path and priority < group.metadata_priority:
                            group.metadata, group.torrent_bytes = path, data
                            group.metadata_priority = priority
                            if group.applied == path:
                                group.applied_bytes = data
                    else:
                        key = samples[future]
                        group = groups[key]
                        try:
                            result = future.result()
                            group.result = {k: result[k] for k in ("report", "process")}
                        except Exception as exc:
                            group.result = {"error": str(exc)}
                        if group.finished_ms is None:
                            group.finished_ms = round((time.monotonic() - started) * 1000)
                    if not (cancel_event is not None and cancel_event.is_set()):
                        group.apply_metadata()
                rows = snapshot()
                if rows:
                    now_ms = round((time.monotonic() - started) * 1000)
                    if metrics["first_completion_ms"] is None:
                        metrics["first_completion_ms"] = now_ms
                    if metrics["first_result_ms"] is None and any("report" in r for r in rows):
                        metrics["first_result_ms"] = now_ms
                    if on_progress:
                        duplicates = sum(len(g.indices) - 1 for g in groups.values())
                        on_progress(rows, len(rows), len(selected) - duplicates)

            if cancelled or (pending and cancel_event is not None and cancel_event.is_set()):
                metrics["cancelled"] = True
                for fut in list(pending):
                    if fut in samples:
                        if not fut.cancel():
                            fut.add_done_callback(drop_later)
                    else:
                        fut.cancel()
                if owned_worker:
                    active_worker.close()
                for group in groups.values():
                    if group.result is not None and "report" in group.result:
                        group.result["status"] = "Comparison cancelled (partial)"
                rows = snapshot()
                if on_progress and rows:
                    duplicates = sum(len(g.indices) - 1 for g in groups.values())
                    on_progress(rows, len(rows), len(selected) - duplicates)
                prep_pool.shutdown(wait=False, cancel_futures=True)
                sample_pool.shutdown(wait=False, cancel_futures=True)
            else:
                rows = snapshot()
                prep_pool.shutdown(wait=True)
                sample_pool.shutdown(wait=True)

        metrics["unique"] = len(groups)
        metrics["candidates"] = []
        by_index = {i: (row, completed_at[i]) for i, row in errors.items()}
        for group in groups.values():
            if group.result is not None:
                by_index[min(group.indices)] = group.result, (group.finished_ms or 0)
        for i, (row, finished_ms) in sorted(by_index.items()):
            sample = row.get("report", {}).get("sample", {})
            metrics["candidates"].append({
                "selected_index": i,
                "finished_ms": finished_ms,
                "checked": sample.get("Checked", 0),
                "responding": sample.get("Active", 0),
                "coverage_unknown": sample.get("Maps", 0) == 0,
                "error": row.get("error"),
            })
        metrics["ranking_ms"] = round((time.monotonic() - started) * 1000)
        return rows, metrics
    except BaseException:
        for group in list(groups.values()):
            if group.result and "process" in group.result:
                close_handle(group.result["process"])
        for future in list(samples):
            if future.done():
                drop_later(future)
            elif not future.cancel():
                future.add_done_callback(drop_later)
        if owned_worker:
            active_worker.close()
        prep_pool.shutdown(wait=False, cancel_futures=True)
        sample_pool.shutdown(wait=False, cancel_futures=True)
        raise


def verify_best(rows: list[dict], check_network, cancel_event=None, on_progress=None) -> None:
    def parse_trial(output, elapsed_ms: int) -> dict:
        trial = json.loads(output)
        if not isinstance(trial, dict) or not isinstance(trial.get("Status"), str):
            raise ValueError("Worker returned invalid trial response")
        trial.setdefault("Milliseconds", elapsed_ms)
        trial.setdefault("Requested", 0)
        trial.setdefault("Detail", "")
        return trial

    def inconclusive_trial(exc: BaseException, elapsed_ms: int) -> dict:
        return {
            "Status": "inconclusive",
            "Milliseconds": elapsed_ms,
            "Requested": 0,
            "Detail": str(exc),
        }

    for row in trial_candidates(sorted(rows, key=rank, reverse=True)):
        if cancel_event is not None and cancel_event.is_set():
            break
        check_network()
        started = time.monotonic()
        if cancel_event is None:
            try:
                output, _ = row["process"].communicate("verify\n", timeout=33)
                trial = parse_trial(output, round((time.monotonic() - started) * 1000))
            except (subprocess.TimeoutExpired, TimeoutError, json.JSONDecodeError, ValueError, TypeError, OSError, RuntimeError) as exc:
                trial = inconclusive_trial(exc, round((time.monotonic() - started) * 1000))
            row["trial"] = trial
            if on_progress:
                on_progress(row)
            if trial["Status"] == "piece verified":
                break
            continue

        done = threading.Event()
        box: dict = {}

        def run_trial(proc=row["process"]):
            try:
                box["value"] = proc.communicate("verify\n", timeout=33)
            except BaseException as exc:
                box["error"] = exc
            finally:
                done.set()

        thread = threading.Thread(target=run_trial, daemon=True)
        thread.start()
        while not done.wait(0.02):
            if cancel_event.is_set():
                proc = row["process"]
                worker_ref = getattr(proc, "worker", None)
                owner_proc = getattr(proc, "_owner_proc", None)
                if worker_ref is not None and (owner_proc is None or worker_ref.proc is owner_proc):
                    worker_ref.close()
                else:
                    close_proc(proc)
                row["trial"] = {
                    "Status": "trial cancelled",
                    "Milliseconds": round((time.monotonic() - started) * 1000),
                    "Requested": 0,
                    "Detail": "Cancelled by user",
                }
                if on_progress:
                    on_progress(row)
                return
        elapsed_ms = round((time.monotonic() - started) * 1000)
        if "error" in box:
            exc = box["error"]
            if not isinstance(exc, (subprocess.TimeoutExpired, TimeoutError, ValueError, TypeError, OSError, RuntimeError)):
                raise exc
            trial = inconclusive_trial(exc, elapsed_ms)
        else:
            output, _ = box["value"]
            try:
                trial = parse_trial(output, elapsed_ms)
            except (json.JSONDecodeError, ValueError, TypeError) as exc:
                trial = inconclusive_trial(exc, elapsed_ms)
        row["trial"] = trial
        if on_progress:
            on_progress(row)
        if trial["Status"] == "piece verified":
            break
