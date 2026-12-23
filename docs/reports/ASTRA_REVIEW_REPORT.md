# Torrent HealthChecker implementation and evidence report

Prepared by Sol for Astra on December 2, 2026.

The subsequent comprehensive test audit is in ASTRA_VALIDATION_REPORT_2026-12-02.md, with raw evidence in validation-2026-12-02-thorough. It found three manifest-validation contract failures and one nullable-count renderer error. Two malformed manifests accepted by the helper were rejected by installed qBittorrent. Existing suites and the exercised native workflows passed. Race detection was blocked by the available C compiler. Review that report before assigning fixes or further ranking changes.

This report covers the two assignments in SOL_HANDOFF.md, the implementation decisions, the completed checks, and the observations needed to choose the next task. Both assignments are implemented. The source-preserving add passed against installed qBittorrent 5.2.0. The three-policy benchmark works and retains abstentions, failures, and later arrivals. Its two public cases provide insufficient evidence to select a faster default.

## Scope and baseline

Astra's baseline already included the Go DHT and peer checker, complete-piece hash verification, Python companion, checkbox selection, shared worker, progressive comparisons, late metadata attachment, completion recommendations, and the original two-policy workflow benchmark. These features were present before Sol's two assignments.

Sol completed the following work.

1. Preserve sources carried by matching magnets and duplicate metadata when adding a checked torrent.
2. Add compare-only to the timing experiment and evaluate the three workflows with controlled tests and a public repeat.
3. Record the observations for Astra's decision on further implementation.

The companion still supports public v1 torrents. Its payload-free comparison and explicit bounded verification remain the user-facing workflow. Compare-only is an experimental benchmark policy. The companion's ranking and verification defaults have their existing behavior.

Git reports no commits on main and an untracked workspace. File ownership below is reconstructed from the assignments and edits in this chat. A clean commit-based before-and-after diff is unavailable.

## Goal 1 implementation

The previous add path uploaded the pinned torrent bytes whenever those bytes were available. A cached torrent could omit trackers or web seeds carried by the user's selected magnet. Merging duplicate rows retained the original URLs for display, but those source hints could still disappear when adding the chosen torrent.

The new path retains the prepared torrent variants in ComparisonGroup. When a checked result has pinned metadata, add_result passes that metadata and the matching selected magnets through the Go helper before uploading to qBittorrent.

The helper's new -merge-metadata mode consumes JSON from standard input and emits bencoded torrent metadata. It validates each supplied torrent and magnet against the checked v1 hash. It rejects private or invalid torrent metadata and mismatched hashes. It parses the primary outer dictionary into raw bencode values, preserving the exact encoded info dictionary and the primary file's other outer fields. It rebuilds announce, announce-list, and url-list using supported distinct source URLs.

The accepted source schemes are HTTP, HTTPS, and UDP for trackers, and HTTP or HTTPS for web seeds. URLs with credentials, fragments, carriage returns, or line feeds are excluded. The merge accepts one to five torrent files, at most five magnets, at most 2 MiB per torrent file, and at most 16 MiB of JSON input. Python gives the merge process five seconds. These are metadata limits. The operation performs no source lookup or payload transfer.

qBittorrent receives one multipart metadata upload with the caller's stopped setting. The add action avoids another request to the provider's HTTPS URL. Original source names and links remain available in the comparison sources, file inspection, and saved observations.

### Goal 1 files

| File | Change |
| --- | --- |
| companion.py | Added merged_metadata, changed the pinned-metadata add path, and retained duplicate torrent bytes in ComparisonGroup |
| cmd/healthchecker/merge.go | Added validation and source merging while retaining raw info bytes |
| cmd/healthchecker/main.go | Added the local -merge-metadata command |
| cmd/healthchecker/merge_test.go | Added hash, raw-info, source-combination, and rejection checks |
| test_sources.py | Added both-order regression and installed-client acceptance fixtures |
| test_companion.py | Updated the existing pinned-add test to isolate its upload responsibility |
| live_smoke.py | Added --source-fixture using the existing temporary client runner |
| README.md | Documented the behavior and reproduction command |

