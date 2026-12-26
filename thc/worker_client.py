"""Local JSON pipe transport (v1) and comparison orchestration for the Go worker."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import ssl
import stat
import subprocess
import tempfile
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from . import paths
from .ranking import (
    merged_metadata,
    normalize_url_scheme,
    provider_fields,
    rank,
    trial_candidates,
)

merge_metadata = merged_metadata

_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
_STATUS_LINE_RE = re.compile(rb"^HTTP/1\.[01] (\d{3})(?: .*)?$")
_STDERR_TAIL_BYTES = 4096
_MAX_TORRENT_BYTES = 2 << 20
_MAX_WORKER_LINE_BYTES = 1 << 20
_MAX_HEADER_BYTES = 64 << 10
_MAX_CHUNK_LINE_BYTES = 4096
_MAX_BENCODE_DEPTH = 64

_NON_PUBLIC_V4 = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "0.0.0.0/8",
        "100.64.0.0/10",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "240.0.0.0/4",
    )
)
_IPV6_GLOBAL_UNICAST = ipaddress.ip_network("2000::/3")
_NON_PUBLIC_V6 = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "2001::/32",
        "2001:2::/48",
        "2001:3::/32",
        "2001:10::/28",
        "2001:20::/28",
        "2001:30::/28",
        "2001:db8::/32",
        "2002::/16",
        "3fff::/20",
    )
)


def is_public_unicast(ip_str: str) -> bool:
    """Return True iff ip_str is a globally routable public unicast address."""
    if not isinstance(ip_str, str) or not ip_str:
        return False
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.scope_id is not None:
            return False
        if addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
    if (
        not addr.is_global
        or addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_unspecified
        or addr.is_reserved
    ):
        return False
    if isinstance(addr, ipaddress.IPv4Address):
        return not any(addr in net for net in _NON_PUBLIC_V4)
    return addr in _IPV6_GLOBAL_UNICAST and not any(addr in net for net in _NON_PUBLIC_V6)


def _read_bencode_int_prefix(data: bytes, pos: int, end_byte: int) -> tuple[int, int] | None:
    end = data.find(bytes([end_byte]), pos)
    if end == -1 or end == pos:
        return None
    raw = data[pos:end]
    if not raw.isdigit():
        return None
    if len(raw) > 1 and raw[0:1] == b"0":
        return None
    return int(raw), end + 1


def _skip_bencode(data: bytes, start: int, max_depth: int = _MAX_BENCODE_DEPTH) -> int | None:
    """Iteratively advance past one well-formed bencode item; return end offset or None."""
    n = len(data)
    # Stack entries: (kind, seen_keys_or_none, expecting_key)
    # kind is 'l' or 'd'.
    stack: list[list] = []
    pos = start
    while True:
        if stack and stack[-1][0] == "d" and stack[-1][2]:
            if pos >= n:
                return None
            if data[pos : pos + 1] == b"e":
                pos += 1
                stack.pop()
                if not stack:
                    return pos
                continue
            parsed_len = _read_bencode_int_prefix(data, pos, ord(":"))
            if parsed_len is None:
                return None
            length, pos = parsed_len
            if pos + length > n:
                return None
            key = data[pos : pos + length]
            pos += length
            if key in stack[-1][1]:
                return None
            stack[-1][1].add(key)
            stack[-1][2] = False
        elif stack and stack[-1][0] == "l":
            if pos >= n:
                return None
            if data[pos : pos + 1] == b"e":
                pos += 1
                stack.pop()
                if not stack:
                    return pos
                continue

        if pos >= n:
            return None
        tag = data[pos : pos + 1]
        if tag == b"i":
            pos += 1
            end = data.find(b"e", pos)
            if end == -1 or end == pos:
                return None
            raw = data[pos:end]
            if raw.startswith(b"-"):
                digits = raw[1:]
                if not digits or not digits.isdigit() or digits.startswith(b"0"):
                    return None
            else:
                if not raw.isdigit() or (len(raw) > 1 and raw.startswith(b"0")):
                    return None
            pos = end + 1
        elif tag == b"l":
            if len(stack) >= max_depth:
                return None
            pos += 1
            stack.append(["l", None, False])
            continue
        elif tag == b"d":
            if len(stack) >= max_depth:
                return None
            pos += 1
            stack.append(["d", set(), True])
            continue
        elif b"0" <= tag <= b"9":
            parsed_len = _read_bencode_int_prefix(data, pos, ord(":"))
            if parsed_len is None:
                return None
            length, pos = parsed_len
            if pos + length > n:
                return None
            pos += length
        else:
            return None

        if stack and stack[-1][0] == "d":
            stack[-1][2] = True
        if not stack:
            return pos


def _parse_top_level_dict_spans(data: bytes) -> dict[bytes, tuple[int, int]] | None:
    """Return {key: (val_start, val_end)} for a well-formed bencoded top-level dict."""
    n = len(data)
    if n < 2 or data[0:1] != b"d":
        return None
    spans: dict[bytes, tuple[int, int]] = {}
    pos = 1
    while pos < n:
        if data[pos : pos + 1] == b"e":
            return spans if pos + 1 == n else None
        parsed_len = _read_bencode_int_prefix(data, pos, ord(":"))
        if parsed_len is None:
            return None
        length, pos = parsed_len
        if pos + length > n:
            return None
        key = data[pos : pos + length]
        pos += length
        if key in spans:
            return None
        val_start = pos
        val_end = _skip_bencode(data, val_start)
        if val_end is None:
            return None
        spans[key] = (val_start, val_end)
        pos = val_end
    return None


def _top_level_dict_keys(data: bytes) -> set[bytes] | None:
    spans = _parse_top_level_dict_spans(data)
    return set(spans.keys()) if spans is not None else None


def extract_minimal_torrent(data: bytes) -> bytes:
    """Validate bencode structure and return a minimal torrent containing only the info dict."""
    spans = _parse_top_level_dict_spans(data)
    if spans is None or b"info" not in spans:
        raise ValueError("Invalid torrent metadata: missing or malformed info dict")
    val_start, val_end = spans[b"info"]
    if data[val_start : val_start + 1] != b"d":
        raise ValueError("Invalid torrent metadata: info entry must be a dictionary")
    return b"d4:info" + data[val_start:val_end] + b"e"


def _read_exact_with_deadline(sock, buf: bytearray, count: int, max_bytes: int, remaining) -> bytes:
    if count > max_bytes:
        raise ValueError("Torrent metadata exceeds 2 MiB")
    while len(buf) < count:
        sock.settimeout(remaining())
        chunk = sock.recv(min(16384, max(4096, count - len(buf))))
        if not chunk:
            raise ValueError("Truncated HTTP response body")
        buf.extend(chunk)
    out = bytes(buf[:count])
    del buf[:count]
    return out


def _read_chunked_body(sock, initial: bytes, max_bytes: int, remaining) -> bytes:
    buf = bytearray(initial)
    decoded = bytearray()
    max_raw = max_bytes + _MAX_HEADER_BYTES
    raw_seen = len(buf)

    def fill() -> None:
        nonlocal raw_seen
        sock.settimeout(remaining())
        chunk = sock.recv(16384)
        if not chunk:
            raise ValueError("Truncated chunked HTTP response")
        raw_seen += len(chunk)
        if raw_seen > max_raw:
            raise ValueError("Torrent metadata exceeds 2 MiB")
        buf.extend(chunk)

    while True:
        while True:
            idx = buf.find(b"\r\n")
            if idx != -1:
                break
            if len(buf) > _MAX_CHUNK_LINE_BYTES:
                raise ValueError("HTTP chunk header exceeds limit")
            fill()
        size_line = bytes(buf[:idx]).split(b";", 1)[0].strip()
        del buf[: idx + 2]
        if not size_line or not all(ch in b"0123456789abcdefABCDEF" for ch in size_line):
            raise ValueError("Invalid HTTP chunk size")
        size = int(size_line, 16)
        if size == 0:
            # Consume optional trailers ending in an empty CRLF line.
            trailer_bytes = 0
            while True:
                while True:
                    idx = buf.find(b"\r\n")
                    if idx != -1:
                        break
                    trailer_bytes += len(buf)
                    if trailer_bytes > _MAX_HEADER_BYTES:
                        raise ValueError("HTTP trailer exceeds limit")
                    fill()
                line = bytes(buf[:idx])
                del buf[: idx + 2]
                trailer_bytes += len(line) + 2
                if trailer_bytes > _MAX_HEADER_BYTES:
                    raise ValueError("HTTP trailer exceeds limit")
                if not line:
                    return bytes(decoded)
        if len(decoded) + size > max_bytes:
            raise ValueError("Torrent metadata exceeds 2 MiB")
        need = size + 2
        while len(buf) < need:
            fill()
        if buf[size : size + 2] != b"\r\n":
            raise ValueError("Malformed HTTP chunk terminator")
        decoded.extend(buf[:size])
        del buf[:need]


def fetch_public_https_torrent(
    url: str,
    max_bytes: int = _MAX_TORRENT_BYTES,
    deadline_seconds: float = 8.0,
) -> bytes:
    """Fetch an HTTPS torrent directly from validated public unicast IPs with a wall-clock deadline."""
    if not isinstance(url, str) or not url:
        raise ValueError("Expected a direct HTTPS torrent link")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch in (" ", "\t") for ch in url):
        raise ValueError("URL contains disallowed control or whitespace characters")
    if "#" in url:
        raise ValueError("URL fragments are not allowed")
    parsed = urlsplit(url)
    if parsed.scheme.lower() != "https":
        raise ValueError("Expected a direct HTTPS torrent link")
    host = parsed.hostname
    if not host:
        raise ValueError("URL is missing a hostname")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URL credentials are not allowed")
    if parsed.fragment != "":
        raise ValueError("URL fragments are not allowed")
    port = parsed.port
    if port is None:
        port = 443
    elif not 1 <= port <= 65535:
        raise ValueError("URL port is out of range")

    target = parsed.path or "/"
    if not target.startswith("/"):
        raise ValueError("Invalid URL path")
    if parsed.query:
        target += "?" + parsed.query
    host_header = f"[{host}]" if ":" in host else host
    if port != 443:
        host_header = f"{host_header}:{port}"
    try:
        request_bytes = (
            f"GET {target} HTTP/1.1\r\n"
            f"Host: {host_header}\r\n"
            "User-Agent: torrent-healthchecker\r\n"
            "Accept-Encoding: identity\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("ascii")
    except UnicodeEncodeError as exc:
        raise ValueError("HTTPS URL must contain only ASCII characters") from exc

    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not infos:
        raise ValueError(f"Host did not resolve to any addresses: {host}")
    ips: list[str] = []
    for info in infos:
        ip_str = info[4][0]
        if not is_public_unicast(ip_str):
            raise ValueError(f"Refusing to connect to non-public address for {host}")
        if ip_str not in ips:
            ips.append(ip_str)

    deadline = time.monotonic() + deadline_seconds

    def remaining() -> float:
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError("HTTPS fetch exceeded deadline")
        return rem

    raw_sock = None
    last_err: OSError | None = None
    for ip_str in ips:
        try:
            raw_sock = socket.create_connection((ip_str, port), timeout=remaining())
            break
        except TimeoutError:
            raise
        except OSError as exc:
            last_err = exc
    if raw_sock is None:
        raise last_err if last_err is not None else OSError(f"Could not connect to {host}")

    ssl_ctx = ssl.create_default_context()
    ssl_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        raw_sock.settimeout(remaining())
        tls_sock = ssl_ctx.wrap_socket(raw_sock, server_hostname=host)
    except BaseException:
        try:
            raw_sock.close()
        except OSError:
            pass
        raise

    with tls_sock:
        tls_sock.settimeout(remaining())
        tls_sock.sendall(request_bytes)
        buf = bytearray()
        while True:
            sep = buf.find(b"\r\n\r\n")
            if sep != -1:
                break
            if len(buf) > _MAX_HEADER_BYTES:
                raise ValueError("HTTP response headers exceed limit")
            tls_sock.settimeout(remaining())
            chunk = tls_sock.recv(4096)
            if not chunk:
                raise ValueError("Incomplete HTTP response headers")
            buf.extend(chunk)
        if sep > _MAX_HEADER_BYTES:
            raise ValueError("HTTP response headers exceed limit")

        header_block = bytes(buf[:sep])
        body_start = bytes(buf[sep + 4 :])
        lines = header_block.split(b"\r\n")
        status_match = _STATUS_LINE_RE.match(lines[0])
        if not status_match:
            raise ValueError("Malformed HTTP status line")
        status_code = int(status_match.group(1))
        if 300 <= status_code < 400:
            raise ValueError(f"Redirects are not allowed (HTTP {status_code})")
        if status_code != 200:
            raise ValueError(f"Unexpected HTTP status {status_code}")

        content_length: int | None = None
        is_chunked = False
        for line in lines[1:]:
            if not line or line[0:1] in (b" ", b"\t") or b":" not in line:
                raise ValueError("Malformed HTTP header line")
            name_raw, val_raw = line.split(b":", 1)
            name = name_raw.decode("ascii").lower()
            value = val_raw.decode("latin-1").strip()
            if name == "content-encoding":
                if value.lower() != "identity":
                    raise ValueError(f"Unsupported Content-Encoding: {value}")
            elif name == "transfer-encoding":
                if value.lower() != "chunked" or is_chunked:
                    raise ValueError(f"Unsupported Transfer-Encoding: {value}")
                is_chunked = True
            elif name == "content-length":
                if not value.isascii() or not value.isdigit():
                    raise ValueError("Malformed Content-Length header")
                parsed_len = int(value)
                if content_length is not None and content_length != parsed_len:
                    raise ValueError("Conflicting Content-Length headers")
                if parsed_len > max_bytes:
                    raise ValueError("Torrent metadata exceeds 2 MiB")
                content_length = parsed_len

        if is_chunked and content_length is not None:
            raise ValueError("Invalid HTTP response with both Transfer-Encoding and Content-Length")
        if is_chunked:
            return _read_chunked_body(tls_sock, body_start, max_bytes, remaining)
        if content_length is not None:
            if len(body_start) > content_length:
                raise ValueError("Unexpected extra bytes after Content-Length")
            return _read_exact_with_deadline(tls_sock, bytearray(body_start), content_length, max_bytes, remaining)

        if len(body_start) > max_bytes:
            raise ValueError("Torrent metadata exceeds 2 MiB")
        body = bytearray(body_start)
        while True:
            tls_sock.settimeout(remaining())
            chunk = tls_sock.recv(16384)
            if not chunk:
                break
            if len(body) + len(chunk) > max_bytes:
                raise ValueError("Torrent metadata exceeds 2 MiB")
            body.extend(chunk)
        return bytes(body)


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
            while True:
                line = proc.stdout.readline(_MAX_WORKER_LINE_BYTES)
                if not line:
                    break
                if len(line) >= _MAX_WORKER_LINE_BYTES and not line.endswith("\n"):
                    raise ValueError("Worker response line exceeds limit")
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
        # Fetch directly from validated public IPs with TLS >= 1.2 and a wall-clock deadline.
        data = fetch_public_https_torrent(url, max_bytes=_MAX_TORRENT_BYTES)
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
        data = _read_validated_cached_torrent(cached)
        if data is not None:
            # Pin the bytes across identification, sampling and adding to the client.
            path = Path(folder) / f"{number}.torrent"
            path.write_bytes(data)
            with_metadata = args + ["-torrent", str(path)]
            try:
                validated_key = _identify_args(with_metadata, worker=worker)
            except (OSError, ValueError, RuntimeError, TimeoutError):
                return args, key
            if validated_key == key:
                args = with_metadata
    return args, key


def _read_validated_cached_torrent(cached: Path) -> bytes | None:
    """Safely read a regular cached .torrent file containing only the outer 'info' key."""
    try:
        lstat_info = os.lstat(cached)
    except OSError:
        return None
    if stat.S_ISLNK(lstat_info.st_mode) or not stat.S_ISREG(lstat_info.st_mode):
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(cached, flags)
    except OSError:
        return None
    close_fd = True
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_TORRENT_BYTES:
            return None
        with os.fdopen(fd, "rb") as cache_file:
            close_fd = False
            data = cache_file.read(_MAX_TORRENT_BYTES + 1)
    except OSError:
        return None
    finally:
        if close_fd:
            try:
                os.close(fd)
            except OSError:
                pass
    if len(data) > _MAX_TORRENT_BYTES:
        return None
    if _top_level_dict_keys(data) != {b"info"}:
        return None
    return data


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
