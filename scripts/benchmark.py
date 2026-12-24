"""Compare two acceptable public search results using a shared observation of each."""
import argparse
import getpass
import json
import os
import sys
import time
import re
import tempfile
from collections import Counter
from pathlib import Path
from statistics import median
from urllib.parse import urlsplit
from fractions import Fraction
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from thc.paths import EXE
from thc.qbt_client import Client
from thc.ranking import completion_leaders, rank, trial_candidates
from thc.worker_client import CheckerWorker, close_proc as close, compare_candidates, prepare_candidate, verify_best


def proposed_rank(row):
    """Experimental tie-break using redundancy before complete-copy reports."""
    report=row["report"]
    s=report["sample"]
    coverage=Fraction(s["Covered"],report["pieces"]) if s["Maps"] and report["pieces"] else -1
    redundancy=-Fraction(s["Singles"],s["Covered"]) if "Singles" in s and s["Covered"] else -1
    return coverage,redundancy,s["Complete"],s["Active"]


WORKFLOW_POLICIES = ("highest_listed", "compare_only", "checker")


def verification_effect(initial_choice, selected):
    """Classify the decision using the same sample before and after the trial."""
    if selected is None:
        return "still undecided"
    verified = selected.get("trial", {}).get("Status") == "piece verified"
    if not verified:
        return "unchanged without verification evidence"
    if initial_choice is None:
        return "abstention resolved"
    return "confirmed choice" if selected["report"]["hash"] == initial_choice else "changed choice"


def _tracker_scrape_summary(rows):
    summaries = {}
    for row in rows:
        report = row.get("report")
        scrape = report.get("tracker_scrape") if isinstance(report, dict) else None
        if isinstance(scrape, dict) and report.get("hash"):
            summaries[report["hash"]] = {
                "attempted": scrape.get("attempted", 0),
                "responded": scrape.get("responded", 0),
                "best_seeders": scrape.get("best_seeders", 0),
                "best_leechers": scrape.get("best_leechers", 0),
                "best_completed": scrape.get("best_completed", 0),
            }
    return summaries


def workflow_summary(runs):
    """Keep search utility, submission success, abstentions and timing distinct.
    decision_seconds captures policy decision/check time before staging_s."""
    summary = {}
    for policy in WORKFLOW_POLICIES:
        arms = [run[policy] for run in runs if policy in run]
        eligible = [arm for arm in arms if arm.get("eligible") is True]
        submitted = [arm for arm in eligible if arm.get("reference_submitted") is True]
        within = [arm for arm in submitted if arm.get("decision_to_first_piece_seconds") is not None
                  and arm["decision_to_first_piece_seconds"] <= arm["decision_window_seconds"]]
        late = [arm for arm in submitted if arm.get("decision_to_first_piece_seconds") is not None
                and arm["decision_to_first_piece_seconds"] > arm["decision_window_seconds"]]
        summary[policy] = {
            "recorded_arms": len(arms), "eligible_searches": len(eligible),
            "eligibility_unrecorded": sum("eligible" not in arm for arm in arms),
            "recommendations": sum(arm.get("hash") is not None for arm in eligible),
            "submissions": len(submitted), "native_starts_within_deadline": len(within),
            "native_starts_per_eligible_search": len(within)/len(eligible) if eligible else None,
            "native_starts_per_submission": len(within)/len(submitted) if submitted else None,
            "late_native_starts": len(late),
            "abstentions_by_reason": dict(Counter(arm.get("reason", "Unknown") for arm in eligible
                                                  if arm["outcome"] == "abstained")),
            "failures_by_reason": dict(Counter(arm.get("reason", arm["outcome"]) for arm in arms
                                               if arm["outcome"] in ("inconclusive", "unscorable"))),
            "verification_effects": dict(Counter(arm["verification_effect"] for arm in eligible
                                                  if "verification_effect" in arm)),
            "decision_seconds": [arm["decision_seconds"] for arm in eligible if "decision_seconds" in arm],
        }
        timings = summary[policy]["decision_seconds"]
        summary[policy]["decision_statistics"] = sample_statistics(timings)
        staging_timings = [
            arm["staging_s"]
            for arm in eligible
            if isinstance(arm.get("staging_s"), (int, float)) and not isinstance(arm.get("staging_s"), bool)
        ]
        if staging_timings:
            summary[policy]["staging_statistics"] = sample_statistics(staging_timings)
        scrapes = [
            entry
            for arm in arms
            if isinstance(arm.get("tracker_scrape"), dict)
            for entry in arm["tracker_scrape"].values()
            if isinstance(entry, dict)
        ]
        if scrapes:
            summary[policy]["tracker_scrape"] = {
                "candidates": len(scrapes),
                "candidates_responded": sum(1 for entry in scrapes if (entry.get("responded") or 0) > 0),
                "best_seeders_max": max((entry.get("best_seeders") or 0) for entry in scrapes),
            }
        for direction in ("requested", "received"):
            field = "check_payload_" + direction
            values = [arm[field] for arm in arms
                      if isinstance(arm.get(field), int) and not isinstance(arm[field], bool) and arm[field] >= 0]
            summary[policy][field] = sum(values)
            summary[policy][direction + "_byte_statistics"] = dict(
                sample_statistics(values), unknown_count=len(arms)-len(values))
        if policy != "highest_listed":
            summary[policy]["versus_highest_listed"] = paired_summary(runs, policy)
    return summary