### Goal 1 evidence

The Python regression constructs a generated four-byte torrent, a cached copy lacking source hints, and a same-hash magnet carrying an extra tracker and web seed. It compares a magnet row and a direct HTTPS row in both selection orders.

The comparison test uses simulated provider responses and peer samples, with the real Go identity and merge commands. It asserts one sample for the shared hash, retention of both original links, preservation of the raw info bytes in the upload, and presence of both source hints. During add, a provider request is configured to fail the test immediately. Both selection orders passed.

The Go test combines two same-hash torrent files and a magnet. It checks raw info equality, identity, retention of a primary comment, three tracker entries, and one supported web seed. A file URL is excluded. A mismatched torrent identity and a mismatched magnet each fail before any output is written.

The installed-client check uses generated metadata in an owned temporary profile with DHT, PEX, and local discovery disabled. It checks the client's torrent list, tracker list, and web-seed list after each add.

| Selection order | Checked hash | Client state | Tracker retained | Web seed retained | Downloaded payload |
| --- | --- | --- | --- | --- | --- |
| Magnet then HTTPS | 3a8ed11e5ba9ab34b0ba36044385ba7a6f0c7723 | stoppedDL | Yes | Yes | 0 bytes |
| HTTPS then magnet | 3a8ed11e5ba9ab34b0ba36044385ba7a6f0c7723 | stoppedDL | Yes | Yes | 0 bytes |

This fixture establishes that the client stores the merged sources while stopped. Its loopback source URLs are deliberately inactive. Source reachability was outside this fixture's purpose.

### Goal 1 decisions for review

The merge currently rebuilds every distinct tracker into a separate tier. This retains URLs but changes grouping when the primary torrent originally placed multiple trackers in the same tier. Astra should review whether the next small correction should preserve the primary tier structure and append additional sources.

The local fixture exercises the companion's comparison orchestration with simulated discovery. It does not repeat public DHT lookup as part of the add test. The public workflow checks below exercise the real checker separately.

Private metadata rejection and source-count limits exist in the merge implementation. The new Go test covers mismatched identities and scheme exclusion. Dedicated boundary tests for every merge limit were not added.

## Goal 2 implementation

The runner now supports the following three policies through time_workflow.

| Stored policy | Decision behavior | Trial payload |
| --- | --- | --- |
| highest_listed | Choose the unique higher provider seed estimate and proceed to the client | Zero |
| compare_only | Compare both results and require a unique companion completion leader | Zero |
| checker | Compare, perform bounded verification, then choose a verified result or unique completion leader | Existing bounded allowance |

Compare-only uses completion_leaders from the companion. A leader requires full advertised coverage, with complete-copy claims distinguishing otherwise full-coverage candidates. Equal leaders or incomplete coverage cause an explicit abstention. The verified policy can recommend a verified start even with partial coverage.

All policy clocks begin after identity preflight and the initial network-settings check. Their clocks include the policy's decision work, adding the result stopped, confirming the staged hash and rate, and starting the reference download. Identity preflight uses saved hashes or local magnet identification. It avoids fetching the baseline provider's metadata before its clock starts.

The independent reference downloads use 32,768 bytes per second. Scoring uses the common 40 seconds from the decision. The reference observer can continue for 40 seconds after starting a download, retaining a later piece arrival even when it misses the decision deadline. A null arrival means none was observed within that arm's observation window.

The three-policy runner creates a fresh qBittorrent profile for each arm and rotates policy positions across cases and rounds. It saves individual outcomes, comparison metrics, observations, pre-verification choice, whether verification changed that choice, trial bytes, first-piece timestamps, and pairwise scores. An abstention makes the overall comparison inconclusive. Pairwise results remain available to inspect unaffected policies.

Completion scoring is used only for designated fixtures of at most 1 MiB. Public trials in this assignment measured first-piece behavior.

### Goal 2 files

