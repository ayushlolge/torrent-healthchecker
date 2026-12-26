import json
import sys
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from companion import Window, read_shortlist, write_shortlist
from benchmark import followup_summary
from live_smoke import run_workflows


class ShortlistTests(unittest.TestCase):
    def tearDown(self):
        import gc
        gc.collect()

    def test_real_widgets_save_reopen_recheck_and_remember_choice(self):
        root = tk.Tk()
        root.withdraw()
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory)/"shortlist.json")
            window = Window(root)
            try:
                rows = [{"fileName":name, "fileUrl":"magnet:?xt=urn:btih:"+key*40,
                         "siteUrl":"fixture", "nbSeeders":count, "provider_observed_at":"2026-01-01T00:00:00+00:00"}
                        for name, key, count in (("First","a",9), ("Second","b",0))]
                window.render(rows)
                for item in window.table.get_children():
                    window.toggle_selection(item)
                with patch("companion.filedialog.asksaveasfilename", return_value=path):
                    window.save_shortlist()
                self.assertEqual(len(read_shortlist(path)[1]), 2)

                reports = []
                for row, key in zip(rows, ("a","b")):
                    reports.append(dict(row, process=Mock(poll=Mock(return_value=0)),
                        report={"hash":key*40,"pieces":1,"size":4,
                                "sample":{"Maps":1,"Checked":1,"Active":1,"Complete":1,"Covered":1}}))
                def immediate(label, task, finish, progress=None):
                    finish(task())
                with patch.object(window, "run", side_effect=immediate), patch("companion.compare_candidates",
                        return_value=(reports, {"ranking_ms":1})):
                    window.recheck_alternatives()
                # Add only one choice while retaining both alternatives in the file.
                window.clear_selection()
                window.toggle_selection("0")
                with patch.object(window, "run", side_effect=immediate), patch("companion.add_result", return_value=b"Ok."):
                    window.add()
                case = json.loads(Path(path).read_text())
                self.assertEqual(case["chosen"]["hash"], "a"*40)
                self.assertEqual(len(case["candidates"]), 2)
                self.assertTrue(all(o["checked_at"] for o in case["observations"]))
                window.clear_selection()
                window.toggle_selection("1")
                with patch.object(window, "run", side_effect=immediate), patch("companion.add_result", return_value=b"Fails."):
                    window.add()
                self.assertEqual(json.loads(Path(path).read_text())["chosen"]["hash"], "a"*40)
                with patch("companion.filedialog.askopenfilename", return_value=path):
                    window.open_shortlist()
                self.assertIn("First", window.shortlist_status.get())
                self.assertIn("Previous check", window.table.item("0", "values")[-2])
                self.assertIn("days ago", window.table.item("0", "values")[3])
                self.assertTrue(all("process" not in row and "report" not in row for row in window.rows))
                self.assertFalse(window.sessions)
                with patch.object(window, "run", side_effect=immediate), patch("companion.compare_candidates",
                        return_value=(reports, {"ranking_ms":1})) as compare:
                    window.recheck_alternatives()
                self.assertEqual(len(compare.call_args.args[0]), 2)
            finally:
                window.worker.close()
                window.pool.shutdown(wait=True)
                root.destroy()

    def test_recheck_and_resave_show_and_persist_fresh_observations_even_if_echoed(self):
        root = tk.Tk()
        root.withdraw()
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "shortlist.json")
            resaved = str(Path(directory) / "shortlist-resaved.json")
            stale_obs = {
                "checked_at": "2020-01-01T00:00:00+00:00",
                "transfer": "STALE transfer",
                "availability": "STALE availability",
                "report": {"hash": "a" * 40, "pieces": 10, "size": 100,
                           "sample": {"Maps": 1, "Checked": 1, "Active": 0, "Complete": 0, "Covered": 1}},
                "trial": {"Status": "inconclusive", "Milliseconds": 500, "Requested": 16384, "Detail": "STALE"},
                "error": "STALE error",
            }
            saved = {
                "shortlist_version": 1,
                "captured_at": "2020-01-01T00:00:00+00:00",
                "query": "fixture",
                "chosen": None,
                "candidates": [
                    {"fileName": "First", "fileUrl": "magnet:?xt=urn:btih:" + "a" * 40, "siteUrl": "s1"},
                    {"fileName": "Second", "fileUrl": "magnet:?xt=urn:btih:" + "b" * 40, "siteUrl": "s2"},
                ],
                "observations": [dict(stale_obs), dict(stale_obs, error="STALE error 2")],
            }
            Path(path).write_text(json.dumps(saved), encoding="utf-8")
            window = Window(root)
            try:
                with patch("companion.filedialog.askopenfilename", return_value=path):
                    window.open_shortlist()
                self.assertIn("Previous check", window.table.item("0", "values")[-2])

                window.rows[0].update(
                    checked_at="2020-01-02T00:00:00+00:00",
                    metadata_warning="old warn",
                    status="old status",
                    error="old error",
                    trial={"Status": "old"},
                    report={"old": True},
                    process=Mock(poll=Mock(return_value=0)),
                )
                captured_selected = []
                fresh_report_a = {
                    "hash": "a" * 40, "pieces": 4, "size": 4096,
                    "sample": {"Maps": 2, "Checked": 2, "Active": 2, "Complete": 2, "Covered": 4},
                }
                fresh_trial_a = {
                    "Status": "piece verified", "Source": "peer", "Milliseconds": 200,
                    "Requested": 16384, "Detail": "FRESH",
                }
                def fake_compare(selected, check_network, on_progress=None, worker=None, cancel_event=None):
                    captured_selected.extend(selected)
                    # Intentionally echo previous_observation on returned rows to test render/save guards.
                    return ([
                        dict(selected[0], previous_observation=stale_obs, report=fresh_report_a,
                             trial=fresh_trial_a, process=Mock(poll=Mock(return_value=0))),
                        dict(selected[1], previous_observation=stale_obs, error="FRESH error"),
                    ], {"ranking_ms": 5})

                def immediate(label, task, finish, progress=None, on_error=None):
                    finish(task())

                with patch.object(window, "run", side_effect=immediate), \
                        patch("thc.ui.compare_candidates", side_effect=fake_compare):
                    window.recheck_alternatives()

                # Critical Bug #1: compare stripped all stale runtime/history keys.
                forbidden = ("error", "trial", "process", "report", "previous_observation",
                             "checked_at", "metadata_warning", "status")
                for row in captured_selected:
                    for key in forbidden:
                        self.assertNotIn(key, row)
                # Critical Bug #1: table displays fresh evidence, NOT "Previous check ...".
                vals0 = window.table.item("0", "values")
                vals1 = window.table.item("1", "values")
                self.assertNotIn("Previous check", vals0[-2])
                self.assertNotIn("STALE", vals0[-2])
                self.assertIn("piece verified", vals0[-2])
                self.assertNotIn("Previous check", vals0[-1])
                self.assertIn("4/4 pieces advertised", vals0[-1])
                self.assertNotIn("Previous check", vals1[-1])
                self.assertEqual(vals1[-1], "FRESH error")

                # Critical Bug #2: save_shortlist writes fresh observations and passes filetypes filter.
                window.clear_selection()
                window.toggle_selection("0")
                window.toggle_selection("1")
                with patch("companion.filedialog.asksaveasfilename", return_value=resaved) as save_dialog:
                    window.save_shortlist()
                self.assertEqual(save_dialog.call_args.kwargs.get("filetypes"), [("Shortlist", "*.json")])
                persisted = json.loads(Path(resaved).read_text(encoding="utf-8"))
                self.assertEqual(persisted["observations"][0]["report"], fresh_report_a)
                self.assertEqual(persisted["observations"][0]["trial"], fresh_trial_a)
                self.assertNotIn("error", persisted["observations"][0])
                self.assertNotIn("STALE", persisted["observations"][0]["transfer"])
                self.assertEqual(persisted["observations"][1]["error"], "FRESH error")
                self.assertNotIn("report", persisted["observations"][1])
            finally:
                window.worker.close()
                window.pool.shutdown(wait=True)
                root.destroy()

    def test_failed_replace_preserves_previous_shortlist(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"saved.json"
            path.write_text("previous")
            with patch("companion.os.replace", side_effect=OSError("disk unavailable")):
                with self.assertRaises(OSError):
                    write_shortlist(path, {"new":True})
            self.assertEqual(path.read_text(), "previous")
            self.assertEqual(len(list(Path(directory).iterdir())), 1)

    def test_followups_freeze_decisions_before_native_probes(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory)/"case.json", Path(directory)/"results.json"
            source.write_text(json.dumps({"candidates":[{"expected_info_hash":"a"*40},
                                                         {"expected_info_hash":"b"*40}]}))
            calls = []
            def execute(*, workflow, **settings):
                case, policy = workflow
                calls.append(policy)
                if policy == "followup":
                    saved = json.loads(output.read_text())[0]
                    self.assertIn("decisions_frozen_at", saved)
                    self.assertTrue(all(p in saved for p in ("highest_listed","compare_only","checker")))
                    return {"hash":case["hash"], "outcome":"window elapsed"}
                return {"outcome":"abstained", "reason":"fixture"}
            with patch("live_smoke.main", side_effect=execute), patch("builtins.print"):
                runs = run_workflows([str(source)], 1, 2, 1048576, 10, str(output), True)
            self.assertEqual(calls, ["checker","highest_listed","compare_only","followup","followup"])
            self.assertEqual([r["hash"] for r in runs[0]["candidate_followups"]], ["a"*40,"b"*40])

    def test_followup_scoring_counts_native_success_and_missing_observations(self):
        runs = []
        for successes in ((True,False),(False,True),(True,True),(False,False),(True,None)):
            observations = [{"hash":key, "reference_submitted":True, "reference_window_seconds":40,
                             "outcome":"inconclusive" if success is None else "started" if success else "window elapsed",
                             "first_piece_seconds":2 if success else None, "downloaded_bytes":100,
                             "trial":{"Status":"piece verified"}}
                            for key, success in zip(("a","b"), successes)]
            runs.append({"checker":{"outcome":"abstained"}, "candidate_followups":observations})
        summary = followup_summary(runs)["checker"]
        self.assertEqual(summary, {"abstentions":5, "fully_observed":4, "incomplete_observations":1,
                                  "later_working_alternative":3, "fraction_with_later_working_alternative":.75,
                                  "evaluable_recommendations":0, "chosen_started_in_followup":0,
                                  "only_alternative_started_in_followup":0})
        for run in runs:
            run["checker"] = {"hash":"a", "outcome":"window elapsed"}
        summary = followup_summary(runs)["checker"]
        self.assertEqual(summary["evaluable_recommendations"], 4)
        self.assertEqual(summary["chosen_started_in_followup"], 2)
        self.assertEqual(summary["only_alternative_started_in_followup"], 1)
        runs[0]["candidate_followups"][0]["first_piece_seconds"] = None
        self.assertEqual(followup_summary(runs)["checker"]["evaluable_recommendations"], 3)
