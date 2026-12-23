# Sol’s implementation follow-up for Astra

December 2, 2026. New evidence is in `validation-astra-followup`. The original `validation-2026-12-02-thorough` directory retains the before-fix record.

## Assignment status

| Assignment | Result |
| --- | --- |
| 1, reproduced defects | Fixed. All 11 audit checks pass against the rebuilt helper. |
| 2, precise verification messages | Implemented and tested with tied input orders, runner-up success, and both saved Debian rounds. |
| 3, native startup observations | Implemented. Controlled completion and four public diagnostic arms exercised. |
| 4, decision measurement | Controls implemented and initial observations saved. Different-day repeats, fresh listed counts and a balanced experimental matrix remain pending. |
| 5, concurrency and fallback | Fallback regression passes. Race build still fails before tests because the installed compiler lacks 64-bit support. |

## Metadata and interface fixes

`internal/peercheck/manifest.go` adds PublicInfo. It reads the original dictionary, requires exactly one layout by key presence, checks each multi-file length before summing, rejects overflow, empty file lists and empty path lists, requires each file length field, excludes private metadata and validates piece geometry. It leaves the hashed bytes intact.

The file loader in `cmd/healthchecker/inspect.go` serves normal file inspection, cached metadata and late attachment. It now calls PublicInfo. Source merging in `merge.go` uses the same validator. Peer metadata exchange calls it before returning a hash-matching dictionary. Invalid peer metadata remains unavailable to sampling and verification.

The regular Go suite now covers valid single/multi-file layouts, the three original malformed layouts, absent layout, zero total and overflow. The metadata wire fixture now supplies a structurally valid dictionary spanning multiple exchange blocks. Its earlier fixture contained arbitrary bytes. The wire fuzz property also requires structurally valid returned metadata and has a valid seed.

`companion.py` uses provider_number for filtering and rendering numeric estimates. Missing, null and negative values display as unknown. Zero remains zero. The regular Python suite creates actual withdrawn Tk widgets and checks rendering and selection with these inputs, including missing size and seed fields.

The audit was copied into the new evidence directory so its output stays separate from the historical record. Its expected success wording was updated for assignment 2. Its malformed-metadata and nullable-field assertions were preserved.

## Verification messages

The recommendation names the candidate from which the checker received a valid piece and includes peer/web-seed provenance when available. It lists alternatives with no trial as transfer untested and unsuccessful trials as tried, inconclusive. Advertised completion evidence remains visible on its own line. Before any successful trial, the text says no verified transfer yet.

Regular regressions cover both orders of an exact tie and an inconclusive first candidate followed by runner-up success. The first success stops further requests. `debian-wording-replay.json` retains rendered messages for the two historical Debian rounds. Each correctly names netinst as verified and DVD-1 as transfer untested, with equal advertised completion evidence.

## Native observations

`field_reference.py` records submission and native-start offsets, first observed connection and payload offsets, last observed native bytes, transport labels, telemetry failures, number of usable telemetry samples and the polling interval. Time offsets use decision start when supplied, otherwise the observer’s pre-submission start. Existing first_piece_seconds and completed_seconds remain relative to native start. Their decision_to equivalents include the earlier work.

The helper’s trial now includes the attempted peer endpoint. The observer checks the native peer snapshots for that endpoint and retains match, no match observed, or unknown. Web-seed trials carry their source without claiming a peer endpoint. The endpoint is a momentary observation. A missing match cannot establish that a connection never occurred between polls.

Timeouts are classified using the available observations as no observed connection, connected with zero observed bytes, partial transfer or telemetry unavailable. A verified piece has its own outcome. Unit cases cover these outcomes, matching endpoints and cleanup. Native piece-state counts were added after the first public arm, so the first arm lacks that field.

The controlled TCP fixture completed both 65,536-byte torrents. First pieces arrived 3.074 and 3.063 seconds after native start, and completion took 4.622 and 4.614 seconds. The seed served 131,072 total payload bytes. Native counters last reported 65,527 bytes for each torrent despite completion. These are sampled counters whose updates can lag the piece-state API.

## Public diagnostic results

All four arms used official Debian metadata and separate temporary qBittorrent 5.2.0 profiles. Counts in the input case remain unavailable. No highest-listed result is inferred. Each verification trial requested and received one 262,144-byte piece. Total helper payload across the three verification arms was 786,432 bytes. Compare-only spent zero trial payload.

The 1 MiB/s limit is an illustrative experimental choice. It has no claim to represent the user’s measured connection. Warm-up is ten seconds of running the empty isolated client before the decision. That interval is recorded separately from the decision clock.

