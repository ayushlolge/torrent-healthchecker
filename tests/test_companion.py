import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from companion import Client, Window, add_result, comparison_input, evidence, metadata_details, provider_error, rank, recommendation, verify_best


def candidate(status, covered=4, complete=1, active=2, seeds=100):
    process = Mock()
    process.communicate.return_value = ('{"Status":"' + status + '"}', "")
    return {"nbSeeders": seeds, "process": process, "report": {"pieces": 4,
            "sample": {"Covered": covered, "Maps": active, "Complete": complete, "Active": active}}}


class ComparisonTests(unittest.TestCase):
    def test_recommendation_distinguishes_equal_support_from_missing_maps(self):
        rows = [dict(candidate(""),fileName=name) for name in ("First", "Second")]
        tied = recommendation(rows)
        self.assertIn("First, Second", tied)
        self.assertIn("equally supported", tied)
        self.assertIn("all pieces advertised in each sample", tied)
        self.assertIn("No verified transfer yet", tied)
        for row in rows:
            row["report"]["sample"].update(Maps=0, Covered=0, Complete=0, Active=0)
        unknown = recommendation(rows)
        self.assertIn("Coverage unknown", unknown)
        self.assertIn("no sampled peer supplied a usable piece map", unknown)
        self.assertNotIn("equally supported", unknown)
        rows[0]["trial"] = {"Status":"piece verified"}
        self.assertIn("Checker received one valid piece · First", recommendation(rows))
        self.assertIn("Coverage unknown", recommendation(rows))
        rows[0]["report"]["sample"].update(Maps=1, Covered=3)
        self.assertIn("Completion coverage is incomplete", recommendation(rows))

    def test_trial_wording_and_order_with_tied_candidates(self):
        for reverse in (False, True):
            rows = [dict(candidate("piece verified"), fileName=name) for name in ("First", "Second")]
            if reverse:
                rows.reverse()
            verify_best(rows, lambda: None)
            rows[0]["trial"]["Source"] = "peer"
            text = recommendation(rows)
            self.assertIn(rows[0]["fileName"] + " (from peer)", text)
            self.assertIn("Transfer untested · " + rows[1]["fileName"], text)
            rows[1]["process"].communicate.assert_not_called()
        first = dict(candidate("inconclusive"), fileName="First")
        second = dict(candidate("piece verified"), fileName="Second")
        verify_best([first, second], lambda: None)
        text = recommendation([first, second])
        self.assertIn("Tried, inconclusive · First", text)
        self.assertIn("Checker received one valid piece · Second", text)

    def test_metadata_file_inspection_includes_ancillary_files(self):
        row={"report":{"metadata_name":"film","file_count":3,"size":101,"piece_length":64,
            "eligible_trial_pieces":2,"files":[{"path":"film.avi","length":100},{"path":"extra.txt","length":1}]}}
        details=metadata_details(row)
        self.assertIn("extra.txt",details)
        self.assertIn("Showing 2 of 3 files",details)
        with self.assertRaises(ValueError):metadata_details({})
    def test_comparison_export_preserves_public_inputs_and_excludes_process(self):
        row={"fileName":"movie","fileUrl":"magnet:example","nbSeeders":132,"process":Mock(),
             "report":{"sample":{"Checked":0}}}
        result=comparison_input([row],"movie 1999")
        self.assertEqual(result["candidates"],[{"fileName":"movie","fileUrl":"magnet:example","nbSeeders":132}])
        self.assertEqual(result["observations"],[{"report":row["report"]}])
        self.assertIn("captured_at",result)
        error={"fileName":"Jackett: api key error!","fileSize":-1,"nbSeeders":-1}
        self.assertTrue(provider_error(error))
        self.assertFalse(provider_error({"fileName":"An Error Movie","fileSize":-1,"nbSeeders":-1}))
        with self.assertRaises(ValueError):comparison_input([error],"query")
    def test_verified_piece_preserves_partial_completion_evidence(self):
        row=candidate("",covered=3,complete=0)
        row["report"]["sample"].update(Checked=8,Singles=2)
        row["trial"]={"Status":"piece verified","Source":"web seed","Milliseconds":1000,"Requested":4096,"Detail":""}
        transfer,availability=evidence(row)
        self.assertIn("piece verified from web seed",transfer)
        self.assertIn("3/4 pieces advertised",availability)
        self.assertIn("2 pieces advertised by only one",availability)

    def test_discovery_silence_stays_unknown_even_after_web_seed_success(self):
        row=candidate("",covered=0,complete=0,active=0)
        row["report"].update(nodes_contacted=4,dht_responses=0)
        row["report"]["sample"]["Checked"]=0
        row["trial"]={"Status":"piece verified","Source":"web seed","Milliseconds":1000,"Requested":4,"Detail":""}
        transfer,availability=evidence(row)
        self.assertIn("piece verified",transfer)
        self.assertIn("coverage unknown",availability)
        self.assertIn("discovery received no replies",availability)
        row["report"]["dht_responses"]=1
        self.assertNotIn("discovery received no replies",evidence(row)[1])

    def test_equivalent_claims(self):
        corrupt = candidate("inconclusive")
        good = candidate("piece verified", seeds=3)
        third = candidate("piece verified")
        rows = [corrupt, good, third]
        verify_best(rows, lambda: None)
        self.assertIs(max(rows, key=rank), good)
        third["process"].communicate.assert_not_called()

    def test_trial_skips_ineligible_and_stops_at_success_or_budget(self):
        oversized, unknown = candidate("trial unavailable"), candidate("trial unavailable")
        oversized["report"]["eligible_trial_pieces"] = 0
        unknown["report"]["pieces"] = 0
        failed, good, last = candidate("trial unavailable"), candidate("piece verified"), candidate("piece verified")
        verify_best([oversized, unknown, failed, good, last], lambda: None)
        for row in (oversized, unknown, last):
            row["process"].communicate.assert_not_called()
        self.assertEqual(good["trial"]["Status"], "piece verified")
        misses = [candidate("inconclusive") for _ in range(3)]
        verify_best(misses, lambda: None)
        misses[-1]["process"].communicate.assert_not_called()

    def test_recommendation_separates_observed_transfer_and_coverage(self):
        partial = dict(candidate("",covered=1,complete=0),fileName="Partial",trial={"Status":"piece verified"})
        full = dict(candidate(""),fileName="Full")
        message = recommendation([partial,full])
        self.assertIn("Checker received one valid piece · Partial",message)
        self.assertIn("Strongest evidence of finishing · Full",message)
        self.assertIn("Completion coverage is incomplete",recommendation([partial]))
        self.assertIn("equally supported",recommendation([full,dict(full,fileName="Equal")]))

    def test_checked_https_add_uses_pinned_metadata(self):
        client=Mock()
        row={"fileUrl":"https://provider.invalid/current.torrent","report":{"hash":"checked"}}
        with self.assertRaises(ValueError):
            add_result(client,row,stopped="true")
        with patch("thc.ranking.merged_metadata",return_value=b"checked torrent"):
            add_result(client,dict(row,_torrent_bytes=b"checked torrent"),stopped="true")
        client.add_metadata.assert_called_once_with(b"checked torrent",stopped="true")
        client.call.assert_not_called()

    def test_collective_coverage_then_complete_then_active(self):
        full = candidate("", 4, 0, 2)
        partial = candidate("", 3, 0, 5)
        unknown = candidate("", 0, 0, 0)
        seed = candidate("", 4, 1, 1)
        self.assertEqual(sorted([partial,unknown,seed,full],key=rank,reverse=True),[seed,full,partial,unknown])

    def test_route_guard(self):
        import json
        p = {"proxy_type":"None","current_network_interface":"","current_interface_address":"",
             "dht":True,"i2p_enabled":False,"encryption":0,"bittorrent_protocol":0}
        client = Client(8080)
        client.call = Mock(return_value=json.dumps(p))
        client.check_network()
        for changes in ({"proxy_type":"SOCKS5"},{"current_network_interface":"vpn"},
                        {"current_interface_address":"127.0.0.1"},{"dht":False},
                        {"encryption":1},{"bittorrent_protocol":2},{"encryption":None},{"bittorrent_protocol":None}):
            client.call.return_value = json.dumps(p | changes)
            with self.assertRaises(ValueError):
                client.check_network()
        client.call.return_value = "{}"
        with self.assertRaises(ValueError):
            client.check_network()