| File | Change |
| --- | --- |
| benchmark.py | Added the compare_only policy, generalized scoring to three policies, and retained choice and observation diagnostics |
| live_smoke.py | Ran all three policies, rotated order, and saved pairwise first-piece outcomes and designated completion outcomes |
| test_benchmark.py | Added zero-payload, abstention, timing, and completion checks |
| workflow-three-policies-2026-12-02.json | Saved the new public results |
| README.md and SOL_HANDOFF.md | Recorded reproduction steps, observations, and review notes |

field_reference.py supplied the existing independent observation and timing logic. It was exercised by new tests during Goal 2.

## Test inventory and outcomes

These are results from the implementation turns. The reporting turn inspected source files and saved results. It did not repeat the network trials.

| Check | Recorded result |
| --- | --- |
| Python suite after Goal 1 | 31 tests passed in 1.727 seconds |
| Python suite after Goal 2 | 34 tests passed in 1.089 seconds |
| Go full suite after Goal 1 | All four packages passed |
| Go static analysis after Goal 1 | go vet passed |
| Go helper build after Goal 1 | Build succeeded |
| Installed qBittorrent source fixture | Both orders passed with stored sources, stopped state, and zero downloaded bytes |
| Public three-policy repeat | Completed both cases, with all six arm outcomes retained |
| Saved-result audit | Both cases passed scoring and verification-budget consistency checks |

One completed Go run reported package durations of 3.855 seconds for cmd/healthchecker, 2.650 seconds for internal/discovery, 1.459 seconds for internal/magnet, and 10.581 seconds for internal/peercheck. These are package durations and overlap in execution. They should not be added as a wall-clock duration.

The 34 Python tests are unittest test methods. Several exercise additional subcases, including both selection orders and both first-piece and completion timing. The count should not be compared directly with a Go subtest-event count.

The new Goal 2 controlled checks verify the following behavior.

- A unique compare-only completion leader is submitted to the reference client without calling the verifier or requesting trial bytes.
- A tied compare-only result abstains, makes no reference submission, and closes the worker.
- First-piece and completion scoring use separate metrics.
- A simulated three-second staging delay is included in the decision clock. A piece arriving 38 seconds after start is retained at 41 seconds from the decision.
- Arrivals beyond the common deadline remain available in the raw result but fail the deadline score.
- Pairwise scoring remains available when another policy abstains.

During Goal 1, restricted command runs stalled or failed to create their process environment. The build and checks were rerun successfully outside that runner. The first installed-client fixture queried trackers before the asynchronously added torrent appeared and received HTTP 404. Its polling was corrected to wait for the torrent, and both orders then passed.

Full source-fixture terminal output and test summaries were returned by the tools. They were not saved as separate raw log files. The public benchmark observations are persisted in JSON. The earlier go-tests-2026-12-01.jsonl predates these assignments.

## Public three-policy observations

The input pairs and their acceptance criteria are public-film-720p-don-pair.json and public-debian-pair.json. Provider counts are dated snapshots from those inputs. These runs did not refresh the search catalog.

| Case | Policy | Decision time | Decision | Trial requested and received | Native piece during observation |
| --- | --- | --- | --- | --- | --- |
| Big Buck Bunny | highest_listed | Approximately 0 s | NhaNc3 | 0 bytes | None observed |
| Big Buck Bunny | compare_only | 8.484 s | Abstained | 0 bytes | No download submitted |
| Big Buck Bunny | checker | 9.022 s | Abstained | 0 bytes | No download submitted |
| Debian | compare_only | 9.539 s | Abstained | 0 bytes | No download submitted |
| Debian | checker | 10.442 s | DVD-1 | 262,144 bytes | None observed |
| Debian | highest_listed | Approximately 0 s | DVD-1 | 0 bytes | None observed |

The approximately zero baseline decision time excludes the subsequent add and staging time. Its decision-to-piece clock still includes those operations.

### Big Buck Bunny

