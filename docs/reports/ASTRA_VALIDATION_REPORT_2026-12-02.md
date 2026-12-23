# Torrent HealthChecker validation report for Astra

Prepared by Sol on December 2, 2026. Execution records span 10:23:41 to 10:36:33 IST. The JSON records retain UTC timestamps.

## Assessment

The existing suites and the exercised normal workflows passed. Additional contract tests found four open defects, including two cases where the checker accepts metadata that installed qBittorrent 5.2.0 rejects. The audit therefore has an overall failing result pending fixes.

The strongest verified behavior is the distinction between advertised availability and a successful hash-checked transfer. Controlled corrupt, silent, cancelled, truncated and reordered transfers are exercised by the Go suite. The actual Debian search workflow obtained a matching public torrent, sampled peers, verified one 256 KiB piece, and added the checked torrent stopped. Local qBittorrent HTTP and TCP completion checks also passed.

The software has useful functioning components. Its general ability to choose the torrent that starts fastest in qBittorrent remains unestablished. The previous C experiment supplied no native first pieces from four submitted public reference downloads. This audit exercised another public helper transfer and stopped add, with no new head-to-head ranking trial.

Two validation limits require particular attention. Race detection could not compile with the installed C compiler. The ordinary Go and Python suites also missed the manifest and nullable-count defects found by the additional audit.

## Tested version and environment

| Item | Observed value |
| --- | --- |
| Operating system | Windows 11, build 26200, amd64 |
| Python | CPython 3.13.7, 64-bit |
| Go | go1.25.6, windows/amd64 |
| Module language version | Go 1.25.0 |
| qBittorrent | Installed v5.2.0 |
| Pinned DHT dependency | github.com/anacrolix/dht/v2 v2.24.0 |
| Dependency integrity | All cached modules verified by go mod verify |
| Cgo configuration | CGO_ENABLED=1, CC=gcc |
| C compiler found | C:/MinGW/bin/gcc.exe |
| Repository history | main has no commits and the workspace is untracked |
| Production source changes during this audit | None, confirmed by SHA-256 comparison |
| Rebuilt helper SHA-256 | 09841b005f0cecd229d4e494bb567e33c1a94f1a74395a194def38d35732586e |

The source fingerprint covers root Python product modules, Go production files, the Debian plugin and module files. The manifest also records test-source hashes. A commit identifier was unavailable. The helper was rebuilt before testing, and the final source comparison matched the baseline.

The qBittorrent checks use owned temporary profiles. Source tests and malformed-metadata probes disable discovery. The TCP completion fixture additionally validates loopback binding and its fixture-specific TCP/encryption settings. The normal public workflow uses the companion's network guard. The logs contain generated fixtures and the lawful Debian torrent, with no user credentials recorded in the report.

## Evidence directory and execution records

All new raw evidence is in [validation-2026-12-02-thorough](<C:/Users/hp/OneDrive/Documents/ChatGPT/torrent healthchecker/validation-2026-12-02-thorough>).

| Artifact | Contents |
| --- | --- |
| manifest.json | 24 command records, exact arguments, exit codes, durations, timestamps, source hashes and helper hash |
| metrics.json | Derived counts, mutation executions, repeat timings, coverage summaries, widget metrics and native results |
| go-suite.stdout.log | Structured Go JSON test events and package coverage |
| go-repeat.stdout.log | Five shuffled runs, including subtest and skip events |
| go-race.stdout.log | The C compiler build failure that prevented race execution |
| python-suite.stderr.log | Named baseline Python test outcomes |
| python-repeat.json | Ten complete Python suite outcomes and durations |
| strict-python.stderr.log | Python development-mode run with warnings promoted to errors |
| python-line-coverage.stdout.log | Fresh-process trace coverage summary |
| python-line-coverage/ | Per-file executable-line traces with missing lines marked |
| go-coverage.out | Go statement coverage profile |
| go-function-coverage.stdout.log | Go function coverage percentages |
| fuzz-*.stdout.log | Mutation progress, execution counts and final outcomes |
| adversarial-and-ui-attempt2.stderr.log | Final audit assertions and the nullable-count exception |
| audit-results.json | Final 11 audit checks, timings and failure/error tracebacks |
| gui-metrics.json | Real Tk widget execution with simulated network work |
| native-metadata-acceptance.json | Helper identity/merge results against installed-client acceptance |
| valid.torrent, both_layouts.torrent, negative_file_length.torrent, empty_file_path.torrent | Persisted generated metadata reproductions |
| native-sources.stdout.log | Six stopped source-retention cases |
| native-http-completion.json | Native completion from local HTTP web seeds |
| native-tcp-completion.json | Native completion from a controlled TCP seed |
| native-seeder.stdout.log | Go verifier receiving a complete piece from installed qBittorrent |
| native-search.stdout.log | Live Debian search, peer sample, bounded verification and stopped add |

