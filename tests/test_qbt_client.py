import io
import json
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from thc.qbt_client import AuthError, Client, NoRedirect, add_message, validate_port


class HeadlessImportTests(unittest.TestCase):
    def test_thc_package_and_scripts_import_without_tkinter(self):
        code = (
            "import sys; sys.modules['tkinter'] = None; "
            "import thc, thc.paths, thc.qbt_client, thc.ranking, thc.shortlist, thc.worker_client; "
            "sys.path.insert(0, 'scripts'); "
            "import metadata_probe, field_reference; "
            "print('HEADLESS_OK')"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-c", code],
            cwd=str(_ROOT),
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("HEADLESS_OK", proc.stdout)


class ValidatePortTests(unittest.TestCase):
    def test_valid_ports(self):
        for raw, expected in ((1, 1), (8080, 8080), ("8080", 8080), (" 65535 ", 65535)):
            with self.subTest(raw=raw):
                self.assertEqual(validate_port(raw), expected)

    def test_invalid_ports(self):
        for raw in (0, -1, 65536, True, False, "", "abc", 80.5, "+8080", None):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    validate_port(raw)


class ClientTests(unittest.TestCase):
    def _http_error(self, code):
        return HTTPError("http://127.0.0.1:8080/api/v2/test", code, "err", {}, io.BytesIO(b""))

    def test_post_requests_send_origin_and_referer_headers(self):
        client = Client(8080)
        captured = []

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, limit=-1):
                return b"Ok."

        def fake_open(req, timeout=8):
            captured.append(req)
            return FakeResp()

        client.http = Mock(open=fake_open)
        client.call("search/start", pattern="test", plugins="enabled", category="all")
        client.add_metadata(b"d4:infodee", stopped="true")
        self.assertEqual(len(captured), 2)
        for req in captured:
            self.assertEqual(req.get_header("Origin"), "http://127.0.0.1:8080")
            self.assertEqual(req.get_header("Referer"), "http://127.0.0.1:8080/")

    def test_auth_errors_vs_connection_errors(self):
        client = Client(8080)
        for code in (401, 403):
            with self.subTest(code=code):
                client.http = Mock(open=Mock(side_effect=self._http_error(code)))
                with self.assertRaises(AuthError):
                    client.call("app/version")
        client.http = Mock(open=Mock(side_effect=self._http_error(500)))
        with self.assertRaises(HTTPError) as ctx:
            client.call("app/version")
        self.assertNotIsInstance(ctx.exception, AuthError)

        client.http = Mock(open=Mock(side_effect=URLError("connection refused")))
        with self.assertRaises(URLError) as ctx2:
            client.call("app/version")
        self.assertNotIsInstance(ctx2.exception, AuthError)

        client.http = Mock(open=Mock(side_effect=OSError("network down")))
        with self.assertRaises(OSError) as ctx3:
            client.call("app/version")
        self.assertNotIsInstance(ctx3.exception, AuthError)

    def test_search_sets_truncated_flag(self):
        client = Client(8080)
        results = [{"fileName": f"r{i}"} for i in range(500)]
        client.call = Mock(side_effect=[
            json.dumps({"id": 7}).encode(),
            json.dumps({"status": "Stopped", "results": results}).encode(),
            b"",
            b"",
        ])
        got = client.search("ubuntu")
        self.assertEqual(len(got), 500)
        self.assertTrue(client.last_search_truncated)

        client.call = Mock(side_effect=[
            json.dumps({"id": 8}).encode(),
            json.dumps({"status": "Stopped", "results": results[:3]}).encode(),
            b"",
            b"",
        ])
        got = client.search("ubuntu")
        self.assertEqual(len(got), 3)
        self.assertFalse(client.last_search_truncated)

    def test_search_cancel_and_isolated_cleanup(self):
        client = Client(8080)
        cancel = threading.Event()
        calls = []

        def fake_call(route, **values):
            calls.append(route)
            if route == "search/start":
                return json.dumps({"id": 9}).encode()
            if route == "search/results":
                cancel.set()
                return json.dumps({"status": "Running", "results": []}).encode()
            if route == "search/stop":
                raise OSError("stop failed")
            if route == "search/delete":
                raise OSError("delete failed")
            raise AssertionError(route)

        client.call = fake_call
        with self.assertRaises(InterruptedError):
            client.search("ubuntu", cancel_event=cancel)
        self.assertIn("search/stop", calls)
        self.assertIn("search/delete", calls)

        calls.clear()

        def ok_with_broken_cleanup(route, **values):
            calls.append(route)
            if route == "search/start":
                return json.dumps({"id": 10}).encode()
            if route == "search/results":
                return json.dumps({"status": "Stopped", "results": [{"fileName": "ok"}]}).encode()
            raise RuntimeError("cleanup boom")

        client.call = ok_with_broken_cleanup
        rows = client.search("ok")
        self.assertEqual(rows, [{"fileName": "ok"}])
        self.assertEqual(calls, ["search/start", "search/results", "search/stop", "search/delete"])

    def test_route_guard_preserved(self):
        prefs = {
            "proxy_type": "None",
            "current_network_interface": "",
            "current_interface_address": "",
            "dht": True,
            "i2p_enabled": False,
            "encryption": 0,
            "bittorrent_protocol": 0,
        }
        client = Client(8080)
        client.call = Mock(return_value=json.dumps(prefs))
        client.check_network()
        for patch_fields in (
            {"proxy_type": "SOCKS5"},
            {"current_network_interface": "tun0"},
            {"current_interface_address": "127.0.0.1"},
            {"dht": False},
            {"i2p_enabled": True},
            {"encryption": 1},
            {"bittorrent_protocol": 2},
        ):
            client.call.return_value = json.dumps(prefs | patch_fields)
            with self.assertRaises(ValueError):
                client.check_network()


