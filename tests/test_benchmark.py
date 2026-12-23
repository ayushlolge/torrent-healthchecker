import unittest
import json
import os
import sys
from pathlib import Path
from unittest.mock import Mock, patch

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from benchmark import measure, proposed_rank, time_workflow, workflow_outcome, workflow_summary
from companion import rank
from field_reference import decision_outcome, observe, reference_budget_issue


def fixture(name,complete,singles):
    return {"fileName":name,"fileUrl":"magnet:"+name,"nbSeeders":100 if name=="seed" else 5,
            "process":Mock(),"report":{"hash":name,"pieces":4,
                "sample":{"Maps":4,"Active":4,"Complete":complete,"Covered":4,"Singles":singles}}}


class ProposedRankingTests(unittest.TestCase):
    def test_joint_abstention_and_unknown_costs_are_preserved(self):
        known = {"eligible":True, "outcome":"abstained", "reason":"No clear winner",
                 "check_payload_requested":0, "check_payload_received":0}
        missing = {"outcome":"inconclusive", "reason":"Worker failed"}
        listed = {"eligible":True, "outcome":"abstained", "reason":"Tied provider counts"}
        summary = workflow_summary([{"checker":known, "highest_listed":listed},
                                    {"checker":missing, "highest_listed":listed}])["checker"]
        for direction in ("requested", "received"):
            self.assertEqual(summary["check_payload_" + direction], 0)
            self.assertEqual(summary[direction + "_byte_statistics"],
                             {"count":1, "unknown_count":1, "median":0, "minimum":0, "maximum":0})
        paired = summary["versus_highest_listed"]
        self.assertEqual(paired["scoreable_pairs"], 0)
        self.assertEqual(paired["unscored_reasons"], {"both abstained":1, "listed abstained":1})
        self.assertEqual(paired["abstention_reasons"],
                         {"checker":{"No clear winner":1}, "listed":{"Tied provider counts":2}})

    def test_tied_and_missing_counts_do_not_prevent_checker_workflows(self):
        for counts in ((5,5), (None,5)):
            for policy in ("highest_listed", "compare_only", "checker"):
                with self.subTest(counts=counts, policy=policy):
                    rows = [fixture("seed",1,0), fixture("other",0,0)]
                    for row, count, key in zip(rows, counts, ("a"*40, "b"*40)):
                        row.update(nbSeeders=count, expected_info_hash=key)
                        row["report"]["hash"] = key
                    reference = {"a"*40:{"first_piece_seconds":1,"decision_to_first_piece_seconds":2}}
                    worker = Mock()
                    with patch("benchmark.CheckerWorker",return_value=worker), patch("benchmark.compare_candidates",return_value=(rows,{"ranking_ms":1})) as compare, patch("benchmark.verify_best"), patch("field_reference.observe",return_value=reference) as observe:
                        result = time_workflow(Mock(), {"candidates":rows}, policy, "test")
                    self.assertTrue(result["eligible"])
                    if policy == "highest_listed":
                        self.assertEqual(result["outcome"], "abstained")
                        compare.assert_not_called()
                        observe.assert_not_called()
                    else:
                        self.assertEqual(result["hash"], "a"*40)
                        self.assertTrue(result["reference_submitted"])
                        worker.close.assert_called_once()

    def test_verification_effect_uses_same_sample_and_real_verifier_entry_point(self):
        evidence_path = os.environ.get("HEALTHCHECK_TRIAL_EVIDENCE")
        trials = json.loads(Path(evidence_path).read_text()) if evidence_path else {
            "valid":{"Status":"piece verified","Requested":4,"Received":4,"Milliseconds":1},
            "corrupt":{"Status":"inconclusive","Detail":"piece hash mismatch","Requested":4,"Received":4,"Milliseconds":1},
            "silent":{"Status":"inconclusive","Requested":0,"Received":0,"Milliseconds":1}}
        scenarios = [
            (False,"valid","corrupt","confirmed choice","a"*40),
            (False,"corrupt","valid","changed choice","b"*40),
            (True,"corrupt","valid","abstention resolved","b"*40),
            (True,"corrupt","silent","still undecided",None),
            (False,"silent","corrupt","unchanged without verification evidence","a"*40)]
        for tied, first, second, effect, expected in scenarios:
            with self.subTest(effect=effect):
                rows = [fixture("seed",1,0), fixture("other",1 if tied else 0,0)]
                for row, key, mode in zip(rows, ("a"*40, "b"*40), (first,second)):
                    row["expected_info_hash"] = row["report"]["hash"] = key
                    row["process"].communicate.return_value = (json.dumps(trials[mode]), None)
                # verify_best remains real. Only discovery/session transport and
                # the independent reference client are replaced in this layer.
                worker = Mock()
                reference = {key:{"first_piece_seconds":1,"decision_to_first_piece_seconds":2} for key in ("a"*40,"b"*40)}
                with patch("benchmark.CheckerWorker",return_value=worker), patch("benchmark.compare_candidates",return_value=(rows,{"ranking_ms":1})) as compare, patch("field_reference.observe",return_value=reference) as observe:
                    result = time_workflow(Mock(), {"candidates":rows}, "checker", "test")
                compare.assert_called_once()
                worker.close.assert_called_once()
                self.assertEqual(result["verification_effect"], effect)
                self.assertEqual(result.get("hash"), expected)
                self.assertEqual(result["comparison_choice"], None if tied else "a"*40)
                requested = sum(trial["Requested"] for trial in result["trials"])
                self.assertEqual(result["check_payload_requested"], requested)
                self.assertLessEqual(requested, 8 << 20)
                self.assertEqual(result["check_payload_received"],sum(trial["Received"] for trial in result["trials"]))
                if expected is None:
                    observe.assert_not_called()
                    self.assertFalse(result["reference_submitted"])
                else:
                    self.assertEqual(observe.call_args.args[2], [expected])
                if first == "valid":
                    rows[1]["process"].communicate.assert_not_called()
                else:
                    rows[1]["process"].communicate.assert_called_once_with("verify\n", timeout=33)

    def test_summary_keeps_abstention_submission_failure_and_late_arrival_distinct(self):
        base = {"eligible":True,"decision_window_seconds":40,"decision_seconds":2,
                "check_payload_requested":4,"check_payload_received":4}
        arms = [dict(base,outcome="started",hash="a",reference_submitted=True,decision_to_first_piece_seconds=10),
                dict(base,outcome="started",hash="b",reference_submitted=True,decision_to_first_piece_seconds=41),
                dict(base,outcome="abstained",reason="No clear winner",reference_submitted=False),
                dict(base,outcome="inconclusive",hash="c",reference_submitted=False,reason="add failed"),
                dict(base,outcome="inconclusive",hash="d",reference_submitted=True,reason="stage failed"),
                {"eligible":False,"outcome":"unscorable","reason":"same torrent"}]
        result = workflow_summary([{"checker":arm} for arm in arms])["checker"]
        self.assertEqual(result["eligible_searches"],5)
        self.assertEqual(result["recommendations"],4)
        self.assertEqual(result["submissions"],3)
        self.assertEqual(result["native_starts_per_eligible_search"],1/5)
        self.assertEqual(result["native_starts_per_submission"],1/3)
        self.assertEqual(result["late_native_starts"],1)
        self.assertEqual(result["abstentions_by_reason"],{"No clear winner":1})
        self.assertEqual(result["check_payload_requested"],20)
        self.assertEqual(len(result["decision_seconds"]),5)
        self.assertIsNone(workflow_summary([])["checker"]["native_starts_per_submission"])

    def test_paired_summary_matches_hand_count_and_keeps_same_hash_separate(self):
        def arm(key, seconds):
            return dict(eligible=True, reference_submitted=True, hash=key,
                        outcome="started" if seconds is not None else "window elapsed",
                        decision_to_first_piece_seconds=seconds, decision_window_seconds=40,
                        decision_seconds=2, check_payload_requested=4)

        # Hand count: checker only 2 (one same hash), listed only 1,
        # both 1 with a -1 second difference, neither 1, excluded 2.
        runs = [
            {"checker":arm("a",39), "highest_listed":arm("b",41)},
            {"checker":arm("a",None), "highest_listed":arm("b",10)},
            {"checker":arm("a",9), "highest_listed":arm("b",10)},
            {"checker":dict(arm("a",None),trial={"Status":"piece verified"}), "highest_listed":arm("b",None)},
            {"checker":arm("a",10), "highest_listed":arm("a",None)},
            {"checker":arm("a",10), "highest_listed":dict(outcome="abstained",reason="Missing provider counts")},
            {"checker":dict(arm("a",10),outcome="inconclusive"), "highest_listed":arm("b",10)},
        ]
        result = workflow_summary(runs)["checker"]["versus_highest_listed"]
        self.assertEqual(result["scoreable_pairs"],5)
        self.assertEqual({key:value["total"] for key,value in result["cells"].items()},
                         {"checker_only":2, "listed_only":1, "both":1, "neither":1})
        self.assertEqual(result["cells"]["checker_only"]["same_hash"],1)
        self.assertEqual(result["cells"]["checker_only"]["different_hash"],1)
        self.assertEqual(result["both_started_checker_minus_listed_seconds"],[-1])
        self.assertEqual(result["both_started_timing_outcomes"],{"checker faster":1})
        self.assertEqual(result["unscored_reasons"],{"listed abstained":1,"incomplete observation":1})

    def test_submission_state_survives_reference_staging_failure(self):
        rows = [dict(fixture("seed",1,0),expected_info_hash="a"*40),
                dict(fixture("other",0,0),expected_info_hash="b"*40)]
        def failed_observe(*args, **kwargs):
            kwargs["submission"]["reference_submitted"] = True
            raise RuntimeError("stage failed")
        with patch("field_reference.observe",side_effect=failed_observe):
            result = time_workflow(Mock(), {"candidates":rows}, "highest_listed", "test")
        self.assertEqual(result["outcome"],"inconclusive")
        self.assertTrue(result["reference_submitted"])

    def test_reference_budget_accounts_for_short_final_piece(self):
        report={"hash":"large","piece_length":8388608,"pieces":959,"size":8043306494}
        issue=reference_budget_issue([report])
        self.assertEqual(issue["candidates"][0]["smallest_piece_bytes"],7020030)
        small_last={"hash":"short","piece_length":8388608,"pieces":2,"size":8388618}
        self.assertIsNone(reference_budget_issue([small_last]))

    def test_completion_can_disagree_with_startup(self):
        reference={"first":{"first_piece_seconds":1,"completed_seconds":None},
                   "second":{"first_piece_seconds":2,"completed_seconds":8}}
        self.assertEqual(decision_outcome("first","second",reference,False),"both selected results started")
        self.assertEqual(decision_outcome("first","second",reference,False,"completed_seconds"),"listed choice alone completed")

    def test_redundancy_is_experimental_and_uses_independent_outcomes(self):
        seed,collective=fixture("seed",1,1),fixture("collective",0,0)
        self.assertIs(max([seed,collective],key=rank),seed)
        self.assertIs(max([seed,collective],key=proposed_rank),collective)
        reference={"seed":{"first_piece_seconds":None,"completed_seconds":None},
                   "collective":{"first_piece_seconds":2,"completed_seconds":8}}
        def verify(rows,guard):
            rows[0]["trial"]={"Status":"piece verified","Milliseconds":1,"Requested":4,"Received":4}
        with patch("benchmark.compare_candidates",return_value=([collective,seed],{"ranking_ms":1})) as compare, \
                patch("benchmark.verify_best",side_effect=verify) as trials, \
                patch("field_reference.observe",return_value=reference) as observe:
            result=measure(Mock(),[seed,collective],"temporary-reference",complete=True)
        self.assertEqual(trials.call_count,2)
        self.assertIsNotNone(compare.call_args.kwargs["worker"])
        self.assertEqual(observe.call_args.args[2],["seed","collective"])
        self.assertEqual(result["checker"]["hash"],"seed")
        self.assertEqual(result["proposed"]["hash"],"collective")
        self.assertEqual(result["proposed_outcome"],"checker choice alone completed")
        self.assertEqual(result["outcome"],"neither selected result completed")
        self.assertEqual(result["first_piece_outcome"],"neither selected result started")
        self.assertEqual(result["proposed"]["observed_check_payload_bytes"],4)
        self.assertIsNone(result["highest_listed"]["estimated_ms_to_first_verified_piece"])

    def test_listed_clock_starts_before_submission_and_skips_checker(self):
        rows = [dict(fixture("seed",1,1),expected_info_hash="a"*40),
                dict(fixture("other",0,2),expected_info_hash="b"*40)]
        reference = {"a"*40: {"first_piece_seconds":1.25,"decision_to_first_piece_seconds":1.75}}
        with patch("benchmark.compare_candidates") as compare, patch("field_reference.observe",return_value=reference) as observe:
            result = time_workflow(Mock(),{"candidates":rows},"highest_listed","test")
        compare.assert_not_called()
        self.assertEqual(observe.call_args.args[1],rows[:1])
        self.assertGreater(observe.call_args.kwargs["decision_started"],0)
        self.assertEqual(result["check_payload_requested"],0)
        self.assertEqual(result["decision_to_first_piece_seconds"],1.75)

    def test_late_native_piece_is_retained_but_misses_equal_deadline(self):
        run = {"checker":{"outcome":"started","decision_to_first_piece_seconds":50.569},
               "highest_listed":{"outcome":"window elapsed","decision_to_first_piece_seconds":None}}
        self.assertEqual(workflow_outcome(run,40),"neither started within the decision window")
        run["checker"]["decision_to_first_piece_seconds"]=30
        self.assertEqual(workflow_outcome(run,40),"checker alone started within the decision window")

    def test_missing_listed_estimate_stays_unscorable(self):
        row=fixture("seed",1,1)
        row["nbSeeders"]=-1
        client=Mock()
        self.assertEqual(measure(client,[row,row])["outcome"],"unscorable")
        client.check_network.assert_not_called()

    def test_compare_only_uses_completion_leader_without_trial_payload(self):
        for tied in (False, True):
            with self.subTest(tied=tied):
                seed = dict(fixture("seed",1,0),expected_info_hash="a"*40)
                other = dict(fixture("other",1 if tied else 0,0),expected_info_hash="b"*40)
                for row in (seed,other):
                    row["report"]["hash"] = row["expected_info_hash"]
                reference = {"a"*40:{"first_piece_seconds":1,"completed_seconds":2,
                    "decision_to_first_piece_seconds":3,"decision_to_completion_seconds":4}}
                worker=Mock()
                with patch("benchmark.CheckerWorker",return_value=worker), patch("benchmark.compare_candidates",return_value=([other,seed],{"ranking_ms":1})), patch("benchmark.verify_best") as verify, patch("field_reference.observe",return_value=reference) as observe:
                    result=time_workflow(Mock(),{"candidates":[seed,other],"small_completion_fixture":True},"compare_only","test")
                verify.assert_not_called()
                worker.close.assert_called_once()
                self.assertEqual(result["check_payload_requested"],0)
                self.assertEqual(result["check_payload_received"],0)
                self.assertEqual(result["trials"],[])
                if tied:
                    observe.assert_not_called()
                    self.assertEqual(result["outcome"],"abstained")
                else:
                    self.assertEqual(observe.call_args.args[1],[seed])
                    self.assertTrue(observe.call_args.kwargs["complete"])
                    self.assertGreater(observe.call_args.kwargs["decision_started"],0)
                    self.assertEqual(result["decision_to_first_piece_seconds"],3)
                    self.assertEqual(result["decision_to_completion_seconds"],4)

    def test_three_workflows_keep_failures_late_arrivals_and_completion_separate(self):
        run = {"highest_listed":{"outcome":"started","decision_to_first_piece_seconds":12},
               "compare_only":{"outcome":"started","decision_to_first_piece_seconds":8},
               "checker":{"outcome":"started","decision_to_first_piece_seconds":50}}
        self.assertEqual(workflow_outcome(run,40),"compare_only faster")
        self.assertEqual(workflow_outcome(run,40,"decision_to_completion_seconds"),"none completed within the decision window")
        run["checker"]["decision_to_completion_seconds"]=30
        self.assertEqual(workflow_outcome(run,40,"decision_to_completion_seconds"),"checker alone completed within the decision window")
        run["compare_only"]["outcome"]="abstained"
        self.assertEqual(workflow_outcome(run,40),"inconclusive")
        self.assertEqual(workflow_outcome(run,40,policies=("highest_listed","checker")),"highest_listed alone started within the decision window")

    def test_reference_clock_includes_staging_and_retains_late_native_piece(self):
        for complete in (False,True):
            with self.subTest(complete=complete):
                now=[0]
                info_calls=0
                def call(route,**values):
                    nonlocal info_calls
                    if route=="torrents/info":
                        info_calls+=1
                        if info_calls==1:
                            return b"[]"
                        now[0]=3
                        return b'[{"hash":"fixture","state":"stoppedDL","completed":0,"dl_limit":32768,"total_size":4}]'
                    if route=="torrents/pieceStates":
                        now[0]=41
                        return b"[2,2]" if complete else b"[2,0]"
                    return b"Ok."
                client=Mock()
                client.call.side_effect=call
                submission = {"reference_submitted":False}
                with patch("field_reference.time.monotonic",side_effect=lambda:now[0]):
                    result=observe(client,[{"fileUrl":"magnet:fixture"}],["fixture"],"test",
                                   decision_started=0,complete=complete,submission=submission)["fixture"]
                self.assertTrue(submission["reference_submitted"])
                self.assertEqual(result["first_piece_seconds"],38)
                self.assertEqual(result["decision_to_first_piece_seconds"],41)
                self.assertEqual(result["decision_to_completion_seconds"],41 if complete else None)
                client.call.assert_any_call("torrents/stop",hashes="fixture")