Both checker policies had metadata for the two candidates, with 838 and 740 pieces respectively. Each sampled eight endpoints per candidate. All four samples had zero answering peers and zero valid piece maps. DHT replies were received, so absent DHT replies cannot explain these particular samples.

Compare-only abstained on insufficient completion evidence. The verified policy attempted its two eligible candidate trials, each ending immediately with no sampled peer advertising an eligible piece. Requested and received payload were both zero. The higher-listed result produced no independent qBittorrent piece within its observation window.

### Debian

Compare-only sampled eight endpoints per candidate. Each sample had one answering peer and one valid map reporting a complete copy. Coverage was 3,032 of 3,032 for netinst and 15,124 of 15,124 for DVD-1. The policy abstained on the tie.

The verifier's separate run observed one complete-copy claim for netinst and six for DVD-1, from six valid maps and seven answering DVD-1 peers. It selected DVD-1 before verification and retained that choice. A peer delivered a verified 262,144-byte piece in 2.242 seconds. The whole decision took 10.442 seconds. The subsequent qBittorrent reference and the highest-listed reference each produced no observed piece.

The samples changed between policy runs. The verifier's successful decision cannot be attributed solely to verification because it also observed a stronger DVD-1 sample than compare-only did.

### Counts and interpretation

Across these two cases, compare-only abstained twice and the verified policy abstained once. Three reference downloads were submitted and none produced an observed native piece. The helper obtained one valid peer piece. The experiment spent 262,144 requested and received trial bytes in total, across three candidate verification attempts. All eight candidate samples had metadata available. Four lacked valid piece maps.

Both overall outcomes are inconclusive because at least one policy abstained. The Debian highest-listed versus verifier pair records that neither started within the decision window. The other pairwise outcomes are inconclusive. The raw outcomes distinguish an abstention from a submitted download whose window elapsed.

The earlier workflow-benchmark.json remains useful context. Its film verifier obtained 512 KiB after a 22.131-second decision. The native client received its first piece at 50.569 seconds from the decision, missing the equal 40-second deadline. That earlier run used two policies and occurred under different swarm conditions. It cannot be used as a controlled before-and-after comparison with the new run.

## Questions for Astra

The source-preserving add addresses a demonstrated loss in the actual user path. Review tracker tier preservation before extending it further.

The latest field observations do not identify metadata retrieval as the dominant problem because metadata was present in every checker sample. The film case instead lacked answering sampled TCP peers. That observation alone does not distinguish stale endpoints, transport limitations, filtering, or transient peers.

Connection reuse would require evidence of successful sampled connections disappearing before verification. This repeat did not demonstrate that pattern. The Debian piece verified successfully, while the independent client still failed to obtain a piece in its window.

The next measurement should repeat accepted pairs across different observation periods, retain all abstentions, and use the current three-policy runner. For claims about completion, add designated small controlled swarms with known full-copy and partial-copy outcomes. Choose a larger public experiment only after defining an appropriate payload budget and acceptance criteria.

The completion recommendation is intentionally conservative. A compare-only tie does not mean both torrents are unusable. Astra should decide whether the product should present equally supported alternatives more explicitly while keeping the benchmark abstention visible.

## Reproduction and review map

Run the following commands from the project root. The installed-client fixture uses an owned temporary profile. The public benchmark starts bounded real downloads and uses separate temporary clients.

~~~powershell
$env:GOCACHE = Join-Path (Get-Location) '.go-cache'
go build -o healthchecker.exe ./cmd/healthchecker
python -B -m unittest discover
go test -count=1 ./...
go vet ./...
python -B live_smoke.py --source-fixture
python -B live_smoke.py --workflow-pair public-film-720p-don-pair.json public-debian-pair.json --rounds 1 --output workflow-review-repeat.json
~~~

Review companion.py at add_result, merged_metadata, ComparisonGroup, and completion_leaders. Review cmd/healthchecker/merge.go alongside merge_test.go for identity and source handling. Review benchmark.py at time_workflow and workflow_outcome, then the workflow runner in live_smoke.py and test_benchmark.py for clock and policy behavior.

