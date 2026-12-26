"""Regression and opt-in client checks for the checked metadata add path."""
import hashlib
import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlencode, parse_qs, urlsplit

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import companion


def compared_fixture(folder, reverse=False):
    digest = hashlib.sha1(b"data").digest()
    info = b"d6:lengthi4e4:name4:test12:piece lengthi4e6:pieces20:" + digest + b"e"
    key = hashlib.sha1(info).hexdigest()
    torrent = b"d4:info" + info + b"e"
    tracker = "https://tracker.invalid/announce"
    seed = "https://seed.invalid/test"
    magnet = "magnet:?" + urlencode([("xt","urn:btih:"+key),("tr",tracker),("ws",seed)])
    rows = [{"fileName":"magnet result","fileUrl":magnet},
            {"fileName":"provider result","fileUrl":"https://provider.invalid/current.torrent"}]
    if reverse:
        rows.reverse()
    cache = Path(folder)/"cache"
    cache.mkdir()
    (cache/(key+".torrent")).write_bytes(torrent)
    report = {"hash":key,"pieces":1,"sample":{"Maps":0,"Complete":0,"Active":0}}
    handle = Mock()
    handle.attach_metadata.return_value = report
    opener = Mock()
    opener.open.side_effect = lambda *a,**k: io.BytesIO(torrent)
    worker = Mock()
    worker.identify.side_effect = lambda magnet="", torrent="", timeout=10: key
    worker.start_session.side_effect = lambda row, args: dict(row, report=report, process=handle)
    with patch.dict("os.environ", {"THC_CACHE_DIR": str(Path(folder))}), patch("thc.worker_client.fetch_public_https_torrent", return_value=torrent):
        (Path(folder) / "metadata").mkdir(exist_ok=True)
        (Path(folder) / "metadata" / (key + ".torrent")).write_bytes(torrent)
        result, metrics = companion.compare_candidates(rows, lambda: None, worker=worker)
    assert worker.start_session.call_count == 1 and metrics["unique"] == 1
    assert len(result) == 1 and result[0]["report"]["hash"] == key
    assert {r["fileUrl"] for r in result[0]["sources"]} == {r["fileUrl"] for r in rows}
    return result[0], info, tracker, seed


@unittest.skipUnless(companion.EXE.exists(),"Build the Go helper first")
class SourceMergeTests(unittest.TestCase):
    def test_magnets_without_pinned_bytes_keep_sources_in_both_orders(self):
        key = "12" * 20
        magnets = ["magnet:?" + urlencode([("xt", "urn:btih:" + key),
                   ("tr", f"https://{host}.invalid/announce"),
                   ("ws", f"https://{host}.invalid/test")]) for host in ("first", "second")]
        for links in (magnets, magnets[::-1]):
            row = {"fileUrl": links[0], "report": {"hash": key},
                   "sources": [{"fileUrl": link} for link in links]}
            client = Mock()
            with patch("thc.worker_client.fetch_public_https_torrent", side_effect=AssertionError("provider refetched")):
                companion.add_result(client, row, stopped="true")
            self.assertEqual(client.call.call_count, 1)
            sent = parse_qs(urlsplit(client.call.call_args.kwargs["urls"]).query)
            self.assertEqual(sent["xt"], ["urn:btih:" + key])
            self.assertEqual(set(sent["tr"]), {f"https://{host}.invalid/announce" for host in ("first", "second")})
            self.assertEqual(set(sent["ws"]), {f"https://{host}.invalid/test" for host in ("first", "second")})
            self.assertEqual(client.call.call_args.kwargs["stopped"], "true")
            client.add_metadata.assert_not_called()

    def test_mismatched_magnet_never_reaches_client(self):
        for pinned in (False, True):
            with tempfile.TemporaryDirectory() as folder:
                row, _, _, _ = compared_fixture(folder)
                if not pinned:
                    row.pop("_torrent_bytes")
                    row.pop("_torrent_sources")
                row["sources"].append({"fileUrl": "magnet:?xt=urn:btih:" + "00" * 20})
                client = Mock()
                with self.assertRaises(ValueError):
                    companion.add_result(client, row, stopped="true")
                client.call.assert_not_called()
                client.add_metadata.assert_not_called()

    def test_cached_magnet_and_https_duplicate_keep_sources_in_both_orders(self):
        for reverse in (False,True):
            with self.subTest(reverse=reverse), tempfile.TemporaryDirectory() as folder:
                row, info, tracker, seed = compared_fixture(folder,reverse)
                # This is the previous upload body. The source hints are absent.
                self.assertNotIn(tracker.encode(),row["_torrent_bytes"])
                self.assertNotIn(seed.encode(),row["_torrent_bytes"])
                client = Mock()
                with patch("thc.worker_client.fetch_public_https_torrent",side_effect=AssertionError("provider refetched during add")):
                    companion.add_result(client,row,stopped="true")
                metadata = client.add_metadata.call_args.args[0]
                self.assertIn(b"4:info"+info,metadata)
                self.assertIn(tracker.encode(),metadata)
                self.assertIn(seed.encode(),metadata)
                client.call.assert_not_called()
                self.assertEqual(client.add_metadata.call_args.kwargs,{"stopped":"true"})