class AddMessageTests(unittest.TestCase):
    def test_omitted_failure_count_requires_success_count(self):
        self.assertEqual(add_message(b""), "Sent to qBittorrent stopped.")
        self.assertEqual(add_message(b"Ok."), "Sent to qBittorrent stopped.")
        self.assertEqual(add_message(json.dumps({"success_count": 1}).encode()), "qBittorrent accepted the stopped add request.")
        self.assertEqual(
            add_message(json.dumps({"failure_count": 0, "success_count": 1}).encode()),
            "qBittorrent accepted the stopped add request.",
        )
        self.assertEqual(
            add_message(json.dumps({"failure_count": 0, "pending_count": 1}).encode()),
            "qBittorrent accepted the stopped add request.",
        )
        for bad in (
            json.dumps({"pending_count": 1}).encode(),
            json.dumps({"failure_count": 1, "success_count": 1}).encode(),
            json.dumps({"success_count": 0}).encode(),
            json.dumps({"success_count": 1, "error": "boom"}).encode(),
            json.dumps({}).encode(),
            b"Fails.",
        ):
            with self.subTest(bad=bad):
                self.assertEqual(add_message(bad), "qBittorrent declined the result.")


class NoRedirectTests(unittest.TestCase):
    def test_blocks_redirects(self):
        self.assertIsNone(NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://evil.invalid"))


class PublicHttpsFetchTests(unittest.TestCase):
    def test_is_public_unicast_blocks_special_and_non_global_ranges(self):
        from thc.worker_client import is_public_unicast

        blocked = (
            "127.0.0.1",
            "169.254.169.254",
            "10.0.0.1",
            "172.16.0.1",
            "192.168.1.1",
            "100.64.0.1",
            "192.0.0.1",
            "192.0.2.1",
            "198.18.0.1",
            "198.51.100.1",
            "203.0.113.1",
            "0.0.0.1",
            "240.0.0.1",
            "224.0.0.1",
            "::1",
            "::",
            "::ffff:127.0.0.1",
            "::ffff:10.0.0.1",
            "fe80::1",
            "fc00::1",
            "64:ff9b::1.1.1.1",
            "2001::1",
            "2001:2::1",
            "2001:3::1",
            "2001:10::1",
            "2001:20::1",
            "2001:30::1",
            "2001:db8::1",
            "2002::1",
            "3fff::1",
            "not-an-ip",
        )
        for ip in blocked:
            with self.subTest(ip=ip):
                self.assertFalse(is_public_unicast(ip))

        for ip in ("1.1.1.1", "93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946", "::ffff:1.1.1.1"):
            with self.subTest(ip=ip):
                self.assertTrue(is_public_unicast(ip))

    def _fake_tls_socket(self, chunks):
        import socket

        class FakeSock:
            def __init__(self, parts):
                self._parts = list(parts)
                self.sent = bytearray()
                self.timeouts = []

            def settimeout(self, t):
                self.timeouts.append(t)

            def sendall(self, data):
                self.sent.extend(data)

            def recv(self, n):
                if not self._parts:
                    return b""
                item = self._parts.pop(0)
                if callable(item):
                    return item()
                return item

            def close(self):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.close()
                return False

        return FakeSock(chunks), socket.AF_INET

    def test_rejects_bad_urls_and_mixed_dns_without_connecting(self):
        from thc.worker_client import fetch_public_https_torrent

        bad_urls = (
            "http://example.com/a.torrent",
            "https://user:pass@example.com/a.torrent",
            "https://example.com/a.torrent#frag",
            "https://example.com/a.torrent\r\nX: y",
            "https://example.com:0/a.torrent",
            "https://example.com:70000/a.torrent",
            "https:///a.torrent",
            "https://example.com/a b.torrent",
        )
        for url in bad_urls:
            with self.subTest(url=url):
                with patch("thc.worker_client.socket.create_connection", side_effect=AssertionError("must not connect")):
                    with self.assertRaises(ValueError):
                        fetch_public_https_torrent(url)

        import socket
        mixed = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443)),
        ]
        with patch("thc.worker_client.socket.getaddrinfo", return_value=mixed), \
                patch("thc.worker_client.socket.create_connection", side_effect=AssertionError("must not connect")):
            with self.assertRaises(ValueError):
                fetch_public_https_torrent("https://example.com/a.torrent")

        for ip in ("127.0.0.1", "169.254.169.254", "10.0.0.1", "::1", "64:ff9b::1.1.1.1", "3fff::1"):
            with self.subTest(resolved=ip):
                fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
                infos = [(fam, socket.SOCK_STREAM, 6, "", (ip, 443))]
                with patch("thc.worker_client.socket.getaddrinfo", return_value=infos), \
                        patch("thc.worker_client.socket.create_connection", side_effect=AssertionError("must not connect")):
                    with self.assertRaises(ValueError):
                        fetch_public_https_torrent("https://example.com/a.torrent")

    def test_enforces_deadline_and_rejects_gzip_and_redirects(self):
        from thc.worker_client import fetch_public_https_torrent
        import socket

        infos = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

        # Slowloris: wall-clock deadline expires even though each recv succeeds quickly.
        clock = [0.0]

        def slow_chunk():
            clock[0] += 0.6
            return b"a"

        slow_sock, _ = self._fake_tls_socket([
            b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n",
            slow_chunk,
            slow_chunk,
            slow_chunk,
        ])
        fake_ctx = Mock()
        fake_ctx.wrap_socket.return_value = slow_sock
        with patch("thc.worker_client.socket.getaddrinfo", return_value=infos), \
                patch("thc.worker_client.socket.create_connection", return_value=Mock()), \
                patch("thc.worker_client.ssl.create_default_context", return_value=fake_ctx), \
                patch("thc.worker_client.time.monotonic", side_effect=lambda: clock[0]):
            with self.assertRaises((TimeoutError, OSError)):
                fetch_public_https_torrent("https://example.com/a.torrent", deadline_seconds=1.0)

        # Content-Encoding: gzip must be rejected.
        gzip_sock, _ = self._fake_tls_socket([b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\n\r\nabc"])
        fake_ctx.wrap_socket.return_value = gzip_sock
        with patch("thc.worker_client.socket.getaddrinfo", return_value=infos), \
                patch("thc.worker_client.socket.create_connection", return_value=Mock()), \
                patch("thc.worker_client.ssl.create_default_context", return_value=fake_ctx):
            with self.assertRaises(ValueError):
                fetch_public_https_torrent("https://example.com/a.torrent")

        # 302 redirect must be rejected.
        redir_sock, _ = self._fake_tls_socket([b"HTTP/1.1 302 Found\r\nLocation: https://127.0.0.1/\r\n\r\n"])
        fake_ctx.wrap_socket.return_value = redir_sock
        with patch("thc.worker_client.socket.getaddrinfo", return_value=infos), \
                patch("thc.worker_client.socket.create_connection", return_value=Mock()), \
                patch("thc.worker_client.ssl.create_default_context", return_value=fake_ctx):
            with self.assertRaises(ValueError):
                fetch_public_https_torrent("https://example.com/a.torrent")

        # Valid chunked response succeeds and sends Accept-Encoding: identity.
        ok_sock, _ = self._fake_tls_socket([
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n",
            b"5\r\nhello\r\n5\r\nworld\r\n0\r\n\r\n",
        ])
        fake_ctx.wrap_socket.return_value = ok_sock
        with patch("thc.worker_client.socket.getaddrinfo", return_value=infos), \
                patch("thc.worker_client.socket.create_connection", return_value=Mock()) as conn, \
                patch("thc.worker_client.ssl.create_default_context", return_value=fake_ctx):
            body = fetch_public_https_torrent("https://example.com/a.torrent")
        self.assertEqual(body, b"helloworld")
        self.assertEqual(conn.call_args.args[0], ("93.184.216.34", 443))
        self.assertIn(b"Accept-Encoding: identity\r\n", ok_sock.sent)
        self.assertIn(b"Host: example.com\r\n", ok_sock.sent)