The main retained evidence is workflow-three-policies-2026-12-02.json. SOL_HANDOFF.md is the shorter task record. README.md contains the user-facing workflow and measurement limits. The broader December 1 evidence is indexed in validation-2026-12-01.json and represents the earlier baseline.

## December 2 follow-up · assignment A

Sol implemented Astra's source-preservation corrections. Checked magnets without pinned torrent bytes now pass through the same Go identity validation and source filtering before one magnet is submitted to qBittorrent. The generated magnet retains the checked v1 hash, display name, distinct supported trackers, and web seeds. Original source links remain in the comparison row. A mismatched duplicate fails before a client add.

With pinned metadata, the merger preserves primary tracker tier membership and order, retaining the supported legacy announce field without promoting it into announce-list. Secondary tiers append only previously unseen tracker URLs. Torrent sources carrying announce-list follow BEP 12, which makes their separate announce field a legacy fallback. Source filtering and exact raw info preservation remain in effect. The helper was rebuilt.

Changed files are companion.py, cmd/healthchecker/merge.go, merge_test.go, main.go, test_sources.py, README.md, and the handoff/report. The Python suite now has 36 tests. Added regressions cover both magnet selection orders with no pinned bytes and rejection of a mismatched source with and without pinned bytes. The Go tier regression covers two primary trackers sharing a tier, a later backup, a different legacy announce, and a secondary tier containing a duplicate plus two new URLs.

All 36 Python tests passed. The full Go test run passed all four packages. Final focused Go tests, go vet, and the helper build also passed after retaining the original legacy-URL filtering. The installed qBittorrent 5.2.0 fixture passed six generated cases, with both orders for pinned metadata, magnets without pinned bytes, and grouped trackers. Every case remained stoppedDL with zero downloaded bytes. Both magnet trackers and both web seeds were visible through the API without metadata. Grouped primary trackers appeared in tier 0 and the backup in tier 1, while the separate legacy announce stayed outside the active tracker list.

These checks establish retained identity, sources, and tracker grouping. The loopback tracker and web-seed endpoints are deliberately inactive, so these fixtures supply no source-reachability or download-speed measurement. No new public benchmark was run. Assignment B remains next, to measure verification's effect using the same sampled evidence. Fixture terminal output was inspected but was not saved as another artifact.

## December 2 follow-up · assignment B

The workflow benchmark now records the effect of verification on its own comparison sample. Its classifications are confirmed choice, changed choice, abstention resolved, still undecided, and unchanged without verification evidence. The pre-verification completion leader list is retained to distinguish tied evidence from absent completion leaders. The original verification_changed_choice field remains for existing readers. Fresh-profile timing runs retain their independent native outcomes.

Tied and missing provider estimates now cause only highest_listed to abstain. Both checker policies continue. Duplicate identities and reference-budget exclusions remain ineligible. The new workflow_summary reports eligible searches, recommendations, submissions, native starts within the common decision deadline per eligible search and per submission, late starts, abstentions and failures by reason, verification classifications, requested/received trial bytes and individual decision times. Empty denominators produce null rates. Older arms lacking eligibility fields are counted as unrecorded and excluded from those rates.

The existing per-run JSON list remains available. With --output, live_smoke.py also saves an adjacent .summary.json. field_reference.observe accepts an optional submission record and marks it after a stopped add returns. A later staging failure therefore retains the submitted state. This counts returned add requests, including requests whose subsequent staging fails. The native observer still confirms the staged identity before starting a transfer.

Files changed for B are benchmark.py, field_reference.py, live_smoke.py, test_benchmark.py, internal/peercheck/verify_test.go, README.md, SOL_HANDOFF.md and this report. The helper was rebuilt as required by the handoff. Its production Go behavior was unchanged during B.

### B test evidence

