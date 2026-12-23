import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from companion import compare_candidates


def rows(count):
    return [{"fileName": str(i), "fileUrl": str(i)} for i in range(count)]


def reply(row, args):
    return dict(row, process=Mock(), report={"hash": args[0], "pieces": 4,
        "sample": {"Checked": 8, "Active": 2, "Maps": 1, "Complete": 1, "Covered": 4}})


class ConcurrentComparisonTests(unittest.TestCase):
    def test_cap_progress_and_stable_ties(self):
        active = peak = 0
        lock = threading.Lock()
        barrier = threading.Barrier(3)
        finished = []
        events = []

        def sample(row, args):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            i = int(row["fileName"])
            if i < 3:
                barrier.wait(timeout=3)
            time.sleep(.04 * (5 - i))
            with lock:
                active -= 1
                finished.append(i)
            return reply(row, args)

        def update(partial, done, total):
            events.append((done, total, len(finished)))

        with patch("companion.prepare_candidate", side_effect=lambda r, f, i: ([str(i)], str(i))), \
                patch("companion.start_session", side_effect=sample):
            result, metrics = compare_candidates(rows(5), lambda: None, update)
        self.assertEqual(peak, 3)
        self.assertNotEqual(finished, list(range(5)))
        self.assertEqual([r["fileName"] for r in result], list(map(str, range(5))))
        self.assertLess(events[0][2], 5)
        self.assertEqual(events[-1][:2], (5, 5))
        self.assertLess(metrics["first_result_ms"], metrics["ranking_ms"])
        self.assertEqual(sum(c["responding"] for c in metrics["candidates"]), 10)

    def test_duplicates_identified_before_sampling(self):
        def prepare(row, folder, i):
            time.sleep(.01 * (3 - i))
            return [str(i)], "same" if i < 2 else "other"

        with patch("companion.prepare_candidate", side_effect=prepare), \
                patch("companion.start_session", side_effect=reply) as sample:
            result, metrics = compare_candidates(rows(3), lambda: None)
        self.assertEqual(sample.call_count, 2)
        self.assertEqual([r["fileName"] for r in result], ["0", "2"])
        self.assertEqual(metrics["unique"], 2)

    def test_late_metadata_upgrades_one_sample_and_preserves_both_sources(self):
        published = threading.Event()
        handle = Mock()
        handle.attach_metadata.return_value = {"pieces":1, "sample":{"Maps":1,"Covered":1,"Complete":1,"Active":1}}
        rows = [{"fileName":"Magnet","fileUrl":"magnet:fixture"},
                {"fileName":"Metadata","fileUrl":"https://provider.invalid/file"}]
        def prepare(row,folder,index):
            if index == 0:
                return ["-magnet",row["fileUrl"]],"same"
            self.assertTrue(published.wait(3), "the slow provider blocked the first result")
            path = Path(folder)/"source.torrent"
            path.write_bytes(b"validated fixture")
            return ["-torrent",str(path)],"same"
        def sample(row,args):
            return dict(row, process=handle, report={"pieces":0,"sample":{"Maps":0,"Active":1,"Complete":0}})
        with patch("companion.prepare_candidate",side_effect=prepare), patch("companion.start_session",side_effect=sample) as launch:
            result,metrics = compare_candidates(rows,lambda:None,lambda *args:published.set())
        self.assertEqual(launch.call_count,1)
        self.assertEqual(metrics["unique"],1)
        handle.attach_metadata.assert_called_once()
        self.assertEqual(result[0]["sources"],rows)
        self.assertEqual(result[0]["fileName"],"Magnet")
        self.assertEqual(result[0]["report"]["pieces"],1)
        self.assertEqual(result[0]["_torrent_bytes"],b"validated fixture")

    def test_preparation_and_sampling_errors(self):
        def prepare(row, folder, i):
            if i == 0:
                raise ValueError("invalid metadata")
            return [str(i)], str(i)

        def sample(row, args):
            if row["fileName"] == "1":
                raise ValueError("helper timed out")
            return reply(row, args)

        with patch("companion.prepare_candidate", side_effect=prepare), \
                patch("companion.start_session", side_effect=sample):
            result, metrics = compare_candidates(rows(3), lambda: None)
        self.assertEqual([r["fileName"] for r in result], ["2", "0", "1"])
        self.assertEqual(sum(c["error"] is not None for c in metrics["candidates"]), 2)

    def test_callback_failure_releases_every_helper(self):
        made = []

        def sample(row, args):
            result = reply(row, args)
            made.append(result)
            return result

        with patch("companion.prepare_candidate", side_effect=lambda r, f, i: ([str(i)], str(i))), \
                patch("companion.start_session", side_effect=sample), \
                patch("companion.close") as close:
            with self.assertRaisesRegex(ValueError, "display failed"):
                compare_candidates(rows(5), lambda: None,
                                   lambda *args: (_ for _ in ()).throw(ValueError("display failed")))
        self.assertEqual(close.call_count, len(made))

    def test_network_guard_precedes_metadata_fetch(self):
        with patch("companion.prepare_candidate") as prepare:
            with self.assertRaisesRegex(ValueError, "unsupported route"):
                compare_candidates(rows(1), Mock(side_effect=ValueError("unsupported route")))
            prepare.assert_not_called()