def sample_statistics(values):
    return {"count":len(values), "median":median(values) if values else None,
            "minimum":min(values) if values else None, "maximum":max(values) if values else None}


def followup_summary(runs):
    """Count later working alternatives only after both native observations finish."""
    result = {}
    for policy in WORKFLOW_POLICIES:
        abstentions = [run for run in runs if run.get(policy, {}).get("outcome") == "abstained"]
        complete = []
        evaluable_choices = 0
        choice_started = 0
        alternative_only = 0
        for run in runs:
            selected_hash = run.get(policy, {}).get("hash")
            observations = run.get("candidate_followups", [])
            if selected_hash and len(observations) == 2 and all(
                    item.get("reference_submitted") is True and
                    item.get("outcome") in ("started", "window elapsed") and
                    (item["outcome"] != "started" or item.get("first_piece_seconds") is not None)
                    for item in observations):
                started = {item["hash"]:item.get("first_piece_seconds") is not None and
                           item["first_piece_seconds"] <= item["reference_window_seconds"]
                           for item in observations}
                if len(started) == 2 and selected_hash in started:
                    evaluable_choices += 1
                    choice_started += started[selected_hash]
                    alternative_only += not started[selected_hash] and any(started.values())
        for run in abstentions:
            observations = run.get("candidate_followups", [])
            if len(observations) == 2 and len({item.get("hash") for item in observations}) == 2 and all(
                    item.get("hash") and item.get("reference_submitted") is True
                    and item.get("outcome") in ("started", "window elapsed")
                    and (item["outcome"] != "started" or item.get("first_piece_seconds") is not None)
                    for item in observations):
                complete.append(observations)
        working = sum(any(item.get("first_piece_seconds") is not None and
                          item["first_piece_seconds"] <= item["reference_window_seconds"]
                          for item in observations) for observations in complete)
        result[policy] = {"abstentions":len(abstentions), "fully_observed":len(complete),
                          "incomplete_observations":len(abstentions)-len(complete),
                          "later_working_alternative":working,
                          "fraction_with_later_working_alternative":working/len(complete) if complete else None,
                          "evaluable_recommendations":evaluable_choices,
                          "chosen_started_in_followup":choice_started,
                          "only_alternative_started_in_followup":alternative_only}
    return result


def followup_candidate(client, case, folder, rate):
    from field_reference import observe, REFERENCE_WINDOW
    row, key = case["candidate"], case["hash"]
    # Identify the original source again before using a saved identity for staging.
    with tempfile.TemporaryDirectory() as temporary:
        _, actual = prepare_candidate(row, temporary, 0)
    if actual != key:
        raise ValueError("Follow-up source identity changed")
    client.check_network()
    submission = {"reference_submitted":False}
    base = {"hash":key, "fileName":row["fileName"], "reference_window_seconds":REFERENCE_WINDOW,
            "reference_rate_bytes_per_second":rate, "clock":"seconds from native start",
            "check_payload_requested":0, "check_payload_received":0}
    try:
        observed = observe(client, [row], [key], folder, rate=rate, submission=submission)[key]
        return dict(base, **submission, **observed,
                    outcome="started" if observed["first_piece_seconds"] is not None else "window elapsed")
    except (OSError, ValueError, RuntimeError) as exc:
        return dict(base, **submission, outcome="inconclusive", reason=str(exc))