- All 40 Python tests passed in 1.663 seconds using the actual trial evidence bridge. The five workflow scenarios covered confirmed choice, corrupt leader replaced by a valid runner-up, tied evidence resolved by a valid runner-up, inconclusive tied evidence, and an unchanged unique leader with no verified piece. They assert one comparison sample, cleanup, the selected identity, retry behavior and retained trial byte counts.
- Controlled Go peers returned an 82,057-byte valid piece with Status piece verified, the same number of corrupt bytes with Status inconclusive and Detail piece hash mismatch, and zero requested/received bytes from a silent peer with an expired deadline. Those results were exported once and replayed through Python's real verify_best function using simulated process responses. Discovery and the independent reference observations were simulated in this workflow layer. This is a layered test, with actual peer-protocol validation in Go and decision validation in Python.
- Tied and missing provider counts were checked across all three policies. Aggregate tests cover an on-time start, a late start, abstention, add/staging failures, empty denominators and retained payload/duration counts. The reference-clock test exercises actual observer submission tracking alongside its staging and late-arrival clock checks.
- All four Go packages passed the final full run. Recorded package durations were 5.129, 2.960, 1.239 and 13.735 seconds. go vet and the required helper build passed.
- The installed qBittorrent 5.2.0 reference fixture completed both local 65,536-byte web-seed downloads. First-piece and completion times were 4.710 and 4.694 seconds from transfer start. This independently checks the native observer and cleanup path, using the existing generated lawful fixtures.

For the controlled evidence bridge, set HEALTHCHECK_TRIAL_EVIDENCE to a temporary JSON path and run go test -count=1 -run '^TestControlledTransfers$' ./internal/peercheck. Then run python -B -m unittest discover with that same environment variable. The Go test writes its actual trial results only after its assertions pass. Without the variable the Python decision scenarios use deterministic trial records. Normal tests create no evidence export file.

No public benchmark was repeated for B. General ranking accuracy, speed and completion advantages remain unmeasured beyond the previous saved cases. Assignment C is next. The controlled evidence file was temporary and terminal results were inspected, with the key values retained here.

## December 2 follow-up · assignment C

The companion's recommendation distinguishes three completion observations. It names equally supported leaders when full advertised coverage and complete-copy counts tie. It shows Coverage unknown when no sample supplies a usable map. It describes incomplete coverage when maps exist without a full-coverage leader. Verified to start remains a separate observation, including after a successful trial with unknown or partial peer coverage. The existing comparison and verification entry points both use this wording. A regression covers tied claims, absent maps, partial maps and verified transfer with unknown coverage.

### Controlled native completion

The new peer_reference_fixture.py serves generated 64 KiB payloads over a loopback TCP peer connection. It validates handshake identity and block ranges and caps total served payload, including retries, at 256 KiB. Its client adapter verifies disabled DHT, PEX and local discovery, loopback binding, unencrypted connections and TCP-only transport before running the existing reference observer. It injects the controlled peer using qBittorrent's addPeers API after starting staged torrents. These settings apply to the owned temporary profile.

The final installed-client test passed on qBittorrent 5.2.0. Both torrents received valid data and completed. First-piece times were 3.084 and 3.081 seconds from transfer start, and completion times were 6.178 and 6.173 seconds. The server served 131,072 payload bytes in total. These results are saved in review-c-peer-completion-2026-12-02.json. The initial fixture attempt completed both payloads but failed its clean-protocol assertion after receiving additional encrypted handshakes. Explicit fixture-only unencrypted TCP settings resolved that failure.

Reproduce with python -B live_smoke.py --peer-completion-fixture --output peer-completion.json. All 41 Python tests passed in 2.004 seconds. C changed Python code and fixtures, with no Go source changes requiring another Go build. The previous B full Go checks remain the most recent Go validation.

### Public repeat and catalog access

The accepted Big Buck Bunny and Debian pairs were repeated twice during this session. The first case began at 04:39:25 UTC and the second observation round began at 04:41:57 UTC. The runs are sequential, rotate policy order and share the user's network conditions. They provide short-term repeated observations, with two distinct public pairs. They do not constitute an independently scheduled multi-day sample.

