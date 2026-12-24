"""Localhost-only qBittorrent Web API client with strict route guards."""
from __future__ import annotations

import http.cookiejar
import json
import secrets
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import (
    HTTPCookieProcessor,
    HTTPRedirectHandler,
    ProxyHandler,
    Request,
    build_opener,
)

_READ_ROUTES = frozenset({
    "app/version",
    "app/preferences",
    "search/plugins",
    "search/results",
    "torrents/info",
    "torrents/pieceStates",
    "torrents/trackers",
    "torrents/webseeds",
    "sync/torrentPeers",
    "torrents/saveMetadata",
    "transfer/info",
})
_MAX_RESPONSE_BYTES = 8 * 1024 * 1024


class AuthError(RuntimeError):
    """Raised when qBittorrent rejects a request with HTTP 401 or 403."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def validate_port(raw) -> int:
    """Parse a TCP port strictly in 1..65535."""
    if isinstance(raw, bool):
        raise ValueError(f"Invalid qBittorrent port {raw!r}; expected an integer from 1 to 65535.")
    if isinstance(raw, int):
        port = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if not text or not text.isascii() or not text.isdigit():
            raise ValueError(f"Invalid qBittorrent port {raw!r}; expected an integer from 1 to 65535.")
        port = int(text)
    else:
        raise ValueError(f"Invalid qBittorrent port {raw!r}; expected an integer from 1 to 65535.")
    if not 1 <= port <= 65535:
        raise ValueError(f"Invalid qBittorrent port {raw!r}; expected an integer from 1 to 65535.")
    return port


class Client:
    def __init__(self, port):
        self.port = validate_port(port)
        self.origin = f"http://127.0.0.1:{self.port}"
        self.http = build_opener(
            ProxyHandler({}),
            NoRedirect(),
            HTTPCookieProcessor(http.cookiejar.CookieJar()),
        )
        self.last_search_truncated = False

    def call(self, route: str, **values) -> bytes:
        read = route in _READ_ROUTES
        query = urlencode(values)
        url = self.origin + "/api/v2/" + route
        if read and query:
            url += "?" + query
        headers = {"Referer": self.origin + "/"}
        if not read:
            headers["Origin"] = self.origin
        req = Request(url, None if read else query.encode(), headers=headers)
        try:
            with self.http.open(req, timeout=8) as response:
                data = response.read(_MAX_RESPONSE_BYTES + 1)
        except HTTPError as exc:
            if exc.code in (401, 403):
                raise AuthError(f"qBittorrent authentication required (HTTP {exc.code})") from exc
            raise
        if len(data) > _MAX_RESPONSE_BYTES:
            raise ValueError("qBittorrent response too large")
        return data

    def check_network(self) -> None:
        p = json.loads(self.call("app/preferences"))
        if type(p.get("encryption")) is not int or p["encryption"] not in (0, 2):
            raise ValueError(
                "Direct checks need permission for unencrypted peer connections. "
                "qBittorrent requires encryption or its encryption setting is unknown."
            )
        if type(p.get("bittorrent_protocol")) is not int or p["bittorrent_protocol"] not in (0, 1):
            raise ValueError(
                "Direct checks use TCP. qBittorrent is set to µTP only or its transport setting is unknown."
            )
        if (
            p.get("proxy_type") != "None"
            or p.get("current_network_interface") != ""
            or p.get("current_interface_address") != ""
            or p.get("i2p_enabled") is not False
            or p.get("dht") is not True
        ):
            raise ValueError(
                "Direct peer checks require unrestricted interface and address, "
                "no proxy or I2P, and DHT enabled. Your settings were preserved."
            )

    def add_metadata(self, metadata: bytes, **fields) -> bytes:
        boundary = secrets.token_hex(24)
        parts = [
            f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
            for key, value in fields.items()
        ]
        parts.extend([
            f'--{boundary}\r\nContent-Disposition: form-data; name="torrents"; filename="checked.torrent"\r\n'
            'Content-Type: application/x-bittorrent\r\n\r\n'.encode(),
            metadata,
            f'\r\n--{boundary}--\r\n'.encode(),
        ])
        req = Request(
            self.origin + "/api/v2/torrents/add",
            b"".join(parts),
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Origin": self.origin,
                "Referer": self.origin + "/",
            },
        )
        try:
            with self.http.open(req, timeout=8) as response:
                return response.read(1 << 20)
        except HTTPError as exc:
            if exc.code in (401, 403):
                raise AuthError(f"qBittorrent authentication required (HTTP {exc.code})") from exc
            raise

    def search(self, query: str, cancel_event=None) -> list[dict]:
        self.last_search_truncated = False
        job = json.loads(self.call("search/start", pattern=query, plugins="enabled", category="all"))["id"]
        try:
            end = time.monotonic() + 45
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("Search cancelled")
                page = json.loads(self.call("search/results", id=job, limit=500))
                results = page["results"]
                if page["status"] == "Stopped" or time.monotonic() >= end:
                    self.last_search_truncated = len(results) >= 500
                    return results
                if cancel_event is not None:
                    if cancel_event.wait(0.4):
                        raise InterruptedError("Search cancelled")
                else:
                    time.sleep(0.4)
        finally:
            try:
                self.call("search/stop", id=job)
            except Exception:
                pass
            try:
                self.call("search/delete", id=job)
            except Exception:
                pass


def add_message(response: bytes) -> str:
    if response.strip() in (b"", b"Ok."):
        return "Sent to qBittorrent stopped."
    try:
        result = json.loads(response)
    except (ValueError, TypeError):
        return "qBittorrent declined the result."
    if not isinstance(result, dict):
        return "qBittorrent declined the result."
    if result.get("error"):
        return "qBittorrent declined the result."
    failure = result.get("failure_count")
    success = result.get("success_count", 0)
    pending = result.get("pending_count", 0)
    success_ok = type(success) is int and success >= 1
    pending_ok = type(pending) is int and pending >= 1
    if failure is None:
        if success_ok:
            return "qBittorrent accepted the stopped add request."
        return "qBittorrent declined the result."
    if type(failure) is int and failure == 0 and (success_ok or pending_ok):
        return "qBittorrent accepted the stopped add request."
    return "qBittorrent declined the result."
