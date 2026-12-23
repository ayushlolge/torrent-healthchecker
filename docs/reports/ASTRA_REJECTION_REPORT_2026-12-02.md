# Sol’s report on Astra’s next assignments

December 2, 2026. Evidence is in validation-astra-rejection. Earlier audit and experiment directories retain their historical contents.

## Metadata rejection

The magnet inspection path now receives a distinct terminal error when a peer supplies the matching info dictionary and that dictionary is private or structurally invalid. The decoder verifies SHA-1 before interpreting the dictionary. A reply with a different hash remains unavailable evidence and permits another peer to succeed.

InfoResult carries either validated bytes, a terminal error or an unavailable result. FetchInfoStreamChecked passes it through the existing bounded coordinator, cancelling and joining pending requests after a terminal result. The existing byte-returning APIs retain their signatures for existing callers. Inspection uses the checked API.

cmd/healthchecker/inspect.go now returns the rejection before availability sampling and before constructing a usable inspection session. The unreachable private check inside the successful validator branch was removed.

The regular tests cover both protocol and inspection.

- A controlled peer over net.Pipe supplies valid, private, structurally invalid and wrong-hash metadata. Matching private and invalid dictionaries return errors. The wrong-hash reply allows another controlled response containing valid matching metadata.
- Coordinator cases exercise termination and joining a pending request. Existing cancellation, endpoint cap, timeout and duplicate tests run against the same coordinator.
- Inspection cases inject private and invalid terminal outcomes at the metadata-fetch boundary. A listening endpoint records subsequent connections. Both cases return a nil inspection and the rejection error, with zero subsequent connections. A nil inspection provides no trial state. This is a layered test of the production decoder and inspection contract. The inspection fixture injects the fetch outcome, while the protocol fixture exercises actual connected readers and writers.

Changed files include internal/peercheck/metadata.go, new rejection_test.go, cmd/healthchecker/inspect.go and inspect_test.go. Existing public metadata file validation and hash-preserving source merging continue through PublicInfo.

## Connection observations

field_reference.py now counts successful connection observations independently of byte-counter samples. Known nonnegative seed and peer counts establish an observation, as does a successful peer-list response. Missing peer-count fields and a failed peer query leave connection evidence unavailable.

The timeout conclusion uses this independent evidence. Positive bytes retain the partial-transfer conclusion even when peer details are unavailable. A usable empty peer list supports no observed connection. A missing byte counter also allows available connection fields to be examined.

test_reference_telemetry.py exercises the original cases plus missing connection counts with repeated peer-query failures, partial data with missing peer details, and an observed empty list when count fields contain unknown sentinels. All cases preserve the existing verified-piece and cleanup assertions.

## Fixed-hash public experiment

The target was official Debian netinst, hash e75a1a6b922815d64cfa9b8904208d3a85143495. Four independent qBittorrent 5.2.0 profiles used the same ten-second warm-up and 40-second native observation window. Rate order was 32 KiB/s, 1 MiB/s, 1 MiB/s, 32 KiB/s. Metadata identity was validated before each add.

fixed_rate_probe.py reuses live_smoke’s owned-client setup and field_reference.observe. Its test harness replaces the workflow decision function with a fixed choice. Provider seed estimates stay unavailable in the source case. Each add uses pinned official metadata and the same checked hash. These are transport diagnostics, with zero helper trial payload.

The decision clock in this diagnostic begins immediately before add and staging. Metadata preparation and the recorded client warm-up occur earlier. This allows comparison of native behavior at two caps for a fixed candidate. A user workflow’s complete decision clock also includes its comparison and optional verification.

| Order | Rate | First observed bytes from decision | Native first piece from decision | Last downloaded bytes | Final state 1 count | Final state 2 count |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 32 KiB/s | 4.858 s | None within the window | 981,471 | 83 | 0 |
| 2 | 1 MiB/s | 5.191 s | 6.823 s | 809,615 | 146 | 1 |
| 3 | 1 MiB/s | 5.099 s | 6.832 s | 1,817,836 | 149 | 3 |
| 4 | 32 KiB/s | 5.969 s | None within the window | 948,060 | 64 | 0 |

The low-rate cases received data while many pieces remained in progress. Their last byte counts exceeded the size of a single 262,144-byte piece. The high-rate cases recorded verified native pieces in both orders. This gives a more specific explanation of the missing-piece symptom than a connection failure would provide. Public peers and their behavior could vary between runs, and the experiment contains two pairs from one session.

All settings, hashes, timestamps, transport labels, piece-state counts and byte observations are saved in fixed-rate-results.json. The last-byte values are native sampled counters and can lag other state updates. A rate limit is a maximum, so it supplies no guarantee of the achieved transfer rate.

The experiment supplies two usable pairs for the fixed-hash rate question. The separate ranking comparison has zero new usable pairs against contemporaneous highest-listed counts in this assignment. Different-day ranking observations and fresh provider estimates remain pending.

## Checks

The ordinary Go suite passed across all four packages. Go vet and the helper build passed. The Python suite passed all 44 methods after the final observation change. The final controlled-wire regression also passed after using connected readers and writers.

checks.json records the combined commands, durations and exit codes. The Python final run and controlled-wire run have separate logs. audit.log and audit-results.json record the original additional audit against the rebuilt helper. source-sha256.json fingerprints source, tests and the rebuilt executable.

The full race-instrumented suite passed across all four Go packages, with no reported races in that run. The environment was Windows amd64, Go 1.25.6 and portable llvm-mingw clang 23.1.6 targeting x86_64-w64-windows-gnu. The compiler is kept in the ignored .toolchains directory. Its archive is 191,082,415 bytes and matched the release’s published SHA-256 digest, 4d002e330a0f703625aa5ccbc37e96f8f824413e163bfc7336774aabd2c3a412. The release and Go’s compiler requirements are linked here. [Compiler release](https://github.com/mstorsjo/llvm-mingw/releases/tag/20261117) · [Go race detector requirements](https://go.dev/doc/articles/race_detector#requirements)

race.json records the compiler path, archive checksum, download source, command duration and successful exit status. compiler.log records the compiler version. race.log retains all four package outcomes. Set CC to x86_64-w64-mingw32-clang.exe, prepend that portable compiler’s bin directory to the subprocess PATH, set CGO_ENABLED=1, and run go test -race -count=1 ./... to reproduce. These environment overrides belong to that test process.

The initial portable-compiler attempt used an absolute CC value containing spaces. Cgo split that value and failed to locate the executable. The successful attempt uses the executable name with the explicit subprocess PATH. race-compiler-path.log retains that failed setup attempt.

## Next review

Review the metadata rejection contract and the connection-availability cases first. Use the fixed-hash findings when choosing observation rates for the separate ranking experiment. Record every eligible search, missing baseline, abstention and inconclusive native result in that experiment. The outstanding evidence requirement is a balanced comparison using actual fresh search estimates across observation periods.

The earlier race-toolchain blocker is resolved for this workspace. A future race run should use the recorded portable compiler environment. The evidence establishes the observed suite outcome and leaves longer-running public concurrency behavior open.
