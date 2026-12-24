import json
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

from thc.worker_client import compare_candidates, verify_best


def rows(count):
    return [{"fileName": str(i), "fileUrl": str(i)} for i in range(count)]


def reply(row, args):
    return dict(row, process=Mock(), report={"hash": args[0], "pieces": 4,
        "sample": {"Checked": 8, "Active": 2, "Maps": 1, "Complete": 1, "Covered": 4}})


def fake_worker(sample_fn):
    worker = Mock(spec=["start_session", "close"])
    worker.start_session.side_effect = sample_fn
    return worker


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

        with patch("thc.worker_client.prepare_candidate", side_effect=lambda r, f, i: ([str(i)], str(i))):
            result, metrics = compare_candidates(rows(5), lambda: None, update, worker=fake_worker(sample))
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

        worker = fake_worker(reply)
        with patch("thc.worker_client.prepare_candidate", side_effect=prepare):
            result, metrics = compare_candidates(rows(3), lambda: None, worker=worker)
        self.assertEqual(worker.start_session.call_count, 2)
        self.assertEqual([r["fileName"] for r in result], ["0", "2"])
        self.assertEqual(metrics["unique"], 2)

    def test_late_metadata_upgrades_one_sample_and_preserves_both_sources(self):
        published = threading.Event()
        handle = Mock()
        handle.attach_metadata.return_value = {"pieces":1, "sample":{"Maps":1,"Covered":1,"Complete":1,"Active":1}}
        cands = [{"fileName":"Magnet","fileUrl":"magnet:fixture"},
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
        worker = fake_worker(sample)
        with patch("thc.worker_client.prepare_candidate",side_effect=prepare):
            result,metrics = compare_candidates(cands,lambda:None,lambda *args:published.set(),worker=worker)
        self.assertEqual(worker.start_session.call_count,1)
        self.assertEqual(metrics["unique"],1)
        handle.attach_metadata.assert_called_once()
        self.assertEqual(result[0]["sources"],cands)
        self.assertEqual(result[0]["fileName"],"Magnet")
        self.assertEqual(result[0]["report"]["pieces"],1)
        self.assertEqual(result[0]["_torrent_bytes"],b"validated fixture")

    def test_duplicate_metadata_failure_keeps_live_sample_and_records_warning(self):
        published = threading.Event()
        handle = Mock()
        handle.attach_metadata.side_effect = ValueError("corrupt duplicate")
        cands = [{"fileName": "Magnet", "fileUrl": "magnet:fixture"},
                 {"fileName": "BadDup", "fileUrl": "https://provider.invalid/bad.torrent"}]

        def prepare(row, folder, index):
            if index == 0:
                return ["-magnet", row["fileUrl"]], "same"
            self.assertTrue(published.wait(3))
            time.sleep(0.05)
            path = Path(folder) / "bad.torrent"
            path.write_bytes(b"bad duplicate")
            return ["-torrent", str(path)], "same"

        def sample(row, args):
            return dict(row, process=handle, report={"pieces": 0, "sample": {"Maps": 0, "Active": 1, "Complete": 0}})

        worker = fake_worker(sample)
        with patch("thc.worker_client.prepare_candidate", side_effect=prepare), \
                patch("thc.worker_client.close_proc") as closer:
            result, metrics = compare_candidates(cands, lambda: None, lambda *a: published.set(), worker=worker)
        closer.assert_not_called()
        self.assertIn("report", result[0])
        self.assertNotIn("error", result[0])
        self.assertIn("corrupt duplicate", result[0]["metadata_warning"])
        self.assertNotIn("_torrent_bytes", result[0])
        # finished_ms must not be overwritten by the late duplicate prep.
        self.assertLess(metrics["candidates"][0]["finished_ms"], 48)

    def test_first_result_ms_skips_errors_and_tracks_first_completion_ms(self):
        def prepare(row, folder, i):
            if i == 0:
                raise ValueError("fast failure")
            time.sleep(0.08)
            return [str(i)], str(i)

        with patch("thc.worker_client.prepare_candidate", side_effect=prepare):
            result, metrics = compare_candidates(rows(2), lambda: None, worker=fake_worker(reply))
        self.assertEqual([r["fileName"] for r in result], ["1", "0"])
        self.assertIsNotNone(metrics["first_completion_ms"])
        self.assertGreater(metrics["first_result_ms"], metrics["first_completion_ms"])

    def test_preparation_and_sampling_errors(self):
        def prepare(row, folder, i):
            if i == 0:
                raise ValueError("invalid metadata")
            return [str(i)], str(i)

        def sample(row, args):
            if row["fileName"] == "1":
                raise ValueError("helper timed out")
            return reply(row, args)

        with patch("thc.worker_client.prepare_candidate", side_effect=prepare):
            result, metrics = compare_candidates(rows(3), lambda: None, worker=fake_worker(sample))
        self.assertEqual([r["fileName"] for r in result], ["2", "0", "1"])
        self.assertEqual(sum(c["error"] is not None for c in metrics["candidates"]), 2)

    def test_callback_failure_releases_helpers_immediately_without_waiting_on_slow_worker(self):
        made = []
        release = threading.Event()
        closed_at = []

        def sample(row, args):
            if row["fileName"] == "0":
                result = reply(row, args)
                made.append(result)
                return result
            release.wait(timeout=2)
            result = reply(row, args)
            made.append(result)
            return result

        def record_close(proc):
            closed_at.append(time.monotonic())

        t0 = time.monotonic()
        with patch("thc.worker_client.prepare_candidate", side_effect=lambda r, f, i: ([str(i)], str(i))), \
                patch("thc.worker_client.close_proc", side_effect=record_close):
            try:
                with self.assertRaisesRegex(ValueError, "display failed"):
                    compare_candidates(
                        rows(2),
                        lambda: None,
                        lambda *args: (_ for _ in ()).throw(ValueError("display failed")),
                        worker=fake_worker(sample),
                    )
                self.assertTrue(closed_at)
                self.assertLess(closed_at[0] - t0, 0.5)
            finally:
                release.set()

    def test_cancel_event_stops_new_samples_and_marks_partial_rows(self):
        cancel = threading.Event()
        started = []
        dropped = []

        def sample(row, args):
            started.append(row["fileName"])
            if row["fileName"] == "0":
                handle = Mock()
                handle.terminate.side_effect = lambda: dropped.append("0")
                return dict(row, process=handle, report={"hash": "0", "pieces": 1,
                    "sample": {"Checked": 1, "Active": 1, "Maps": 1, "Complete": 1, "Covered": 1}})
            time.sleep(0.2)
            handle = Mock()
            handle.terminate.side_effect = lambda: dropped.append(row["fileName"])
            return dict(row, process=handle, report={"hash": row["fileName"], "pieces": 1,
                "sample": {"Checked": 1, "Active": 1, "Maps": 1, "Complete": 1, "Covered": 1}})

        def on_progress(partial, done, total):
            cancel.set()

        def prepare(row, folder, i):
            if i >= 2:
                time.sleep(0.05)
            return [str(i)], str(i)

        with patch("thc.worker_client.prepare_candidate", side_effect=prepare):
            result, metrics = compare_candidates(rows(4), lambda: None, on_progress, workers=1,
                                                 worker=fake_worker(sample), cancel_event=cancel)
        self.assertTrue(metrics.get("cancelled"))
        self.assertEqual(started, ["0"])
        self.assertEqual(result[0]["fileName"], "0")
        self.assertEqual(result[0]["status"], "Comparison cancelled (partial)")

    def test_verify_best_cancel_event_in_progress_closes_worker_and_marks_cancelled(self):
        cancel = threading.Event()
        worker = Mock()
        entered = threading.Event()
        release = threading.Event()

        class BlockingTrial:
            def __init__(self):
                self.worker = worker

            def poll(self):
                return None

            def communicate(self, data=None, timeout=None):
                entered.set()
                release.wait(2)
                return json.dumps({"Status": "piece verified"}), ""

        cands = [
            {"fileName": "A", "process": BlockingTrial(), "report": {"pieces": 4,
                "sample": {"Covered": 4, "Maps": 1, "Complete": 1, "Active": 1}}},
            {"fileName": "B", "process": Mock(), "report": {"pieces": 4,
                "sample": {"Covered": 4, "Maps": 1, "Complete": 1, "Active": 1}}},
        ]

        def trigger():
            entered.wait(2)
            cancel.set()
            time.sleep(0.1)
            release.set()

        t = threading.Thread(target=trigger)
        t.start()
        try:
            verify_best(cands, lambda: None, cancel_event=cancel)
        finally:
            release.set()
            t.join(2)
        worker.close.assert_called_once()
        self.assertEqual(cands[0]["trial"]["Status"], "trial cancelled")
        cands[1]["process"].communicate.assert_not_called()

    def test_network_guard_precedes_metadata_fetch(self):
        with patch("thc.worker_client.prepare_candidate") as prepare:
            with self.assertRaisesRegex(ValueError, "unsupported route"):
                compare_candidates(rows(1), Mock(side_effect=ValueError("unsupported route")))
            prepare.assert_not_called()
