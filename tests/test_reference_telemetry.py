import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from field_reference import observe


class NativeObservationTests(unittest.TestCase):
    def test_optional_probes_are_independent_and_unknown_bytes_stay_unknown(self):
        cases = (
            ("failed", "connected", False, "peer connected; byte count unknown", None),
            ("missing", "connected", False, "peer connected; byte count unknown", None),
            ("zero", "connected", False, "connected with zero observed bytes", 0),
            ("positive", "failed", False, "partial transfer", 3),
            ("failed", "failed", True, "piece verified", None),
        )
        for info_mode, peer_mode, verified, expected, expected_bytes in cases:
            with self.subTest(info=info_mode, peers=peer_mode, verified=verified):
                clock, calls = [0], []
                info_count = 0

                def call(route, **values):
                    nonlocal info_count
                    calls.append(route)
                    if route == "torrents/info":
                        info_count += 1
                        if info_count == 1:
                            return "[]"
                        current = dict(hash="fixture", state="stoppedDL", completed=0,
                                       dl_limit=32768, total_size=4)
                        if info_count > 2:
                            if info_mode == "failed":
                                raise OSError("Torrent info unavailable")
                            if info_mode == "zero":
                                current["downloaded"] = 0
                            if info_mode == "positive":
                                current["downloaded"] = 3
                        return json.dumps([current])
                    if route == "sync/torrentPeers":
                        if peer_mode == "failed":
                            raise OSError("Peer list unavailable")
                        return json.dumps({"peers":{"peer":{"connection":"BT"}}})
                    if route == "torrents/pieceStates":
                        return "[2]" if verified else "[0]"
                    return "Ok."

                client = Mock()
                client.call.side_effect = call
                with patch("field_reference.add_result"), \
                        patch("field_reference.time.monotonic", side_effect=lambda:clock[0]), \
                        patch("field_reference.time.sleep", side_effect=lambda n:clock.__setitem__(0, clock[0]+n)):
                    result = observe(client, [{}], ["fixture"], "test", window=.5)["fixture"]
                self.assertIn("sync/torrentPeers", calls)
                self.assertEqual(result["native_observation"], expected)
                self.assertEqual(result["downloaded_bytes"], expected_bytes)
                self.assertEqual(result["telemetry_samples"] == 0, expected_bytes is None)
                client.call.assert_any_call("torrents/stop", hashes="fixture")

    def test_native_timeout_explains_observed_progress(self):
        cases = (
            (0, 0, False, "no observed connection"),
            (1, 0, False, "connected with zero observed bytes"),
            (1, 3, False, "partial transfer"),
            (0, None, False, "telemetry unavailable"),
            (None, 0, False, "telemetry unavailable"),
            (None, 3, False, "partial transfer"),
            (-1, 0, False, "no observed connection"),
            (1, 4, True, "piece verified"),
        )
        for connected, downloaded, complete, expected in cases:
            with self.subTest(expected=expected):
                clock = [0]
                info_calls = [0]

                def call(route, **values):
                    if route == "torrents/info":
                        info_calls[0] += 1
                        if info_calls[0] == 1:
                            return b"[]"
                        return json.dumps([dict(hash="fixture", state="stoppedDL", completed=0,
                            dl_limit=32768, total_size=4, downloaded=downloaded,
                            num_seeds=None if downloaded is None else connected, num_leechs=0)])
                    if route == "sync/torrentPeers":
                        if connected is None or downloaded is None:
                            raise OSError("Peer list unavailable")
                        return json.dumps({"peers": {"127.0.0.1:12": {"connection": "TCP"}} if connected is not None and connected > 0 else {}})
                    if route == "torrents/pieceStates":
                        return b"[2]" if complete else b"[0]"
                    return b"Ok."

                client = Mock()
                client.call.side_effect = call
                row = dict(trial={"Source": "peer", "Peer": "127.0.0.1:12"})
                with patch("field_reference.time.monotonic", side_effect=lambda: clock[0]), \
                        patch("field_reference.time.sleep", side_effect=lambda seconds: clock.__setitem__(0, clock[0]+seconds)), \
                        patch("field_reference.add_result"):
                    result = observe(client, [row], ["fixture"], "test", window=1, decision_started=0)["fixture"]
                self.assertEqual(result["native_observation"], expected)
                if connected and connected > 0:
                    self.assertEqual(result["helper_peer_match"], "match")
                    self.assertEqual(result["observed_transports"], ["TCP"])
                self.assertEqual(result["downloaded_bytes"], downloaded if downloaded is not None else None)
                client.call.assert_any_call("torrents/stop", hashes="fixture")

    def test_last_poll_piece_completion_recorded_before_timeout_break(self):
        clock = [0.0]
        info_calls = [0]

        def call(route, **values):
            if route == "torrents/info":
                info_calls[0] += 1
                if info_calls[0] == 1:
                    return b"[]"
                return json.dumps([dict(
                    hash="fixture", state="stoppedDL", completed=0,
                    dl_limit=32768, total_size=4, downloaded=4, num_seeds=1, num_leechs=0,
                )])
            if route == "sync/torrentPeers":
                return json.dumps({"peers": {"127.0.0.1:12": {"connection": "TCP"}}})
            if route == "torrents/pieceStates":
                clock[0] = 1.2
                return b"[2]"
            return b"Ok."

        client = Mock()
        client.call.side_effect = call
        with patch("field_reference.add_result"), \
                patch("field_reference.time.monotonic", side_effect=lambda: clock[0]), \
                patch("field_reference.time.sleep", side_effect=lambda n: clock.__setitem__(0, clock[0] + n)):
            result = observe(client, [{}], ["fixture"], "test", window=1.0, decision_started=0)["fixture"]

        self.assertEqual(result["first_piece_seconds"], 1.2)
        self.assertEqual(result["decision_to_first_piece_seconds"], 1.2)
        self.assertEqual(result["native_observation"], "piece verified")
        client.call.assert_any_call("torrents/stop", hashes="fixture")

    def test_case_insensitive_hash_matching_in_staging_and_telemetry(self):
        upper_hash = "ABCD" * 10
        lower_hash = upper_hash.lower()
        clock = [0.0]
        info_calls = [0]

        def call(route, **values):
            if route == "torrents/info":
                info_calls[0] += 1
                if info_calls[0] == 1:
                    return b"[]"
                return json.dumps([dict(
                    hash=lower_hash, state="stoppedDL", completed=0,
                    dl_limit=32768, total_size=4, downloaded=4, num_seeds=1, num_leechs=0,
                )])
            if route == "sync/torrentPeers":
                return json.dumps({"peers": {"127.0.0.1:12": {"connection": "TCP"}}})
            if route == "torrents/pieceStates":
                clock[0] = 0.25
                return b"[2]"
            return b"Ok."

        client = Mock()
        client.call.side_effect = call
        with patch("field_reference.add_result"), \
                patch("field_reference.time.monotonic", side_effect=lambda: clock[0]), \
                patch("field_reference.time.sleep", side_effect=lambda n: clock.__setitem__(0, clock[0] + n)):
            result = observe(client, [{}], [upper_hash], "test", window=1.0)[upper_hash]

        self.assertIsNone(result["telemetry_error"])
        self.assertEqual(result["native_observation"], "piece verified")

    def test_staging_failure_reports_dynamic_torrent_count(self):
        for count in (1, 3):
            hashes = [f"h{i}" for i in range(count)]
            with self.subTest(count=count):
                info_calls = [0]

                def call(route, **values):
                    if route == "torrents/info":
                        info_calls[0] += 1
                        return b"[]"
                    return b"Ok."

                client = Mock()
                client.call.side_effect = call
                with patch("field_reference.add_result"), patch("field_reference.time.sleep"):
                    with self.assertRaises(RuntimeError) as ctx:
                        observe(client, [{} for _ in hashes], hashes, "test", window=0.5)
                self.assertIn(f"expected {count} matching torrent(s)", str(ctx.exception))
                self.assertNotIn("both matching torrents", str(ctx.exception))

    def test_peer_list_failure_is_distinct_from_no_observed_connection(self):
        for peer_mode, expected in (("failed", "peer-list probe failed"), ("empty", "no observed connection")):
            with self.subTest(peer_mode=peer_mode):
                clock = [0.0]
                info_calls = [0]

                def call(route, **values):
                    if route == "torrents/info":
                        info_calls[0] += 1
                        if info_calls[0] == 1:
                            return b"[]"
                        return json.dumps([dict(
                            hash="fixture", state="stoppedDL", completed=0,
                            dl_limit=32768, total_size=4, downloaded=0, num_seeds=0, num_leechs=0,
                        )])
                    if route == "sync/torrentPeers":
                        if peer_mode == "failed":
                            raise OSError("Peer list unavailable")
                        return json.dumps({"peers": {}})
                    if route == "torrents/pieceStates":
                        return b"[0]"
                    return b"Ok."

                client = Mock()
                client.call.side_effect = call
                with patch("field_reference.add_result"), \
                        patch("field_reference.time.monotonic", side_effect=lambda: clock[0]), \
                        patch("field_reference.time.sleep", side_effect=lambda n: clock.__setitem__(0, clock[0] + n)):
                    result = observe(client, [{}], ["fixture"], "test", window=0.5)["fixture"]

                self.assertEqual(result["native_observation"], expected)
                if peer_mode == "failed":
                    self.assertNotEqual(result["native_observation"], "no observed connection")
                    self.assertEqual(result["peer_list_samples"], 0)
                    self.assertGreater(result["peer_list_errors"], 0)
                else:
                    self.assertGreater(result["peer_list_samples"], 0)
                    self.assertEqual(result["peer_list_errors"], 0)

    def test_completion_fixture_distinguishes_unknown_or_empty_size_from_oversized(self):
        for total_size, expected_message in (
            (0, "Torrent metadata total size is unknown or empty"),
            ((1 << 20) + 1, "Completion fixtures must be at most 1 MiB each"),
        ):
            with self.subTest(total_size=total_size):
                info_calls = [0]

                def call(route, **values):
                    if route == "torrents/info":
                        info_calls[0] += 1
                        if info_calls[0] == 1:
                            return b"[]"
                        return json.dumps([dict(
                            hash="fixture", state="stoppedDL", completed=0,
                            dl_limit=32768, total_size=total_size,
                        )])
                    return b"Ok."

                client = Mock()
                client.call.side_effect = call
                with patch("field_reference.add_result"):
                    with self.assertRaises(ValueError) as ctx:
                        observe(client, [{}], ["fixture"], "test", complete=True)
                self.assertEqual(str(ctx.exception), expected_message)

    def test_check_network_called_before_add_result(self):
        client = Mock()
        client.call.return_value = b"[]"
        client.check_network.side_effect = ValueError("proxy enabled")
        with patch("field_reference.add_result") as adder:
            with self.assertRaisesRegex(ValueError, "proxy enabled"):
                observe(client, [{}], ["fixture"], "test")
        adder.assert_not_called()