def paired_summary(runs, policy):
    cells = {name:{"total":0, "same_hash":0, "different_hash":0}
             for name in ("checker_only", "listed_only", "both", "neither")}
    excluded = Counter()
    abstention_reasons = {name: Counter() for name in ("checker", "listed")}
    differences = []
    timing_outcomes = Counter()
    for run in runs:
        checker, listed = run.get(policy), run.get("highest_listed")
        if not checker or not listed:
            excluded["missing policy arm"] += 1
            continue
        if checker.get("outcome") == "abstained" or listed.get("outcome") == "abstained":
            for name, arm in (("checker", checker), ("listed", listed)):
                if arm.get("outcome") == "abstained":
                    abstention_reasons[name][arm.get("reason", "Unknown")] += 1
            reason = ("both abstained" if checker.get("outcome") == listed.get("outcome") == "abstained"
                      else "listed abstained" if listed.get("outcome") == "abstained" else "checker abstained")
            excluded[reason] += 1
            continue
        if any(arm.get("eligible") is not True or arm.get("reference_submitted") is not True or
               arm.get("outcome") not in ("started", "window elapsed") for arm in (checker, listed)):
            excluded["incomplete observation"] += 1
            continue
        if not checker.get("hash") or not listed.get("hash"):
            excluded["missing identity"] += 1
            continue
        horizon = checker.get("decision_window_seconds")
        if horizon is None or horizon != listed.get("decision_window_seconds"):
            excluded["different or unknown deadlines"] += 1
            continue
        a, b = checker.get("decision_to_first_piece_seconds"), listed.get("decision_to_first_piece_seconds")
        if any(arm["outcome"] == "started" and value is None for arm, value in ((checker,a),(listed,b))):
            excluded["incomplete observation"] += 1
            continue
        a_started, b_started = a is not None and a <= horizon, b is not None and b <= horizon
        cell = {(True, True):"both", (True, False):"checker_only",
                (False, True):"listed_only", (False, False):"neither"}[(a_started, b_started)]
        relation = "same_hash" if checker["hash"] == listed["hash"] else "different_hash"
        cells[cell]["total"] += 1
        cells[cell][relation] += 1
        if cell == "both":
            differences.append(round(a-b, 3))
            timing_outcomes[workflow_outcome(run, horizon, policies=(policy, "highest_listed"))] += 1
    return {"scoreable_pairs":sum(cell["total"] for cell in cells.values()),
            "cells":cells, "unscored_reasons":dict(excluded),
            "abstention_reasons":{name:dict(reasons) for name,reasons in abstention_reasons.items()},
            "both_started_checker_minus_listed_seconds":differences,
            "both_started_difference_statistics":sample_statistics(differences),
            "both_started_timing_outcomes":dict(timing_outcomes)}

def workflow_outcome(run, horizon, metric="decision_to_first_piece_seconds", policies=None):
    """Each arm was observed for a full transfer window after staging.
    Score only the shared time from the user's decision."""
    if metric not in ("decision_to_first_piece_seconds", "decision_to_completion_seconds"):
        raise ValueError("Unknown workflow metric")
    if policies is None:
        policies = [p for p in WORKFLOW_POLICIES if p in run]
    if len(policies) < 2:
        return "inconclusive"
    if any(run[p]["outcome"] not in ("started", "window elapsed") for p in policies):
        return "inconclusive"
    times = {p:run[p].get(metric) for p in policies}
    arrived = [p for p in policies if times[p] is not None and times[p] <= horizon]
    verb = "completed" if metric == "decision_to_completion_seconds" else "started"
    if not arrived:
        subject = "neither" if len(policies) == 2 else "none"
        return subject + " " + verb + " within the decision window"
    if len(arrived) == 1:
        return arrived[0] + " alone " + verb + " within the decision window"
    fastest = min(times[p] for p in arrived)
    winners = [p for p in arrived if times[p] <= fastest + .25]
    if len(winners) > 1:
        return "tie within polling resolution"
    return winners[0] + " faster"