class ProviderWidgetTests(unittest.TestCase):
    def tearDown(self):
        import gc
        gc.collect()

    def test_unknown_numbers_remain_selectable_in_real_table(self):
        import tkinter as tk
        from companion import provider_number
        root = tk.Tk()
        root.withdraw()
        window = Window(root)
        try:
            for value in (None, -1, 0):
                row = dict(fileName="Fixture", fileUrl="magnet:fixture", siteUrl="fixture",
                           fileSize=value, nbSeeders=value)
                window.choices.clear()
                window.render([row])
                window.toggle_selection("0")
                self.assertEqual(window.table.selection(), ("0",))
                self.assertEqual(provider_number(row, "nbSeeders"), 0 if value == 0 else -1)
            row.pop("fileSize")
            row.pop("nbSeeders")
            window.render([row])
            self.assertIn("Unknown", window.table.item("0", "values"))
        finally:
            window.worker.close()
            window.pool.shutdown(wait=True)
            root.destroy()


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.window = Window.__new__(Window)
        self.window.rows = [dict(fileName=f"Result {i}", fileUrl=f"magnet:{i}",
            fileSize=100, nbSeeders=i, siteUrl="provider") for i in range(7)]
        self.window.row_choices = Window.choice_keys(self.window.rows)
        self.window.choices = set()
        self.window.busy = False
        self.window.table = Mock()
        self.window.table.focus.return_value = ""
        self.window.table.get_children.return_value = ()
        self.window.status = Mock()
        self.window.selection_count = Mock()

    def test_sixth_choice_is_rejected_and_unchecking_frees_a_slot(self):
        window = self.window
        for i in range(6):
            window.toggle_selection(str(i))
        self.assertEqual(window.table.selection_set.call_args.args[0], list(map(str, range(5))))
        self.assertIn("Five torrents", window.status.set.call_args.args[0])
        window.toggle_selection("1")
        window.toggle_selection("5")
        self.assertEqual(window.table.selection_set.call_args.args[0], ["0", "2", "3", "4", "5"])
        window.clear_selection()
        self.assertEqual(window.table.selection_set.call_args.args[0], [])
        window.selection_count.set.assert_called_with("0 / 5 selected")

    def test_reranking_keeps_the_same_torrent_checked_and_focused(self):
        window = self.window
        window.toggle_selection("0")
        window.table.focus.return_value = "0"
        window.render(list(reversed(window.rows)))
        window.table.selection_set.assert_called_with(["6"])
        window.table.focus.assert_called_with("6")
        window.table.set.assert_any_call("6", "chosen", "☑")

    def test_identical_provider_rows_can_be_checked_individually(self):
        window = self.window
        window.render([dict(window.rows[0]) for _ in range(7)])
        window.toggle_selection("0")
        window.table.selection_set.assert_called_with(["0"])
        for i in range(1, 7):
            window.toggle_selection(str(i))
        window.table.selection_set.assert_called_with(["0", "1", "2", "3", "4"])

    def test_partial_results_keep_pending_choices_and_busy_input_is_ignored(self):
        window = self.window
        window.toggle_selection("0")
        window.toggle_selection("1")
        rows = window.rows[:2]
        window.busy = True
        window.render(rows[1:])
        window.clear_selection()
        window.toggle_selection("0")
        self.assertEqual(len(window.choices), 2)
        window.busy = False
        window.render(rows)
        window.table.selection_set.assert_called_with(["0", "1"])