Each command's separate stdout/stderr log is retained. Earlier harness attempts are also retained. Some early manifest entries predate explicit log-path fields, with logs named after the command record. Later retries use an attempt suffix.

## Execution summary

| Check | Result | Detail |
| --- | --- | --- |
| Dependency verification | Passed | All modules verified |
| Helper build | Passed | Binary fingerprint recorded |
| Go static analysis | Passed | go vet ./... |
| Baseline Go suite | Passed | All four packages, 94 passing test/subtest/fuzz-seed events, one opt-in skip |
| Shuffled Go repetition | Passed | Five runs, 470 passing events, five opt-in skips, zero test failures |
| Baseline Python suite | Passed | 41 tests, zero skips |
| Python repetition | Passed | Ten runs, 410 test executions, zero failures/errors/skips |
| Fresh-process Python trace | Passed | 41 tests under tracing, coverage saved |
| Strict Python run | Passed | 41 tests with development mode and warnings treated as errors |
| Mutation testing | Passed | Three targets, 393,466 aggregate executions |
| Additional contract/widget audit | Failed | 11 methods, seven passed, three failed, one errored |
| Installed-client source retention | Passed | Six cases, matching hashes and sources, stoppedDL, zero downloaded bytes |
| Installed-client HTTP completion | Passed | Both generated 64 KiB fixtures completed |
| Installed-client TCP completion | Passed | Both generated 64 KiB fixtures completed |
| Installed qBittorrent as seed | Passed | Complete 65,673-byte piece verified |
| Public Debian search workflow | Passed | Search, metadata, sampled availability, valid piece and stopped add |
| Race detection | Unverified | Build failed in runtime/cgo before any instrumented tests ran |

The Go event count includes parent tests, subtests, fuzz target seeds and their parent events. There were 41 top-level Test invocations in the baseline, including the opt-in installed-client skip. These counts use different units from Python's 41 unittest methods.

The ordinary Go suite skips TestInstalledClientSeed because it requires a running controlled client. This audit subsequently executed that test through the native-seeder fixture and it passed.

## Open findings

### F1 · Negative file lengths accepted by the helper and rejected by qBittorrent

Priority P2. Reproduced through the built executable and the installed client.

The generated multi-file info dictionary has no single-file length field. Its two files have lengths -4 and 8. Their sum is 4, with one four-byte piece and its expected hash. The helper's aggregate piece-geometry validation succeeds even though one file's length is invalid.

Expected behavior is rejection before discovery, sampling, verification or add preparation. Actual behavior is exit code 0 from both -identify and -merge-metadata. qBittorrent returns HTTP 415 and reports that checked.torrent is invalid. No torrent entry appears in the client.

The saved reproduction is negative_file_length.torrent, hash 47a2a5ae5a490bc6ebd511c4b4b658fd38e3bd1c. The final test is CLIAudit.test_metadata_rejects_negative_file_lengths. Its fixture explicitly removes the single-file length key so the negative-length check is independent of F3.

Inspection points to aggregate validation in peercheck.Metadata.Valid and the metadata paths that rely on it. Total length and piece-count agreement do not validate each file entry. This creates a checked-identity and native-client compatibility gap. The audit demonstrated metadata acceptance and client rejection. It did not construct a swarm that serves a valid piece for this malformed manifest.

### F2 · Empty file paths accepted by the helper and rejected by qBittorrent

Priority P2. Reproduced through the built executable and the installed client.

The generated multi-file torrent contains one four-byte file with an empty path list. Its total length and piece hash are otherwise consistent. The helper's identity and source-merge commands both accept it. qBittorrent rejects it with HTTP 415 and adds no torrent entry.

