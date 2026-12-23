# Resumed pilot and accounting changes

December 2, 2026. Sol completed the four items at the top of the handoff through a second independently captured session. Evidence is in pilot-day1-run2. Two eligible sessions across two distinct hash pairs have now run on one observation day. Ten eligible sessions across three days remains the planning target.

## Implementation and acceptance

In benchmark.py, paired_summary now exports a “both abstained” exclusion and each arm’s abstention reasons. Each attempted comparison enters exactly one scored cell or exclusion. One-sided abstentions retain their existing exclusions.

workflow_summary preserves the requested and received subtotal fields and adds received_byte_statistics plus unknown_count to both byte distributions. The subtotals sum measured values. Distributions count genuine zero, exclude absent, null, invalid, negative and Boolean values, and disclose the number of unknown records. Costs now cover all recorded arms, including failures whose eligibility was unavailable. This keeps a failure with unknown progress visible. The candidate-identity mismatch path explicitly reports zero because it precedes verification. Other failed paths retain unknown costs when their progress cannot be established. Existing successful and abstaining paths retain their measured totals.

The new deterministic benchmark case has one measured zero and one missing cost. Both requested and received statistics report count 1, unknown_count 1 and known subtotal zero. Its two comparisons give one joint abstention and one listed-only abstention, preserve both reasons, and produce zero scoreable pairs.

live_smoke.py accepts --session-index, default zero. A session index advances once per case, across rounds. Rotation uses index modulo three for policy order and index modulo two for candidate reversal. Candidate observations reverse with the rows. workflow_session copies the snapshot before rotation. run_workflows is the shared CLI execution path, allowing the actual loop to be tested without public network activity. Each output embeds its prepared case_snapshot, including query, capture time, original provider fields and the locally checked identities in observations.

The rotation test compares six sessions in a two-case, three-round batch with separate invocations starting at zero and one. Their session indexes, policy orders, candidate orders and snapshots agree. Each policy starts twice. Three sessions reverse the candidates. The source case retains its original order. Negative indexes are rejected.

Changed production files are benchmark.py and live_smoke.py. Regression files are test_benchmark.py and the new test_workflow_rotation.py. Ranking and verification policy code has no changes in this assignment.

## Fresh search and predeclared conditions

declaration.json was written before the search. The primary query was Sintel 720p, with Big Buck Bunny 720p as a fallback if no distinct pair was available. Acceptance required the full conventional 2D film in 720p, a common container, and exclusion of trailers, 3D and soundtracks. The first two distinct locally identified matching v1 rows were accepted before peer sampling.

The real qBittorrent search API returned 13 Sintel rows. The existing capture harness copied installed provider scripts into an owned temporary profile, invoked the companion’s Save comparison path, and preserved all returned rows and timestamps. No fallback query was needed. Format acceptance comes from source names. No video content was decoded.

| Accepted candidate | Listed seeds | Info hash |
| --- | --- | --- |
| Sintel.2010.720p.WEB.H264-CLASSiCALHD | 5 | 150922bce30a1091e347741ebbf96072593a69b4 |
| Sintel (2010) BRRip 720p x264 -MitZep | 0 | afb2c3f4ee0901947219e69997e95cd7280ca2d7 |

case.json was captured at 16:13:55 UTC, 21:43:55 IST. cache-before-workflow.json records that neither candidate had cached metadata. The case includes per-row provider observation and selection times. The new run embeds those fields in its snapshot. The older session remains recoverable through its original case path.

The initial restricted capture failed to access its local Web UI. Retrying with approved network access succeeded. Both captures used temporary profiles, and the live client settings were preserved. Public workflow testing used separate qBittorrent 5.2.0 profiles, ten-second warm-up, 1,048,576 bytes per second per torrent and the existing 40-second decision deadline. Effective network settings are saved in each arm. The explicit verification limits remain one piece up to 4 MiB per candidate, 30 seconds per candidate, two candidates and 8 MiB total requested payload.

## Second session result

Session index one ran compare-only, checker, then highest listed. Candidate order was MitZep followed by CLASSiCALHD, reversing the saved case.

| Policy | Decision seconds | Choice | Checking requested / received | Native first piece within deadline |
| --- | --- | --- | --- | --- |
| Compare-only | 12.927 | Abstained, no clear winner | 0 / 0 | No submission |
| Compare plus verification | 12.179 | Abstained, no clear winner | 0 / 0 | No submission |
| Highest listed | 0.000 | CLASSiCALHD | 0 / 0 | None observed |

Both checker arms lacked metadata for both candidates and had no responding sampled peer. Compare-only checked one MitZep endpoint and two CLASSiCALHD endpoints. The verified policy checked one and four respectively. DHT responses were received, so this session supplies evidence of public discovery responses. It supplied no peer evidence sufficient for ranking or piece requests. The verified arm’s trials list is empty.

The native listed choice observed a connection at 1.348 seconds from decision and genuine zero downloaded bytes throughout the window. Its final piece-state list was empty. It had no late verified piece within its observation period. A full download was outside this experiment.

Independent samples differ between arms. Their elapsed-time difference cannot isolate verification overhead. No verified helper piece occurred in this session.

## Combined audit and tests

The first session’s regenerated summary is saved as first-session-updated.summary.json in the new directory. Its numerical outcomes agree with the original. New fields expose byte availability, received-byte distributions and arm-specific abstention reasons. Original evidence files were preserved.

combined-results.json retains both sessions. combined.summary.json aggregates them. audit_results.py verifies native success counts, measured cost sums, unknown counts, cell identity splits and reconciliation of cells plus exclusions against attempted pairs. summary-audit.json records two sessions and two distinct pairs.

| Policy | Eligible searches | Submissions | On-time native starts | Abstentions | Median decision seconds, range |
| --- | --- | --- | --- | --- | --- |
| Highest listed | 2 | 2 | 0 / 2 | 0 | 0.000, 0.000–0.000 |
| Compare-only | 2 | 0 | 0 / 2 | 2 | 11.674, 10.421–12.927 |
| Compare plus verification | 2 | 0 | 0 / 2 | 2 | 13.568, 12.179–14.957 |

Every recorded arm has measured zero checking bytes, requested and received. Unknown-cost counts are zero. For each checker policy, there are two attempted paired comparisons, zero scoreable pairs with two submitted downloads, and two exclusions for checker abstention. There are zero comparisons in which both policies chose hashes, so the number with different chosen hashes is also zero.

Focused benchmark and observer tests passed 17 methods. The rotation test passed one method. The full ordinary Python suite passed 48 methods in 2.478 seconds reported by unittest. checks.json includes exact arguments, process exit codes and wall times. Test logs are retained. No Go source changed during this assignment.

Exact public commands were

~~~powershell
python -B pilot-day1-run2/capture_search.py
python -B live_smoke.py --workflow-pair pilot-day1-run2/case.json --rounds 1 --session-index 1 --workflow-rate 1048576 --workflow-warmup 10 --output pilot-day1-run2/results.json
python -B pilot-day1-run2/audit_results.py
~~~

source-sha256.json fingerprints the changed production and test sources and the existing helper executable. workflow.log retains the live command output. Search attempts, cache state, case, raw results, per-session and combined summaries are in the same evidence directory.

## Remaining work

The next session index is two. Use fresh counts, retain unsuccessful searches and predeclare acceptable alternatives before sampling. Later observation days remain necessary for the planned pilot. These two sessions show repeated abstention with weak metadata and peer evidence, alongside native listed choices that received no payload. They provide no demonstrated ranking advantage and no basis yet to quantify the value of optional verification. Further collection should include acceptable healthy-looking results as encountered, with failures retained.