Both provider refresh sources returned HTTP 403 on direct requests. The film API request and both LinuxTracker detail requests are recorded with timestamps and status codes in review-c-film-2026-12-02.json and review-c-debian-2026-12-02.json. These fresh files preserve the original acceptance criteria and source links, retain historical counts for inspection, and set current counts to null. The original snapshots were preserved. highest_listed abstained in all four cases because current counts were unavailable. The fresh-count baseline acceptance condition remains blocked by catalog access.

Run python -B live_smoke.py --workflow-pair review-c-film-2026-12-02.json review-c-debian-2026-12-02.json --rounds 2 --output another-repeat.json to repeat checker observations against these snapshots. A baseline comparison requires newly obtained provider estimates. The runner retains each arm's client version, selected network settings, timestamps and verification budget, alongside the reference rate and windows. Its case record retains catalog observations and acceptance criteria. Discovery uses the existing equal helper defaults of eight seconds and 64 endpoint maximum, followed by at most eight sampled TCP peers with four seconds per peer.

The saved results are review-c-workflows-2026-12-02.json and review-c-workflows-2026-12-02.summary.json.

| Pair and round | Compare-only decision | Verified-policy decision | Verified-policy effect | Trial payload | Native first piece |
| --- | --- | --- | --- | --- | --- |
| Film 1 | Abstained in 11.412 s | Abstained in 9.611 s | Still undecided | 0 | No download submitted |
| Debian 1 | DVD-1 in 13.605 s | Netinst in 16.843 s | Abstention resolved | 262,144 bytes verified | None observed in either arm |
| Film 2 | Abstained in 12.202 s | Abstained in 7.877 s | Still undecided | 0 | No download submitted |
| Debian 2 | DVD-1 in 14.979 s | Netinst in 18.066 s | Abstention resolved | 262,144 bytes verified | None observed in either arm |

Film peers did respond. DON advertised 29 of 740 pieces in both compare-only samples and the second verified-policy sample. NhaNc3 had usable empty maps in some samples and no responding peer in others. The second film trial reconnected to a sampled DON peer, which failed to confirm the selected piece, with zero requested payload. The earlier progress message describing the first film run as having no usable responses was incorrect. The saved records show incomplete or empty advertised coverage, and the final interpretation uses those records.

In both independent compare-only Debian samples, DVD-1 had three complete-copy claims and beat netinst's one. In both verified-policy samples, each candidate had two complete-copy claims and full advertised coverage before verification. The netinst trial then verified a 256 KiB piece in 3.460 and 5.528 seconds respectively, resolving that arm's tie. The choice difference between the separately sampled policies combines changing observations with verification. The explicit effect field describes the same-sample tie resolution.

All 12 arms retained settings and passed the saved-result budget audit. Total verification payload was 524,288 bytes requested and received. Each checker policy recommended and submitted two of four cases and abstained on the two film cases. All four native submissions yielded no observed verified first piece within the shared decision deadline or the additional transfer window. These observations concern verified pieces. The observer does not provide a complete native partial-byte diagnostic.

### Assessment for Astra

C's implementation, local completion fixture and bounded public repeats are finished. Its fresh provider-count baseline remains blocked by HTTP 403. The public observations supply no measured startup or completion advantage for verification. A verified helper transfer twice resolved tied advertised evidence, while the independent native client still had no verified first piece. Verification remains an explicit user action.

Further investigation should explain the transition from a successful helper trial to native download startup. Existing paired_check.py already collects transport and peer observations that may help a focused diagnostic. The film reconnection failure supplies one example of advertised availability changing before a trial. It supplies insufficient evidence to select connection reuse as the next default. Ranking, waiting-time and connection changes still require a reproducing case and an independent native outcome.

Files changed for C are companion.py, test_companion.py, live_smoke.py, new peer_reference_fixture.py, README.md, the handoff and report, plus the five saved case/result/summary artifacts named above. The local fixture and public JSON results are persisted for review.
