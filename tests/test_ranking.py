import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from thc import paths
from thc.ranking import (
    add_result,
    completion_leaders,
    human_size,
    normalize_url_scheme,
    rank,
    recommendation,
    tracker_summary,
)
from thc.shortlist import MAX_SHORTLIST_BYTES, observation_age, read_shortlist, write_shortlist


def _row(name="r", covered=4, pieces=4, maps=1, complete=1, active=2, trial_status=None, scrape=None):
    row = {
        "fileName": name,
        "report": {
            "pieces": pieces,
            "sample": {"Covered": covered, "Maps": maps, "Complete": complete, "Active": active, "Checked": 4},
        },
    }
    if trial_status is not None:
        row["trial"] = {"Status": trial_status}
    if scrape is not None:
        row["report"]["tracker_scrape"] = scrape
    return row


class PathsTests(unittest.TestCase):
    def test_cache_dir_honors_env_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"THC_CACHE_DIR": tmp}):
                self.assertEqual(paths.cache_dir(), Path(tmp))
                self.assertEqual(paths.metadata_cache_dir(), Path(tmp) / "metadata")

    def test_evict_metadata_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            # Missing dir is ignored cleanly.
            paths.evict_metadata_cache(cache / "missing")

            subdir = cache / "keepdir"
            subdir.mkdir()

            now = time.time()
            expired = cache / "expired.torrent"
            expired.write_bytes(b"x" * 10)
            os.utime(expired, (now - 31 * 86400, now - 31 * 86400))

            old = cache / "old.torrent"
            old.write_bytes(b"a" * 60)
            os.utime(old, (now - 300, now - 300))

            mid = cache / "mid.torrent"
            mid.write_bytes(b"b" * 60)
            os.utime(mid, (now - 200, now - 200))

            new = cache / "new.torrent"
            new.write_bytes(b"c" * 60)
            os.utime(new, (now - 100, now - 100))

            paths.evict_metadata_cache(cache, max_age_days=30, max_files=3, max_total_bytes=120)
            self.assertFalse(expired.exists())
            self.assertFalse(old.exists())
            self.assertTrue(mid.exists())
            self.assertTrue(new.exists())
            self.assertTrue(subdir.is_dir())

    def test_write_atomic_cleans_up_on_replace_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "item.bin"
            dest.write_bytes(b"old")
            with patch("thc.paths.os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    paths.write_atomic(dest, b"new")
            self.assertEqual(dest.read_bytes(), b"old")
            self.assertEqual(list(Path(tmp).iterdir()), [dest])


class RankingHelpersTests(unittest.TestCase):
    def test_normalize_url_scheme(self):
        self.assertEqual(normalize_url_scheme("MAGNET:?xt=urn:btih:abc"), "magnet")
        self.assertEqual(normalize_url_scheme("HTTPS://example.invalid/a.torrent"), "https")
        self.assertEqual(normalize_url_scheme("Http://example.invalid/a.torrent"), "http")
        self.assertEqual(normalize_url_scheme("UDP://tracker.invalid:6969"), "udp")
        self.assertEqual(normalize_url_scheme(None), "")

    def test_human_size(self):
        self.assertEqual(human_size(1572864000), "1.5 GiB")
        self.assertEqual(human_size(262144), "256 KiB")
        self.assertEqual(human_size(0), "0 B")
        self.assertEqual(human_size(512), "512 B")
        self.assertEqual(human_size(1024), "1 KiB")
        for bad in (-1, None, True, False, "100", float("nan"), float("inf")):
            with self.subTest(bad=bad):
                self.assertEqual(human_size(bad), "Unknown")

    def test_tracker_summary_and_no_rank_blending(self):
        none_row = _row("a", covered=4, complete=1, active=1)
        zero_row = _row("b", covered=4, complete=1, active=1, scrape={"attempted": 0, "responded": 0})
        no_reply = _row("c", covered=4, complete=1, active=1, scrape={"attempted": 2, "responded": 0})
        live_row = _row(
            "d",
            covered=1,
            complete=0,
            active=1,
            scrape={"attempted": 3, "responded": 2, "best_seeders": 120, "best_leechers": 7},
        )
        self.assertEqual(tracker_summary(none_row), "Tracker: none listed")
        self.assertEqual(tracker_summary(zero_row), "Tracker: none listed")
        self.assertEqual(tracker_summary(no_reply), "Tracker: no reply")
        self.assertEqual(tracker_summary(live_row), "Tracker: 120 seed / 7 leech (2/3)")

        # High tracker seeders never override lower peer coverage in rank/leaders/recommendation.
        self.assertGreater(rank(none_row), rank(live_row))
        self.assertEqual(completion_leaders([live_row, none_row]), [none_row])
        rec = recommendation([live_row, none_row])
        self.assertIn("a (all pieces advertised", rec)
        self.assertNotIn("Tracker:", rec)

    def test_rank_exact_tuple_order(self):
        verified = _row("v", covered=1, complete=0, active=0, trial_status="piece verified")
        unverified_full = _row("f", covered=4, complete=9, active=9, trial_status="inconclusive")
        self.assertGreater(rank(verified), rank(unverified_full))

    def test_add_result_accepts_uppercase_magnet_scheme(self):
        client = Mock()
        row = {"fileUrl": "MAGNET:?xt=urn:btih:" + "a" * 40, "report": {"hash": "a" * 40}}
        with patch("thc.ranking.merged_metadata", return_value=b"MAGNET:?xt=urn:btih:" + b"a" * 40):
            add_result(client, row, stopped="true")
        client.call.assert_called_once()


class ShortlistValidationTests(unittest.TestCase):
    def _valid_case(self):
        return {
            "shortlist_version": 1,
            "candidates": [
                {"fileName": "A", "fileUrl": "MAGNET:?xt=urn:btih:" + "a" * 40, "siteUrl": "s1"},
                {"fileName": "B", "fileUrl": "HTTPS://example.invalid/b.torrent", "siteUrl": "s2"},
            ],
            "observations": [{}, {}],
            "chosen": None,
        }

    def test_valid_uppercase_schemes_and_absent_observations(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sl.json"
            case = self._valid_case()
            del case["observations"]
            write_shortlist(p, case)
            loaded, rows = read_shortlist(p)
            self.assertEqual(loaded["shortlist_version"], 1)
            self.assertEqual(len(rows), 2)

    def test_rejects_oversize_and_invalid_structures(self):
        with tempfile.TemporaryDirectory() as tmp:
            big = Path(tmp) / "big.json"
            big.write_bytes(b" " * (MAX_SHORTLIST_BYTES + 1))
            with patch("thc.shortlist.json.loads", side_effect=AssertionError("must not parse oversize file")):
                with self.assertRaises(ValueError):
                    read_shortlist(big)

            bad_cases = []
            c1 = self._valid_case()
            c1["observations"] = [{}]
            bad_cases.append(c1)

            c2 = self._valid_case()
            c2["observations"] = ["not-a-dict", {}]
            bad_cases.append(c2)

            c3 = self._valid_case()
            c3["chosen"] = {"hash": "a" * 40}
            bad_cases.append(c3)

            c4 = self._valid_case()
            c4["chosen"] = "bad"
            bad_cases.append(c4)

            c5 = self._valid_case()
            c5["candidates"] = [c5["candidates"][0]]
            bad_cases.append(c5)

            c6 = self._valid_case()
            c6["candidates"][0]["fileUrl"] = "ftp://bad.invalid/a"
            bad_cases.append(c6)

            for idx, case in enumerate(bad_cases):
                with self.subTest(idx=idx):
                    p = Path(tmp) / f"bad-{idx}.json"
                    p.write_text(json.dumps(case), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        read_shortlist(p)

    def test_observation_age_formats_naive_and_multiday(self):
        now = datetime.now(timezone.utc)
        self.assertEqual(observation_age((now - timedelta(seconds=10)).isoformat()), "just now")
        self.assertEqual(observation_age((now - timedelta(minutes=12)).replace(tzinfo=None).isoformat()), "12 minutes ago")
        self.assertIn("hours ago", observation_age((now - timedelta(hours=3, minutes=12)).isoformat()))
        self.assertIn("days ago", observation_age((now - timedelta(days=2, hours=12)).isoformat()))
        self.assertEqual(observation_age("not-a-date"), "time unknown")