class WindowBehaviorTests(unittest.TestCase):
    def tearDown(self):
        import gc
        gc.collect()

    def _make_window(self):
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        window = Window(root)
        return root, window

    def _cleanup(self, root, window):
        window.worker.close()
        window.pool.shutdown(wait=True)
        root.destroy()

    def _wait_idle(self, root, window, timeout=3.0):
        import time
        deadline = time.monotonic() + timeout
        while window.busy and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        root.update()
        self.assertFalse(window.busy, "Window stayed busy past timeout")

    def test_search_auth_error_prompts_login_and_connection_error_does_not(self):
        from thc.qbt_client import AuthError
        root, window = self._make_window()
        try:
            window.query.insert(0, "debian")
            # Connection error: NO login prompt.
            window.client.call = Mock(side_effect=ConnectionRefusedError("refused"))
            with patch("companion.simpledialog.askstring") as ask:
                window.search()
                self._wait_idle(root, window)
            ask.assert_not_called()
            self.assertIn("Local Web UI unavailable:", window.status.get())

            # AuthError: prompts login, runs login + search off main thread, notes truncation.
            def fake_call(route, **values):
                if route == "app/version":
                    raise AuthError("qBittorrent authentication required (HTTP 401)")
                if route == "auth/login":
                    return b"Ok."
                raise AssertionError(f"unexpected route {route}")

            def fake_search(query, cancel_event=None):
                self.assertIsNotNone(cancel_event)
                window.client.last_search_truncated = True
                return [{"fileName": "Debian", "fileUrl": "magnet:?xt=urn:btih:" + "a" * 40,
                         "siteUrl": "fixture", "fileSize": 1024, "nbSeeders": 5}]

            window.client.call = Mock(side_effect=fake_call)
            window.client.search = Mock(side_effect=fake_search)
            with patch("companion.simpledialog.askstring", side_effect=["alice", "secret"]) as ask:
                window.search()
                self._wait_idle(root, window)
                # Second background job runs login + search after prompt.
                self._wait_idle(root, window)
            self.assertEqual(ask.call_count, 2)
            self.assertIn("http://127.0.0.1:8080", ask.call_args_list[0].args[0] + " " + ask.call_args_list[0].args[1])
            self.assertIn("(showing first 500 results)", window.status.get())
        finally:
            self._cleanup(root, window)

    def test_search_cancellation_reports_cancelled_cleanly(self):
        import threading
        root, window = self._make_window()
        try:
            window.query.insert(0, "linux")
            window.client.call = Mock(return_value=b"v5.0")
            entered = threading.Event()
            def fake_search(query, cancel_event=None):
                entered.set()
                while cancel_event is not None and not cancel_event.is_set():
                    cancel_event.wait(0.01)
                raise InterruptedError("Search cancelled")
            window.client.search = Mock(side_effect=fake_search)
            window.search()
            self.assertTrue(entered.wait(2))
            window.cancel()
            self._wait_idle(root, window)
            self.assertEqual(window.status.get(), "Search cancelled.")
        finally:
            self._cleanup(root, window)

    def test_verify_budget_preserved_on_network_failure_and_mid_trial_cancel(self):
        root, window = self._make_window()
        try:
            row = {
                "fileName": "First",
                "fileUrl": "magnet:?xt=urn:btih:" + "a" * 40,
                "siteUrl": "fixture",
                "process": Mock(poll=Mock(return_value=0)),
                "report": {"hash": "a" * 40, "pieces": 1, "eligible_trial_pieces": 1,
                           "sample": {"Maps": 1, "Checked": 1, "Active": 1, "Complete": 1, "Covered": 1}},
            }
            window.sessions = [row]
            window.rows = [row]

            # Network check failure before any trial begins keeps self.used = False.
            window.check_network = Mock(side_effect=ValueError("proxy enabled"))
            def fail_before_trial(rows, check_network, cancel_event=None, on_progress=None):
                check_network()
            with patch("thc.ui.verify_best", side_effect=fail_before_trial):
                window.verify()
                self._wait_idle(root, window)
            self.assertFalse(window.used)
            self.assertIn("proxy enabled", window.status.get())

            # Cancelling after check_network() passes keeps self.used = True.
            window.check_network = Mock(return_value=None)
            def cancel_mid_trial(rows, check_network, cancel_event=None, on_progress=None):
                check_network()
                cancel_event.set()
                rows[0]["trial"] = {"Status": "trial cancelled", "Milliseconds": 10, "Requested": 0, "Detail": "Cancelled"}
                if on_progress:
                    on_progress(rows[0])
            with patch("thc.ui.verify_best", side_effect=cancel_mid_trial):
                window.verify()
                self._wait_idle(root, window)
            self.assertTrue(window.used)
        finally:
            self._cleanup(root, window)

    def test_verify_best_catches_per_candidate_timeout_and_parse_error(self):
        import subprocess
        first = dict(candidate("piece verified"), fileName="Timeout")
        first["process"].communicate.side_effect = subprocess.TimeoutExpired("verify", 33)
        second = dict(candidate("piece verified"), fileName="BadJson")
        second["process"].communicate.return_value = ("{not json", "")
        third = dict(candidate("piece verified"), fileName="Third")
        verify_best([first, second, third], lambda: None)
        self.assertEqual(first["trial"]["Status"], "inconclusive")
        self.assertEqual(second["trial"]["Status"], "inconclusive")
        third["process"].communicate.assert_not_called()

        partial = dict(candidate("piece verified"), fileName="Partial")
        partial["report"]["sample"]["Checked"] = 2
        verify_best([partial], lambda: None)
        self.assertEqual(partial["trial"]["Requested"], 0)
        self.assertEqual(partial["trial"]["Detail"], "")
        self.assertIsInstance(partial["trial"]["Milliseconds"], int)
        transfer, _ = evidence(partial)
        self.assertIn("piece verified", transfer)

    def test_verify_catches_per_candidate_timeout_error_cleanly(self):
        import subprocess
        root, window = self._make_window()
        try:
            row = dict(candidate("inconclusive"), fileName="First", fileUrl="magnet:?xt=urn:btih:" + "a" * 40)
            row["report"]["sample"]["Checked"] = 2
            window.sessions = [row]
            window.render(window.sessions)
            window.check_network = Mock(return_value=None)
            def fake_verify(rows, check_network, cancel_event=None, on_progress=None):
                check_network()
                raise subprocess.TimeoutExpired(cmd="healthchecker", timeout=33)
            def immediate(label, task, finish, progress=None, on_error=None):
                finish(task())
            with patch.object(window, "run", side_effect=immediate), \
                    patch("thc.ui.verify_best", side_effect=fake_verify):
                window.verify()
            self.assertTrue(window.used)
            self.assertIn("Verification ended early", window.status.get())
        finally:
            self._cleanup(root, window)

    def test_invalid_qbt_port_surfaces_error_without_crashing(self):
        import os
        with patch.dict(os.environ, {"QBT_PORT": "not-a-port"}):
            root, window = self._make_window()
        try:
            self.assertIsNone(window.client)
            self.assertIn("Invalid qBittorrent port", window.status.get())
            window.query.insert(0, "debian")
            with patch("companion.simpledialog.askstring") as prompt:
                window.search()
            prompt.assert_not_called()
            self.assertIn("Invalid qBittorrent port", window.status.get())
        finally:
            self._cleanup(root, window)

    def test_inspect_files_opens_scrollable_dialog_and_blocks_when_busy(self):
        import tkinter as tk
        from tkinter import ttk
        root, window = self._make_window()
        try:
            row = {
                "fileName": "Film",
                "fileUrl": "magnet:?xt=urn:btih:" + "a" * 40,
                "siteUrl": "fixture",
                "report": {
                    "metadata_name": "film",
                    "file_count": 2,
                    "size": 2048,
                    "piece_length": 1024,
                    "eligible_trial_pieces": 2,
                    "files": [{"path": "film.mkv", "length": 1536}, {"path": "notes.txt", "length": 512}],
                    "sample": {"Maps": 1, "Checked": 1, "Active": 1, "Complete": 1, "Covered": 1},
                    "pieces": 2,
                },
            }
            window.render([row])
            window.toggle_selection("0")
            window.busy = True
            with patch("companion.messagebox.showinfo") as info:
                window.inspect_files()
            info.assert_not_called()
            self.assertIn("check is running", window.status.get().lower())
            window.busy = False
            with patch("companion.messagebox.showinfo") as info:
                window.inspect_files()
            info.assert_not_called()
            dialogs = [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)]
            self.assertEqual(len(dialogs), 1)
            dialog = dialogs[0]
            texts = [w for w in dialog.winfo_children() if isinstance(w, tk.Text)]
            scrolls = [w for w in dialog.winfo_children() if isinstance(w, ttk.Scrollbar)]
            if not texts:
                for frame in dialog.winfo_children():
                    if isinstance(frame, ttk.Frame):
                        texts.extend(w for w in frame.winfo_children() if isinstance(w, tk.Text))
                        scrolls.extend(w for w in frame.winfo_children() if isinstance(w, ttk.Scrollbar))
            self.assertTrue(texts and scrolls)
            content = texts[0].get("1.0", "end")
            self.assertIn("2 KiB", content)
            self.assertIn("1.5 KiB", content)
            self.assertIn("512 B", content)
            dialog.destroy()
        finally:
            self._cleanup(root, window)

    def test_add_accepts_uppercase_schemes_and_does_not_mutate_shortlist_on_save_failure(self):
        root, window = self._make_window()
        try:
            for url in ("MAGNET:?xt=urn:btih:" + "a" * 40, "HTTPS://example.com/a.torrent"):
                row = {
                    "fileName": "Release", "fileUrl": url, "siteUrl": "s",
                    "report": {"hash": "a" * 40, "pieces": 1,
                               "sample": {"Covered": 1, "Maps": 1, "Complete": 1, "Active": 1, "Checked": 1}},
                }
                window.shortlist = {
                    "shortlist_version": 1, "query": "q", "chosen": None,
                    "candidates": [row], "observations": [{}],
                }
                window.shortlist_path = "C:/nonexistent/shortlist.json"
                window.render([row])
                window.toggle_selection("0")
                def immediate(label, task, finish, progress=None, on_error=None):
                    finish(task())
                with patch.object(window, "run", side_effect=immediate), \
                        patch("thc.ui.add_result", return_value=b"Ok.") as adder, \
                        patch("thc.ui.write_shortlist", side_effect=OSError("read-only")):
                    window.add()
                adder.assert_called_once()
                self.assertIsNone(window.shortlist["chosen"])
                self.assertIn("read-only", window.status.get())
        finally:
            self._cleanup(root, window)

    def test_update_shortlist_preserves_sources_and_leaves_memory_unchanged_on_error(self):
        root, window = self._make_window()
        try:
            src_a = {"fileName": "A", "fileUrl": "magnet:?xt=urn:btih:" + "a" * 40, "siteUrl": "s1"}
            src_b = {"fileName": "B", "fileUrl": "https://example.com/a.torrent", "siteUrl": "s2"}
            window.shortlist = {
                "shortlist_version": 1, "query": "q", "chosen": None,
                "candidates": [src_a, src_b], "observations": [{}, {}],
            }
            window.shortlist_path = "C:/tmp/shortlist.json"
            row = dict(candidate(""), fileName="A", fileUrl=src_a["fileUrl"],
                       siteUrl="s1", checked_at="2026-01-01T00:00:00+00:00",
                       sources=[src_a, src_b])
            row["report"]["sample"]["Checked"] = 2
            window.rows = [row]
            with patch("thc.ui.write_shortlist", side_effect=OSError("disk full")):
                window.update_shortlist()
            self.assertEqual(window.shortlist["observations"], [{}, {}])
            with patch("thc.ui.write_shortlist") as writer:
                window.update_shortlist()
            saved = writer.call_args.args[1]
            self.assertEqual(saved["observations"][0]["sources"], [src_a, src_b])
            self.assertEqual(saved["observations"][1]["sources"], [src_a, src_b])
        finally:
            self._cleanup(root, window)

    def test_render_shows_tracker_column_human_size_and_handles_missing_keys(self):
        root, window = self._make_window()
        try:
            row = {
                "fileSize": 1572864,
                "report": {
                    "pieces": 4, "size": 1572864,
                    "sample": {"Covered": 4, "Maps": 1, "Complete": 1, "Active": 1, "Checked": 1},
                    "tracker_scrape": {"attempted": 2, "responded": 1, "best_seeders": 7, "best_leechers": 3},
                },
            }
            window.render([row])
            cols = window.table["columns"]
            self.assertIn("tracker", cols)
            values = window.table.item("0", "values")
            tracker_idx = cols.index("tracker")
            transfer_idx = cols.index("transfer")
            availability_idx = cols.index("availability")
            self.assertIn("1.5 MiB", values)
            self.assertEqual(values[tracker_idx], "Tracker: 7 seed / 3 leech (1/2)")
            self.assertNotIn("Tracker:", values[transfer_idx])
            self.assertNotIn("Tracker:", values[availability_idx])
        finally:
            self._cleanup(root, window)

    def test_compare_progress_drains_queue_and_renders_once_per_tick(self):
        import queue
        root, window = self._make_window()
        try:
            row = {"fileName": "A", "fileUrl": "magnet:?xt=urn:btih:" + "a" * 40, "siteUrl": "s"}
            window.render([row])
            window.toggle_selection("0")
            captured = {}
            def capture_run(label, task, finish, progress=None, on_error=None):
                captured["progress"] = progress
            with patch.object(window, "run", side_effect=capture_run):
                window.compare()
            # Access queue via closure cells on captured progress function.
            q_obj = next(c.cell_contents for c in captured["progress"].__closure__
                         if isinstance(c.cell_contents, queue.Queue))
            q_obj.put(([row], 1, 3))
            q_obj.put(([row], 2, 3))
            q_obj.put(([row], 3, 3))
            with patch.object(window, "render") as mock_render:
                captured["progress"]()
            mock_render.assert_called_once()
            self.assertIn("3 of 3", window.status.get())
        finally:
            self._cleanup(root, window)

    def test_add_blocks_http_and_newline_injection_and_stale_keys_include_torrent_fields(self):
        from thc.ui import _STALE_COMPARE_KEYS
        for key in ("_torrent_bytes", "_torrent_sources", "sources"):
            self.assertIn(key, _STALE_COMPARE_KEYS)
        root, window = self._make_window()
        try:
            for bad_url in (
                "http://example.com/a.torrent",
                "magnet:?xt=urn:btih:" + "a" * 40 + "\nhttp://127.0.0.1/evil",
            ):
                row = {"fileName": "Bad", "fileUrl": bad_url, "siteUrl": "s"}
                window.choices.clear()
                window.render([row])
                window.toggle_selection("0")
                with patch("thc.ui.add_result", side_effect=AssertionError("must not call add_result")):
                    window.add()
                self.assertEqual(window.status.get(), "Unsupported download link.")
        finally:
            self._cleanup(root, window)

    def test_save_comparison_uses_write_atomic(self):
        import tempfile
        root, window = self._make_window()
        try:
            row = {"fileName": "A", "fileUrl": "magnet:?xt=urn:btih:" + "a" * 40, "siteUrl": "s"}
            window.render([row])
            window.toggle_selection("0")
            with tempfile.TemporaryDirectory() as tmp:
                dest = str(Path(tmp) / "comp.json")
                with patch("companion.filedialog.asksaveasfilename", return_value=dest), \
                        patch("thc.ui.paths.write_atomic") as atomic:
                    window.save_comparison()
                atomic.assert_called_once()
                self.assertEqual(atomic.call_args.args[0], Path(dest))
        finally:
            self._cleanup(root, window)