def measure(client, selected, reference_folder=None, complete=False, worker=None):
    if len(selected)!=2:
        raise ValueError("Select two acceptable results")
    if any(r.get("nbSeeders") is None or int(r["nbSeeders"]) < 0 for r in selected):
        return {"outcome": "unscorable", "reason": "Provider seed estimate missing"}
    sessions = []
    owns_worker=worker is None
    if owns_worker:
        worker=CheckerWorker(EXE)
    try:
        rows,metrics=compare_candidates(selected,client.check_network,worker=worker)
        # compare_candidates returns rank order. Restore input order before
        # applying stable policy ties or pairing with reference downloads.
        positions={}
        for index,row in enumerate(selected):
            positions.setdefault(row["fileUrl"],index)
        sessions=sorted((r for r in rows if "report" in r),key=lambda r:positions[r["fileUrl"]])
        errors=[r["error"] for r in rows if "error" in r]
        if errors:
            return {"outcome":"inconclusive","errors":errors,"comparison_metrics":metrics}
        shortlist_ms = metrics["ranking_ms"]
        if len(sessions)!=2:
            return {"outcome":"excluded","reason":"Duplicate torrent info hash","comparison_metrics":metrics}
        if sessions[0]["report"]["hash"] == sessions[1]["report"]["hash"]:
            return {"outcome":"excluded","reason":"Same torrent info hash"}
        ranked = sorted(sessions,key=rank,reverse=True)
        proposed = sorted(sessions,key=proposed_rank,reverse=True)
        listed = max(sessions,key=lambda r:int(r["nbSeeders"]))
        # Observe each candidate once, concurrently, so both strategies use the
        # same transfers. Reconstruct the sequential policy cost from their timings.
        client.check_network()
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda row: verify_best([row],lambda: None), sessions))
        def replay(order):
            checks = []
            for row in trial_candidates(order):
                checks.append(row)
                if row["trial"]["Status"] == "piece verified":
                    return row, checks
            return order[0], checks

        chosen, attempted = replay(ranked)
        def summary(row, checks):
            verified = row.get("trial", {}).get("Status")=="piece verified"
            elapsed = shortlist_ms + sum(r["trial"]["Milliseconds"] for r in checks)
            observed=[r["trial"].get("Received") for r in checks]
            return {"choice":row["fileName"],"hash":row["report"]["hash"],"verified":verified,
                    "estimated_ms_to_first_verified_piece":elapsed if verified and checks else None,
                    "extra_check_bytes":sum(r["trial"]["Requested"] for r in checks),
                    "observed_check_payload_bytes":sum(observed) if all(n is not None for n in observed) else None,
                    "inconclusive_checks":sum(r["trial"]["Status"]=="inconclusive" for r in checks),
                    "full_completion":"unmeasured"}
        a,b = summary(chosen,attempted),summary(listed,[])
        proposed_choice, proposed_attempts = replay(proposed)
        c=summary(proposed_choice,proposed_attempts)
        outcome = ("both failed to verify" if not a["verified"] and not b["verified"] else
                   "tie" if a["verified"] == b["verified"] else
                   "checker verified" if a["verified"] else "listed choice verified")
        collected = [r["trial"] for r in sessions if "trial" in r]
        result = {"outcome":outcome,"checker":a,"highest_listed":b,
                "observation_check_requested_bytes":sum(r.get("trial",{}).get("Requested",0) for r in sessions),
                "observation_check_received_bytes":(sum(t["Received"] for t in collected)
                    if all("Received" in t for t in collected) else None),
                "comparison_metrics":metrics,"shared_discovery":True,
                "proposed":c,"proposed_rule":"coverage, fewer singly advertised pieces, complete-copy reports, responding peers",
                "listed_count_tie":int(sessions[0]["nbSeeders"])==int(sessions[1]["nbSeeders"]),
                "observations":[{"name":r["fileName"],"seeds":r["nbSeeders"],
                                 "sample":r["report"],"trial":r.get("trial")} for r in sessions]}
        tracker_scrapes = _tracker_scrape_summary(sessions)
        if tracker_scrapes:
            result["tracker_scrape"] = tracker_scrapes
        if reference_folder is not None:
            from field_reference import observe, decision_outcome, reference_budget_issue
            result["checker_trial_outcome"] = result.pop("outcome")
            issue=reference_budget_issue([r["report"] for r in sessions])
            if issue:
                result["outcome"]="reference unscorable"
                result["reference_budget_issue"]=issue
                return result
            reference = observe(client,selected,[r["report"]["hash"] for r in sessions],
                                reference_folder,complete=complete)
            result["qbittorrent"] = reference
            result["outcome"] = decision_outcome(a["hash"],b["hash"],reference,result["listed_count_tie"])
            result["proposed_outcome"] = decision_outcome(c["hash"],b["hash"],reference,result["listed_count_tie"])
            if complete:
                result["first_piece_outcome"] = result["outcome"]
                result["proposed_first_piece_outcome"] = result["proposed_outcome"]
                result["outcome"] = decision_outcome(a["hash"],b["hash"],reference,result["listed_count_tie"],"completed_seconds")
                result["proposed_outcome"] = decision_outcome(c["hash"],b["hash"],reference,result["listed_count_tie"],"completed_seconds")
            for summary in (a,b,c):
                elapsed = reference[summary["hash"]]["completed_seconds"]
                summary["reference_first_piece_seconds"]=reference[summary["hash"]]["first_piece_seconds"]
                summary["reference_completed_seconds"]=elapsed
                summary["full_completion"] = ("completed" if elapsed is not None else
                                              "window elapsed" if complete else "unmeasured")
        return result
    finally:
        for row in sessions:
            if row["process"].poll() is None:
                close(row["process"])
        if owns_worker:
            worker.close()


