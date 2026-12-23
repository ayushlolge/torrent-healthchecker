"""Reconcile the two saved pilot sessions without modifying their evidence."""
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from benchmark import WORKFLOW_POLICIES, workflow_summary

OUT = Path(__file__).resolve().parent
paths = [ROOT / "pilot-day1-run1/results.json", OUT / "results.json"]
runs = [run for path in paths for run in json.loads(path.read_text())]
summary = workflow_summary(runs)
for policy in WORKFLOW_POLICIES:
    arms = [run[policy] for run in runs]
    expected = sum(arm.get("eligible") is True and arm.get("reference_submitted") is True
                   and arm.get("decision_to_first_piece_seconds") is not None
                   and arm["decision_to_first_piece_seconds"] <= arm["decision_window_seconds"]
                   for arm in arms)
    assert summary[policy]["native_starts_within_deadline"] == expected
    for direction in ("requested", "received"):
        values = [arm.get("check_payload_" + direction) for arm in arms]
        measured = [value for value in values if isinstance(value, int) and not isinstance(value, bool) and value >= 0]
        assert summary[policy]["check_payload_" + direction] == sum(measured)
        assert summary[policy][direction + "_byte_statistics"]["unknown_count"] == len(arms)-len(measured)
    if policy != "highest_listed":
        paired = summary[policy]["versus_highest_listed"]
        assert paired["scoreable_pairs"] + sum(paired["unscored_reasons"].values()) == len(runs)
        assert all(cell["same_hash"] + cell["different_hash"] == cell["total"] for cell in paired["cells"].values())

pairs = set()
comparisons = {}
for policy in WORKFLOW_POLICIES[1:]:
    known = [run for run in runs if run[policy].get("hash") and run["highest_listed"].get("hash")]
    comparisons[policy] = {"both_chose":len(known), "different_hash":sum(
        run[policy]["hash"] != run["highest_listed"]["hash"] for run in known)}
for run, path in zip(runs, paths):
    case = json.loads((ROOT / run["case"]).read_text())
    pairs.add(tuple(sorted(row["report"]["hash"] for row in case["observations"])))
(OUT / "combined-results.json").write_text(json.dumps(runs, indent=2))
(OUT / "combined.summary.json").write_text(json.dumps(summary, indent=2))
(OUT / "summary-audit.json").write_text(json.dumps({
    "passed":True, "sessions":len(runs), "distinct_hash_pairs":len(pairs),
    "case_paths":[run["case"] for run in runs], "choice_relations":comparisons,
    "interpretation":"Native starts use the decision clock. Helper trials cannot score a native start."
}, indent=2))
files = ["benchmark.py", "live_smoke.py", "test_benchmark.py", "test_workflow_rotation.py", "healthchecker.exe"]
(OUT / "source-sha256.json").write_text(json.dumps({
    name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in files}, indent=2))
print(json.dumps(summary, indent=2))