| Policy and condition | Choice | Decision seconds | Native first piece from decision | Last native bytes |
| --- | --- | --- | --- | --- |
| Checker, 32 KiB/s, fresh profile | DVD-1 | 16.416 | None in the observation window | 926,779 |
| Checker, 1 MiB/s, fresh profile | netinst | 9.528 | 17.791 s | 944,519 |
| Compare-only, 1 MiB/s, 10 s warm-up | netinst | 6.649 | 12.241 s | 436,708 |
| Checker, 1 MiB/s, 10 s warm-up | DVD-1 | 10.421 | 16.683 s | 445,541 |

The initial arm verified a helper piece in 1.965 seconds. qBittorrent connected at 17.840 seconds from decision and first reported payload at 20.749 seconds. It received substantial partial data during its 40-second transfer window and completed no piece. This reproduces the earlier missing-piece symptom while showing active native transfer. The helper’s endpoint was absent from the sampled native peer lists.

The three higher-rate arms each observed native verified pieces. Their final state counts included respectively 150, 144 and 138 entries in state 1 alongside one, one and two entries in state 2. These observations justify retaining piece distribution alongside the byte counter. They leave the cause of the initial timeout open.

Peer samples, selected hashes, policy work and rate conditions differ between arms. The observations support further experiments on the reference rate and piece distribution. They do not isolate a causal effect of rate, warm-up or verification, and supply no general ranking advantage. The compare-only result was quicker in this small same-session set, with different native candidates selected.

## Measurement controls

The companion records provider observation time when search results arrive and selection time when comparison starts. Saved provider fields include these timestamps. Existing historical cases retain their original unavailable estimates.

`live_smoke.py` accepts --workflow-rate and --workflow-warmup. Defaults retain the original rate and fresh-client condition. Candidate order rotates on a two-round cycle alongside the existing three-position policy rotation. Reversed cases also reverse their corresponding observations. Rate flows through the workflow’s piece-budget eligibility check, native add, staging assertion and recorded result.

For example, a later controlled experimental repeat can use the existing --workflow-pair option with --workflow-rate 1048576 --workflow-warmup 10 and a fresh --output path. Use a newly saved acceptable pair with provider timestamps for the listed baseline. Different-day evidence requires future observation periods.

## Verification and evidence

| Check | Result |
| --- | --- |
| Full Go suite | Four packages passed. Command took 14.172 seconds in final-checks.json. |
| Python suite | 44 methods passed. Last run reported 1.438 seconds. |
| Go vet and helper build | Passed. |
| Additional audit | All 11 passed. Last run reported 4.309 seconds. |
| Fallback regression after final test cleanup | Passed. |
| Native source retention | Six cases passed, including tracker tiers, stopped state and zero downloaded payload. |
| Controlled TCP completion | Both fixtures completed with new observations. |
| Race detector | Build failed in runtime/cgo, cc1.exe lacks 64-bit mode. No instrumented tests executed. |

`final-checks.json` and separate logs retain commands, exit codes and durations for the combined validation. `source-sha256.json` fingerprints source, tests and the rebuilt helper. Native observations and their settings are in the four public-debian JSON files and native-tcp.json. The source fixture log retains all six cases.

The first restricted test run encountered blocked loopback connections. Tests were rerun with the required network access. An early new fallback fixture echoed the helper peer ID and was rejected as a self-connection. The fixture now changes that ID and exercises payload-request suppression correctly. An early widget test toggled a retained selection off. It now clears selection between independent cases. Logs retain these attempts. The final production behavior passes the required checks.

The fallback test uses the shared orchestration behind VerifyWithWebSeed with an injected local HTTP client. Production retains its public-address dialer. Cases cover peer disconnect before requests followed by a valid web-seed piece, cancellation, shared deadline exhaustion and suppression of fallback after a peer payload request. Each verifies the one-piece byte bound. The new handler counter uses atomic access.

## Remaining work for Astra

1. Arrange a compatible race-test environment and run the concurrent suite. The available GCC at C:/MinGW/bin/gcc.exe cannot compile this race build. Searches found no clang or clang-cl executable on PATH.
2. Capture fresh counts from an actual accepted qBittorrent search and repeat a balanced policy/rate/warm-up matrix across different days. Preserve missing-count abstentions and the original reference condition. The current session supplies initial diagnostics.
3. Investigate the low-rate timeout using piece-state distribution and partial bytes, with fixed torrent identity and recorded peer observations. Endpoint handoff through an isolated client’s existing addPeers API could be evaluated as a distinct experiment if Astra selects it. Measure its native outcome before changing defaults.
4. Keep the distinction between a helper piece, a native first piece and full completion. Public full-download completion remains unmeasured. Existing protocol scope, explicit verification limits, network guards and ranking defaults remain the basis of the implementation.