def time_workflow(client, case, policy, folder, reference_rate=32768):
    """Time one actual decision and download in a fresh reference profile.
    Records policy decision_seconds separately from reference staging_s."""
    from field_reference import observe, REFERENCE_RATE, REFERENCE_WINDOW, reference_budget_issue
    rows = case["candidates"]
    if policy not in WORKFLOW_POLICIES or len(rows) != 2:
        raise ValueError("Expected a two-result workflow and a known policy")
    counts = [int(row["nbSeeders"]) if row.get("nbSeeders") is not None else -1 for row in rows]
    listed_issue = ("Missing provider counts" if min(counts) < 0 else
                    "Tied provider counts" if counts[0] == counts[1] else None)
    # Establish expected identities before either clock starts. Use saved hashes
    # or identify a magnet locally. Never fetch the baseline's provider URL here.
    hashes = []
    observations = case.get("observations", [])
    with tempfile.TemporaryDirectory() as tmp:
        for i, row in enumerate(rows):
            key = row.get("expected_info_hash")
            if not key and len(observations) == len(rows):
                key = observations[i].get("report", {}).get("hash")
            if not key and urlsplit(row["fileUrl"]).scheme == "magnet":
                _, key = prepare_candidate(row, tmp, i)
            if not key or not re.fullmatch(r"[a-fA-F0-9]{40}", key):
                raise ValueError("Save a compared pair with known torrent identities first")
            hashes.append(key.lower())
    if hashes[0] == hashes[1]:
        return {"eligible":False, "outcome":"unscorable", "reason":"Both rows describe the same torrent"}
    saved = [o.get("report", {}) for o in observations]
    saved += [o.get("sample", {}) for o in case.get("ranking_benchmark", {}).get("observations", [])]
    issue = reference_budget_issue([r for r in saved if r.get("hash") in hashes], rate=reference_rate)
    if issue:
        return {"eligible":False, "outcome":"unscorable", "reason":issue["reason"]}
    client.check_network()
    started = time.monotonic()
    selected = rows[counts.index(max(counts))]
    key = hashes[counts.index(max(counts))]
    trials = []
    metrics = None
    worker = None
    diagnostics = {"eligible":True, "decision_window_seconds":REFERENCE_WINDOW, "reference_submitted":False}
    try:
        if policy == "highest_listed" and listed_issue:
            return {**diagnostics, "outcome":"abstained", "reason":listed_issue,
                    "decision_seconds":round(time.monotonic()-started,3),
                    "staging_s":None,
                    "check_payload_requested":0, "check_payload_received":0, "trials":[]}
        if policy in ("checker", "compare_only"):
            worker = CheckerWorker(EXE)
            ranked, metrics = compare_candidates(rows, client.check_network, worker=worker)
            expected = {row["fileUrl"]: key for row, key in zip(rows, hashes)}
            if {r["fileUrl"]:r.get("report", {}).get("hash") for r in ranked} != expected:
                return {**diagnostics, "outcome":"inconclusive", "reason":"Could not compare both expected torrents",
                        "check_payload_requested":0, "check_payload_received":0,
                        "decision_seconds":round(time.monotonic()-started,3), "staging_s":None,
                        "comparison_metrics":metrics}
            live_issue = reference_budget_issue(
                [r["report"] for r in ranked if isinstance(r.get("report"), dict)],
                rate=reference_rate,
            )
            if live_issue:
                return {"eligible":False, "outcome":"unscorable", "reason":live_issue["reason"],
                        "reference_budget_issue":live_issue,
                        "decision_seconds":round(time.monotonic()-started,3), "staging_s":None,
                        "check_payload_requested":0, "check_payload_received":0, "trials":[],
                        "comparison_metrics":metrics}
            tracker_scrapes = _tracker_scrape_summary(ranked)
            if tracker_scrapes:
                diagnostics["tracker_scrape"] = tracker_scrapes
            before = completion_leaders(ranked)
            initial_choice = before[0]["report"]["hash"] if len(before) == 1 else None
            if policy == "checker":
                verify_best(ranked, client.check_network)
            trials = [r["trial"] for r in ranked if "trial" in r]
            diagnostics.update(observations=[{k:r[k] for k in ("fileName","report","trial") if k in r} for r in ranked],
                               comparison_choice=initial_choice,
                               comparison_leaders=[r["report"]["hash"] for r in before])
            leaders = completion_leaders(ranked)
            if policy == "checker":
                leaders = [r for r in ranked if rank(r)[0]] or leaders
                diagnostics["verification_effect"] = verification_effect(initial_choice, leaders[0] if len(leaders) == 1 else None)
            if len(leaders) != 1:
                return {**diagnostics, "outcome":"abstained", "reason":"No clear winner", "comparison_metrics":metrics,
                        "decision_seconds":round(time.monotonic()-started,3), "staging_s":None, "trials":trials,
                        "check_payload_requested":sum(t["Requested"] for t in trials),
                        "check_payload_received":sum(t["Received"] for t in trials)}
            selected = leaders[0]
            key = selected["report"]["hash"]
            diagnostics["verification_changed_choice"] = (key != initial_choice
                if initial_choice is not None and policy == "checker" else None)
        decision_seconds = round(time.monotonic() - started, 3)
        report = {**diagnostics, "hash":key, "decision_seconds":decision_seconds,
                  "check_payload_requested":sum(t["Requested"] for t in trials),
                  "check_payload_received":sum(t["Received"] for t in trials),
                  "trials":trials, "comparison_metrics":metrics,
                  "reference_rate_bytes_per_second":reference_rate, "reference_window_seconds":REFERENCE_WINDOW}
        try:
            submission = {"reference_submitted":False}
            result = observe(client,[selected],[key],folder,complete=case.get("small_completion_fixture") is True,
                             decision_started=started, submission=submission, rate=reference_rate)[key]
        except (OSError, ValueError, RuntimeError) as exc:
            return dict(report, **submission, staging_s=None, outcome="inconclusive", reason=str(exc))
        report.update(reference_submitted=True)
        native_start = result.get("native_start_seconds")
        staging_s = (
            round(max(0.0, native_start - decision_seconds), 3)
            if isinstance(native_start, (int, float)) and not isinstance(native_start, bool)
            else None
        )
        return dict(report, **result, staging_s=staging_s,
                    outcome="started" if result["first_piece_seconds"] is not None else "window elapsed")
    finally:
        if worker is not None:
            worker.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query")
    args = parser.parse_args()
    client = Client(os.environ.get("QBT_PORT","8080"))
    try:
        client.call("app/version")
    except HTTPError:
        client.call("auth/login",username=input("Web UI username: "),password=getpass.getpass())
    rows = client.search(args.query)
    for i,row in enumerate(rows,1):
        print(i,row["fileName"],row["fileSize"],row["siteUrl"],row["nbSeeders"])
    indexes = input("Select two acceptable lawful alternatives by row number, or Enter to exit: ").split()
    if not indexes:
        return
    numbers = [int(i) for i in indexes]
    if len(numbers)!=2 or len(set(numbers))!=2 or not all(1<=i<=len(rows) for i in numbers):
        parser.error("Select two different result rows")
    output = measure(client,[rows[i-1] for i in numbers])
    print(json.dumps(output,indent=2))


if __name__=="__main__":
    main()