class PluginSecurityTests(unittest.TestCase):
    def _load_plugin(self):
        import importlib.util
        import types

        fake_np = types.SimpleNamespace(prettyPrinter=Mock())
        with patch.dict(sys.modules, {"novaprinter": fake_np}):
            spec = importlib.util.spec_from_file_location("healthchecker_plugin", _ROOT / "plugin" / "healthchecker.py")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        return mod

    def test_fetch_restricts_url_and_blocks_redirects_and_enforces_deadline(self):
        mod = self._load_plugin()
        for bad in (
            "http://cdimage.debian.org/debian-cd/current/amd64/bt-cd/",
            "https://evil.invalid/debian-cd/current/amd64/bt-cd/",
            "https://cdimage.debian.org/other/",
            "https://cdimage.debian.org/debian-cd/current/amd64/bt-cd/#frag",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    mod.fetch(bad, 1024)

        self.assertIsNone(mod._NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://evil.invalid"))

        class SlowResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, n):
                clock[0] += 0.6
                return b"a"

        clock = [0.0]
        fake_opener = Mock()
        fake_opener.open.return_value = SlowResp()
        with patch.object(mod, "build_opener", return_value=fake_opener), \
                patch.object(mod.time, "monotonic", side_effect=lambda: clock[0]):
            with self.assertRaises(TimeoutError):
                mod.fetch(mod.INDEX, 1024, deadline_seconds=1.0)

        listing = mod.Listing()
        for i in range(1200):
            listing.handle_starttag("a", [("href", f"debian-{i}.iso.torrent")])
        listing.handle_starttag("a", [("href", "debian-0.iso.torrent")])
        self.assertEqual(len(listing.files), 1000)


def run_client_fixture(client, folder):
    """Use only generated metadata and disabled discovery in an owned profile."""
    client.call("app/setPreferences",json=json.dumps({"dht":False,"pex":False,"lsd":False}))
    results = []
    for kind, reverse in ((kind, reverse) for kind in ("pinned", "magnet", "tiers") for reverse in (False, True)):
        with tempfile.TemporaryDirectory(dir=folder) as temp:
            row, info, tracker, seed = compared_fixture(temp,reverse)
            expected_trackers, expected_seeds = [tracker], [seed]
            if kind == "magnet":
                row.pop("_torrent_bytes")
                row.pop("_torrent_sources")
                extra_tracker = "http://127.0.0.1:2/announce"
                extra_seed = "http://127.0.0.1:2/test"
                extra = "magnet:?" + urlencode([("xt", "urn:btih:" + row["report"]["hash"]),
                                                ("tr", extra_tracker), ("ws", extra_seed)])
                links = [row["sources"][0 if not reverse else 1]["fileUrl"], extra]
                if reverse:
                    links.reverse()
                row["fileUrl"] = links[0]
                row["sources"] = [{"fileUrl": link} for link in links]
                expected_trackers.append(extra_tracker)
                expected_seeds.append(extra_seed)
            if kind == "tiers":
                def string(value):
                    return str(len(value)).encode() + b":" + value.encode()
                second = "http://127.0.0.1:2/announce"
                backup = "http://127.0.0.1:4/announce"
                legacy = "http://127.0.0.1:3/announce"
                row["_torrent_bytes"] = (b"d8:announce" + string(legacy)
                    + b"13:announce-listll" + string(tracker) + string(second)
                    + b"el" + string(backup) + b"ee4:info" + info + b"e")
                expected_trackers = [tracker, second, backup]
            key = row["report"]["hash"]
            companion.add_result(client,row,stopped="true",savepath=str(Path(temp)/"payload"))
            for _ in range(40):
                items = json.loads(client.call("torrents/info",hashes=key))
                if not items:
                    time.sleep(.1)
                    continue
                trackers = json.loads(client.call("torrents/trackers",hash=key))
                seeds = json.loads(client.call("torrents/webseeds",hash=key))
                if (items and items[0]["state"] == "stoppedDL"
                        and set(expected_trackers) <= {t["url"] for t in trackers}
                        and set(expected_seeds) <= {s["url"] for s in seeds}):
                    break
                time.sleep(.1)
            else:
                raise AssertionError("Installed client did not retain stopped identity and sources")
            assert items[0]["hash"] == key and items[0]["downloaded"] == 0
            tiers = {t["url"]: t["tier"] for t in trackers if t["url"] in expected_trackers}
            if kind == "tiers":
                assert tiers[tracker] == tiers[second] < tiers[backup], tiers
                assert legacy not in {t["url"] for t in trackers}
            results.append({"kind":kind,"reverse":reverse,"hash":key,"state":items[0]["state"],
                            "tracker_tiers":tiers,"web_seeds_observed":[s["url"] for s in seeds],
                            "expected_web_seeds":expected_seeds,"downloaded":0})
            client.call("torrents/delete",hashes=key,deleteFiles="false")
            for _ in range(40):
                if not json.loads(client.call("torrents/info",hashes=key)):
                    break
                time.sleep(.1)
    print(json.dumps(results,indent=2),flush=True)
    return results

