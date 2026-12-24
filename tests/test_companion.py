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