The saved reproduction is empty_file_path.torrent, hash 09211e4d363d3f3d5c3c9e189d8ce3d2346ea94c. The final test is CLIAudit.test_metadata_rejects_empty_file_path.

The protocol specifies a nonempty path list for each file. It also distinguishes single-file and multi-file layouts by mutually exclusive keys. These requirements support the F2 and F3 expectations. [BitTorrent protocol specification](https://www.bittorrent.org/beps/bep_0003.html)

### F3 · A manifest declaring both layouts is accepted

Priority P3. A reproduced format-validation gap, with client tolerance observed.

The generated info dictionary contains both length and files. Both the helper and qBittorrent accept it. The expected helper behavior is rejection because the declared torrent format requires one layout. This differs in practical impact from F1 and F2, where native rejection was observed.

The saved reproduction is both_layouts.torrent, hash 37f74be784138c40c3f61336d62b43dbf2b3623f. The final test is CLIAudit.test_metadata_rejects_both_single_and_multifile_layouts. Its native add response records one success. The entry was observed while checking resume data, with zero downloaded bytes, then removed from the owned profile.

qBittorrent's tolerance of this particular input does not establish its interpretation across all conflicting layouts. The audit used matching four-byte lengths and demonstrated acceptance. It did not demonstrate cross-client differences in the selected file layout.

### F4 · An explicitly null provider seed count raises in the real interface

Priority P2. Reproduced with actual Tk widgets and the real render function.

Given an otherwise valid row with nbSeeders=None, Window.render evaluates a numeric comparison against zero and raises TypeError. The expected behavior is a usable row showing Unknown, consistent with the application's treatment of negative provider estimates.

The reproduction is RealWidgetAudit.test_unknown_provider_count_renders_as_unknown. The traceback points to companion.py's table-render expression for nbSeeders. The normal -1 representation is covered by the existing behavior. An explicitly null field is the failing input.

The current workflow case snapshots deliberately use null for unavailable refreshed estimates, and the benchmark handles those values. The companion has a narrower rendering contract. This audit injected the nullable row directly into the real renderer. It did not observe the installed search API returning null during the live Debian search.

Normalize provider-row values at a defined input boundary and exercise the actual renderer. Equivalent missing/null size fields should receive deliberate handling in that work. Their failure was not separately asserted in this audit.

### Native compatibility matrix

| Fixture | Helper identify | Helper merge | qBittorrent HTTP result | Client entry |
| --- | --- | --- | --- | --- |
| Valid positive control | Accepted | Accepted | 200, success_count 1 | Present |
| Both layouts | Accepted | Accepted | 200, success_count 1 | Present |
| Negative file length | Accepted | Accepted | 415, invalid torrent | Absent |
| Empty file path | Accepted | Accepted | 415, invalid torrent | Absent |

All probes requested stopped adds. The two accepted entries were sampled during checkingResumeData and removed after inspection, with downloaded equal to zero. Final stopped-state assertions belong to the separate six-case source fixture. The metadata probe is an acceptance test.

## Protocol and bounded-operation evidence

The Go suite exercises the following behaviors using controlled inputs or peers.

- Hexadecimal and base32 magnet identities, optional source fields, malformed hashes and conflicting identities.
- DHT timeout and endpoint limits, duplicate handling, persistent routing sessions and a real loopback UDP exchange with the pinned DHT library.
- A token-bearing DHT response with no announce_peer request. The fixture also checks the queried hash and read-only request flag.
- Handshake and availability handling, including negotiated complete/empty maps, late metadata, collective coverage and singly advertised pieces.
- Valid and corrupt metadata exchange, metadata discovery overlap, endpoint caps, cancellation and joining losing requests.
- Valid, corrupt, silent, cancelled and truncated piece transfers, a complete piece at the 4 MiB limit and short final-piece eligibility.
- Pipelined block responses in different orders, duplicate or unexpected blocks, wrong ranges, choke/reject cases and requested/received byte accounting.
- Verification retry limits, an alternate peer after an early disconnect, and worker enforcement of two trials per comparison.
- Late metadata attachment to the original sample, worker shutdown on EOF, request routing and concurrent reply handling.
- Web-seed range handling, piece hashes, size restrictions and URL constraints in the tested lower-level paths.

These are targeted assertions in the existing tests. The public smoke has no packet capture establishing every outbound message. The non-announcing statement is directly tested in the loopback DHT wire fixture.

The added executable audit also checked 100 generated identities across hex and base32 encodings, nine malformed/unsupported CLI or bound cases, source filtering, duplicate URL removal, accepted source-count boundaries and rejection beyond them. It checked a torrent larger than 2 MiB, merge input larger than 16 MiB, bad base64, mismatched hashes, private/corrupt metadata and malformed worker requests. Rejected merge requests emitted no partial output in those cases. An oversized worker line caused a bounded error exit.

The 100 identities use a fixed generator seed of 731291. Mutated inputs are evaluated separately by the fuzz targets.

The last retained controlled peer results are in controlled-trials.json. They come from actual loopback peers used by the Go tests. The Python workflow tests consume these records through the evidence bridge when the runner sets HEALTHCHECK_TRIAL_EVIDENCE.

| Controlled mode | Outcome | Requested bytes | Received bytes | Trial time |
| --- | --- | --- | --- | --- |
| Valid upload | Piece verified | 82,057 | 82,057 | 3 ms |
| Alternate peer after early disconnect | Piece verified | 82,057 | 82,057 | 2 ms |
| Corrupt upload | Inconclusive, hash mismatch | 82,057 | 82,057 | 2 ms |
| Silent/choked peer | Inconclusive, deadline | 0 | 0 | 1,000 ms |
| Cancellation before requests | Inconclusive | 0 | 0 | 1 ms |
| Cancellation with four requests pending | Inconclusive | 65,536 | 0 | 1 ms |

These durations are local protocol-fixture timings. The cancellation counts distinguish requests already issued from payload actually received. The corrupt upload received the entire candidate piece and still earned no verified label. The workflow layer replays these results with simulated discovery and native reference outcomes, as documented in the earlier B report.

## Mutation testing

| Target | Executions | Configured mutation window | Result |
| --- | --- | --- | --- |
| FuzzMagnetIdentity | 172,534 | 15 s | Passed |
| FuzzCheckedSources | 51,841 | 15 s | Passed |
| FuzzMetadataWire | 169,091 | 15 s | Passed |
| Total | 393,466 | Three windows | Passed |

Each target used two workers. Build and setup time are included in manifest command durations and exceed the mutation windows. Inputs are capped at 64 KiB in the targets. The explicit CLI tests cover larger documented input limits.

The magnet property checks accepted identities against a canonical round trip. The source-merge property checks error-output atomicity and preservation of the checked hash. The metadata-wire property checks that returned metadata remains within its size bound and matches the requested SHA-1 hash. The targets use memory-backed input and perform no public swarm lookup.

These properties did not check the full file-manifest contract. F1 through F3 show why hash preservation and successful mutation runs are insufficient to establish semantic metadata validity. Longer mutation runs and richer valid/invalid manifest seeds remain useful after a shared validator is specified.

## Repeatability and concurrency limits

Five Go repetitions used shuffle seed 731291. They produced zero test failures. The repeated command took 46.835 seconds including process/build overhead. Ten Python repetitions produced 410 test executions with zero failures, errors or skips. Their individual durations ranged from 1.623 to 2.714 seconds, with a mean of 2.288 seconds.

The strict Python run completed 41 tests with no failing warning/resource check. Its unittest duration was 1.598 seconds, while the complete command took 2.194 seconds. This check supplements the explicit worker shutdown assertions. It does not establish the absence of every possible resource leak.

Race detection failed while compiling runtime/cgo. The compiler reported that 64-bit mode was unavailable. No instrumented package test executed. No alternative gcc/clang executable was found in the checked installed locations. Successful repeated tests establish observed stability, while race status remains unknown. Windows race builds require a compatible C compiler and the required mingw-w64 runtime support. [Go race-detector requirements](https://go.dev/doc/articles/race_detector#requirements)

## Coverage and its limits

### Go statement coverage

| Package | Coverage |
| --- | --- |
| cmd/healthchecker | 64.0% |
| internal/discovery | 77.5% |
| internal/magnet | 92.1% |
| internal/peercheck | 74.9% |
| Weighted total | 71.9% |

loadPublicTorrent reached 100% function statement coverage in the ordinary profile while the new malformed-manifest contract tests still failed. That is a concrete example of an executed function having incomplete assertions about supported input semantics.

Selected lower-coverage functions include describeFiles at 33.3% and several wiring functions at 0%. The 0% entries include main, runWorker, public Sample/FetchInfo wrappers and VerifyWithWebSeed. Some of those paths were executed in separate helper/native processes, which are outside this Go coverage profile. The wrapper combining peer verification and web-seed fallback still needs a focused integrated regression with assertions about shared time and payload budgets.

### Python executable-line trace

| Module | Fresh-process traced coverage |
| --- | --- |
| benchmark | 85% |
| checker_worker | 75% |
| companion | 54% |
| field_reference | 89% |

This is Python standard-library trace output. It is executable-line coverage, with tracing enabled for newly created worker threads. It provides neither branch coverage nor subprocess coverage. The fresh trace runs the standard 41-test suite. The separate real-widget and native-client checks are outside these percentages.

An earlier trace followed repeated imports in the repetition process and produced lower diagnostic values. The final coverage table uses the later fresh-process run, whose stdout log is explicitly named python-line-coverage.stdout.log.

## Real interface checks

Three real-Tk audit methods passed or exposed the documented nullable-count error. Actual widgets were created with the window withdrawn. The successful lifecycle test selected five rows from six attempts, enforced the selection cap, compared five simulated candidates, rendered equally supported leaders, verified one candidate and enforced the repeat-verification guard. Routing failure returned the interface to idle with an explanatory status and closed the worker.

The final successful five-candidate fixture recorded first visible results at 386 ms, final visible results at 645 ms and simulated verification at 250 ms. The final gui-metrics.json records these values. These synthetic timings describe event-loop behavior with controlled delays.

The GUI tests use simulated preparation and peer replies. They exercise actual widget state and asynchronous callbacks. They do not establish public discovery latency, visual layout, accessibility, mouse-coordinate behavior or responsiveness under a long real network failure.

## Installed-client results

### Source retention

Six qBittorrent cases passed, covering pinned metadata, magnets without pinned bytes and grouped trackers in both selection orders. Each retained the checked identity, supported tracker and web-seed URLs, stoppedDL state and zero downloaded payload. The grouped primary trackers stayed together, with the backup in the next tier. The source endpoints were inactive loopback fixtures. This verifies storage and grouping, with source reachability unmeasured by that fixture.

### Native HTTP and TCP completion

Both fixtures use two generated 65,536-byte files with different piece lengths.

| Transport | Candidate | First piece after start | Full completion after start |
| --- | --- | --- | --- |
| Local HTTP web seed | 16 KiB pieces | 4.664 s | 4.664 s |
| Local HTTP web seed | 32 KiB pieces | 4.644 s | 4.644 s |
| Local TCP seed | 16 KiB pieces | 4.673 s | 6.127 s |
| Local TCP seed | 32 KiB pieces | 4.678 s | 6.139 s |

The TCP fixture served 131,072 payload bytes in total. Its discovery settings were disabled and binding was loopback. These are controlled local full-completion results. Polling affects the precision of the observed timestamps.

The HTTP and TCP fixtures demonstrate the reference observer and actual qBittorrent data path on small generated files. They do not estimate public full-download completion probability.

### Installed qBittorrent as a peer

The native-seeder fixture passed TestInstalledClientSeed using the installed client. The Go verifier requested and received 65,673 bytes and validated the complete piece. Its logged trial duration was 1 ms, while the surrounding native command took 16.904 seconds including client startup, preparation and test invocation.

### Lawful public Debian workflow

The optional Debian plugin was present and returned the standard installer. The helper validated the official metadata for debian-13.8.0-amd64-netinst.iso, info hash e75a1a6b922815d64cfa9b8904208d3a85143495. The metadata described one 794,820,608-byte file and 3,032 pieces of 262,144 bytes.

Discovery contacted 16 nodes, received seven DHT responses and reached the 64-endpoint cap. Eight endpoints were sampled. Three peers responded and supplied valid maps, each claiming a complete copy. The helper received and verified one 262,144-byte piece in 4.440 seconds. The stopped add returned success_count 1 and the expected hash. The client reached stoppedDL.

This is new live evidence of the search-to-check-to-stopped-add workflow. The full command took 31.639 seconds. The trial time excludes search, metadata preparation, discovery, client startup and add staging. qBittorrent did not start a native public download in this smoke test.

## Relationship to earlier public ranking results

The C observations in review-c-workflows-2026-12-02.json predate this audit and retain their original evidence status. They include two accepted pairs repeated within one session. The checker obtained two valid Debian pieces and resolved ties in its own samples. Four native reference submissions produced no observed first piece. Provider HTTP 403 responses prevented a fresh listed-seed baseline.

Those observations are relevant context, with no new public head-to-head rerun claimed here. The successful public helper transfer in this audit does not resolve why the earlier native reference downloads failed to receive a piece in their observation windows. Native partial bytes, detailed connection phases and matched peer endpoints are insufficiently recorded to attribute the discrepancy to a specific cause.

The evidence therefore supports supervised evaluation of transfer checks, while the claim that the software reliably finds a better native download than the listed-seed baseline remains open.

## Recommended implementation order for Astra

1. Define and reuse structural metadata validation. Reject negative file lengths and empty paths, and require exactly one declared file layout. Apply the same rules to pinned files, cache entries, peer metadata, late attachment and source merging. Preserve exact info bytes and valid existing file layouts. Add the saved malformed fixtures to ordinary regressions and assert rejection before discovery or client submission.
2. Normalize nullable provider fields before rendering. Keep -1 and null as unknown observations and return a usable interface for incomplete rows. Move the real renderer reproduction into the ordinary suite alongside the current selection tests.
3. Run the concurrent Go suite with a compatible race toolchain. The current record is a compiler failure and supplies no race verdict. A compatible environment is required for that check.
4. Add focused integration coverage for the peer-to-web-seed fallback wrapper and production wiring. Assert one shared deadline, one-piece request budget, correct received-byte accounting, cancellation and cleanup across both paths.
5. Diagnose the native startup gap before revising ranking defaults. Reuse the existing observer and paired_check transport telemetry. Record partial native bytes, peer endpoints and phases so a successful helper trial can be compared with the subsequent native connection attempt. Retain inconclusive outcomes and request budgets.
6. Repeat accepted pairs with available fresh provider estimates over separated observation periods. Preserve the current distinction between helper verification, native startup and full completion. The blocked baseline requires new accessible observations.

Items 1 and 2 have concrete failing reproductions. Item 3 is an environment-dependent validation gap. Items 4 through 6 address coverage and the user's outcome measurement. Broader ranking changes should be judged using native outcomes once those measurements are available.

## Reproduction

Run the commands from the repository root. Each phase records its own commands and results. The audit phase currently exits unsuccessfully because the four documented contract checks remain open. The stress phase exits unsuccessfully when its race build fails on this compiler.

~~~powershell
python -B validation-2026-12-02-thorough/run_checks.py baseline
python -B validation-2026-12-02-thorough/run_checks.py audit
python -B validation-2026-12-02-thorough/run_checks.py stress
python -B validation-2026-12-02-thorough/run_checks.py fuzz
python -B validation-2026-12-02-thorough/run_checks.py coverage
python -B validation-2026-12-02-thorough/run_checks.py native
python -B validation-2026-12-02-thorough/run_checks.py followup
~~~

For a minimal metadata reproduction, run the built helper with -identify and -torrent pointing at either invalid fixture in the evidence directory. It currently returns the checked identity instead of rejecting the file. The native_metadata_probe.py script reproduces the installed-client comparison in a temporary profile.

## Execution corrections and remaining limits

The first negative-length audit fixture also contained a single-file length key. The final fixture removes it and independently reproduces the negative-file-length acceptance. The first 10-method audit log remains available. The final 11-method audit adds the empty-path case and still has three failures and one error.

The first native metadata probe stopped on qBittorrent's HTTP 415 rejection. Its corrected version records that expected rejection and continues through all cases. Both logs are preserved. The validation runner was also updated to propagate failed phase results through its exit status.

The production source was held fixed during testing. The audit adds three Go fuzz targets, validation scripts, generated fixtures, logs, coverage and this report. The manifest records source hashes because the repository lacks commits. Existing historical benchmark files were preserved.

Unverified areas include race behavior, multi-day public ranking accuracy, public full-download completion, alternative client versions, other operating systems, visual/accessibility review, installer/distribution packaging and long-duration memory/socket soak behavior. Proxy, selected-interface, forced-encryption and uTP-only configurations are guarded as unsupported by the companion. This audit tests those guards through existing assertions, with no end-to-end support claim for those routes.
