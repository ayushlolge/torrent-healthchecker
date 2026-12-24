# Torrent HealthChecker

Use the local companion to compare up to five public BitTorrent v1 results you would actually download. Search uses qBittorrent’s enabled providers. The Debian search plugin is an optional source of official installer images.

## Repository layout

- `cmd/healthchecker` & `internal/`: Go discovery, BEP 9 metadata, BEP 15/48 tracker scrape, BEP 6 peer check, verification, and cache packages. Built as `healthchecker.exe` in the project root (not inside `plugin/`).
- `thc/`: Python package for paths/cache eviction (`paths.py`), qBittorrent Web UI client (`qbt_client.py`), ranking/formatting/merging (`ranking.py`), shortlist persistence (`shortlist.py`), worker pipe orchestration (`worker_client.py`), and Tkinter UI (`ui.py`), with `companion.py` as the root launcher and compatibility module.
- `plugin/healthchecker.py`: Optional Debian search plugin for qBittorrent.
- `scripts/`: Live smoke, field reference, benchmark, diagnostic, and timing runners (`live_smoke.py`, `field_reference.py`, `benchmark.py`, `ui_timing.py`, `comparison_timing.py`, etc.).
- `tests/`: Python unit tests (`python -B -m unittest discover -s tests -p "test_*.py"`).
- `docs/reports/` & `experiments/`: Saved pilot reports, handoffs, and historical JSON/JSONL experiment captures.

## Run on Windows

1. Start qBittorrent and enable its local Web UI. The companion connects to 127.0.0.1 on port 8080. Set the QBT_PORT environment variable for a different port.
2. Build the Go helper in the project root and launch the companion with Python 3.9 or newer.

~~~powershell
go build -o healthchecker.exe ./cmd/healthchecker
python companion.py
~~~

3. Search by name (press `<Return>` in the search box or click **Search**). Click rows to check up to five acceptable alternatives, then click **Compare selected** (or **Cancel** to abort an active search, comparison, or verification). Each row has a visible checkbox, and the counter shows how many are selected. Click a checked row again to uncheck it, or use **Clear selection** to start again. Ctrl is unnecessary. You can also use the arrow keys to move and Space to toggle a row. Choices stay with their torrents when results reorder. Matching info hashes share one comparison row. Original names, human-readable binary sizes (`KiB`/`MiB`/`GiB`), provider seed estimates, links, and a separate **Tracker** column remain visible. The table supports both vertical and horizontal scrollbars and displays up to 500 results.
4. Click **Verify best match** to permit a bounded payload trial. **Add selected stopped** sends a selected result to the local client. Start it there when ready.

After comparison, **Verified to start** names each result that sent a hash-verified piece. **Strongest evidence of finishing** names a unique leader with full advertised coverage, using the number of complete-copy claims to break ties. Tied leaders are named as **equally supported**. A sample without usable piece maps shows **Coverage unknown**. A sample with partial maps shows **Completion coverage is incomplete**. Adding a checked HTTPS result sends the validated metadata bytes directly to qBittorrent.

Adding a checked result also retains source hints from its matching selected duplicates. The Go helper validates their shared public v1 identity and combines supported trackers and web seeds. With pinned metadata it preserves the exact hashed info dictionary, the primary tracker's groups and priority, and the legacy announce fallback. Additional tracker groups follow the primary groups, with duplicate URLs removed. Without pinned metadata it submits one magnet containing the checked v1 hash, display name, and combined supported trackers and web seeds. Original links remain available in Inspect files and saved observations. Run `python -B scripts/live_smoke.py --source-fixture` to check six stopped adds against the installed client using generated metadata, covering both duplicate orders, magnets without pinned bytes, and tracker groups. Every add must retain its sources and remain stopped with zero downloaded payload.

Use **Save comparison** to save selected rows, or all rows in the current comparison, with original links, listed seed estimates and observations. The resulting JSON can be passed to the field benchmark or timing runner. New companion buttons and labels load when the companion starts.

Use **Save shortlist** with two to five checked releases to keep your alternatives in a local JSON file. **Open shortlist** restores them, the release you last added, and previous observations with their ages. **Recheck alternatives** checks every saved alternative again using the existing network guards (clearing stale prior observations while keeping `previous_observation` safely handled and saving fresh observations). Previous observations remain visibly historical until a fresh check finishes. A successful stopped add records your chosen release. Fresh checks and choices update the opened file. Save comparison remains available for benchmark exports.

To measure missed working alternatives, add **--candidate-followups** to the three-policy workflow command. The runner saves all policy decisions before independently trying each original candidate in its own temporary client. Follow-up observations use a separate 40-second clock from native start and the configured per-torrent download limit. They can download file payload. The resulting `.followups.json` reports how often an abstention was followed by a working candidate and how often only the alternative to a recommendation worked. These later observations can encounter a changed swarm. The ordinary strategy comparison continues to include decision time in its shared deadline.

Use **Inspect files** on a compared result to review names and human-readable sizes from its validated metadata, including ancillary files, in a scrollable dialog. The dialog shows up to 20 files and reports the total file count. It also shows the piece length and how many pieces fit the verification limit. Jackett configuration errors are shown as provider warnings and excluded from the torrent rows.

For the Debian source, install `plugin/healthchecker.py` through qBittorrent’s Search plugins dialog and search for netinst. Compare the edition and architecture you want.

## Evidence

Each candidate has a **12-second** hard inspection cap covering an 8-second non-announcing DHT lookup and a 4-second post-DHT tail. Peer sampling checks up to **24** distinct canonical public endpoints (**8** concurrent connections, 3 seconds each). With trusted torrent metadata, peer checks start as addresses arrive during discovery. Magnets without metadata also start pipelined BEP 9 metadata requests (**4** blocks in flight per peer, up to 24 peers / 8 concurrent) as addresses arrive, and their validated metadata is used to check piece maps after discovery. Direct HTTPS torrent links are supported. Links requiring provider-specific resolution can return an error.

Read-only tracker scrape (`BEP 15` UDP and `BEP 48` HTTP/HTTPS `/scrape`, zero announces) runs concurrently against up to **5** distinct public trackers within a **2.5-second** deadline. Scrape outcomes (`best_seeders`, `best_leechers`, `responded/attempted`) are displayed in the separate **Tracker** column and never alter peer coverage or ranking.

Comparison orders known combined piece coverage, complete-copy reports, then responding peers. Missing bitfields leave coverage unknown. Provider seed estimates are displayed independently. During verification the helper reconnects to a peer advertising an eligible piece—preferring peers advertising a complete bitfield (`complete-peer-first`) before falling back to partial peers—requests blocks after unchoke, hashes them in memory, and closes the connection. If the peer trial is inconclusive before requesting payload, a single-file torrent can try up to **3** distinct validated HTTP or HTTPS web seeds from its metadata or magnet. The helper requests one byte range, checks the complete piece hash and labels the transfer source. The peer and web-seed paths share one deadline and byte budget. Web-seed success leaves peer coverage as observed. Only a matching complete piece receives the verified label. A piece can verify even when the wider sample has partial coverage.

Peer transfers keep up to four 16 KiB block requests in flight for the selected piece. Replies are matched to requested offsets and assembled in memory, including replies arriving out of order. Duplicate blocks, unrequested offsets, incorrect lengths and corrupt pieces fail verification. Requested payload counts include all outstanding requests when a trial stops. The complete piece still has to pass its hash check within the candidate's 4 MiB and 30-second limits.

Reports include the torrent's piece length and the count of pieces that fit the trial limit. A short final piece can fit even if ordinary pieces are larger. When every piece exceeds 4 MiB, the companion shows that the trial is unavailable.

Trial reports include both requested bytes and payload bytes read by the checker. Partial peer frames and truncated web-seed responses contribute their observed payload bytes even when verification fails. These counters exclude metadata, protocol headers and DHT traffic.

Each trial allows one piece of at most 4 MiB and 30 seconds. Verification skips rows with missing metadata or no piece within the cap. A failed first trial permits one more eligible candidate. A peer disconnecting before any payload request or receipt permits one alternate sampled peer inside the original deadline. The comparison window allows one verification action per comparison. Identical observations preserve selection order. Verification proves a recent transfer of that piece. The rest of the download may still stall.

The companion disables its direct checks when qBittorrent reports a selected interface or address, proxy, I2P, disabled DHT, required encryption, µTP-only transport, or missing required preferences. The standalone Go CLI uses the operating system’s default route.

The companion starts one shared discovery worker over a unified `"v": 1` JSON pipe protocol after the network check passes. Its routing table survives later comparisons and persists warm routing nodes across worker restarts while each torrent receives a fresh peer sample. Clearing a comparison releases its sample and verification state. Closing the companion closes the worker and its sockets. If a later network check fails, the worker closes before more checks are allowed.

Cached state is stored under `THC_CACHE_DIR` when set, otherwise `%LocalAppData%\torrent-healthchecker` on Windows (and `$XDG_CACHE_HOME/torrent-healthchecker` or `~/.cache/torrent-healthchecker` on Unix):
- `metadata/`: minimal `info`-only validated `.torrent` files written atomically, with automatic eviction at **30 days**, **200 files**, or **64 MiB** total.
- `dht/nodes.json`: warm persistent DHT routing cache capped at **7 days** and **256 nodes** (non-public or future-skewed entries ignored).

The worker also enforces at most two verification attempts across the retained comparison, even when accessed directly through its pipe protocol. Together with the 4 MiB limit for each attempt this bounds requested trial payload at 8 MiB. Releasing every sample permits a new comparison and resets that budget.

The table displays observed transfer, tracker scrape, and peer coverage evidence in separate columns. A successful piece transfer can appear alongside partial advertised coverage. Completion evidence includes the number of pieces advertised by only one sampled peer. These claims describe the sampled peers at check time. They are not a probability of completing the full download.

JSON reports also retain DHT reply counts, traversal completion and whether the endpoint cap was reached. If queries were attempted and none replied, the table says discovery received no replies while leaving coverage unknown. This observation does not distinguish network filtering, unavailable bootstrap nodes or other causes, and is not evidence that a torrent has no seeds.

## Standalone discovery and tests

~~~powershell
go run ./cmd/healthchecker -magnet "magnet:?xt=urn:btih:<infohash>" -check-peers
go vet ./...
go test -count=1 ./...
python -B -m unittest discover -s tests -p "test_*.py" -v
~~~

Note on `go.mod`: when working in an online environment, periodically review and upgrade pinned Go dependencies (`github.com/anacrolix/dht/v2`, `github.com/anacrolix/torrent`, and `golang.org/x/*`) with `go get -u` and re-run `go test -count=1 ./...`.

Use -torrent with a public v1 .torrent file for advertised coverage. Default CLI checks request zero file payload. The -session option emits a JSON sample and waits for the word verify on standard input. Closing the input ends the session.

The TCP fixtures exercise valid and corrupt multi-block pieces, a silent peer, cancellation and the piece size limit. The Python suite exercises ranking, shortlist persistence, metadata cache eviction, worker protocol handling, fallback and routing restrictions. For an opt-in public smoke test, `python -B scripts/live_smoke.py` uses the installed Windows client in a temporary profile with a loopback Web UI. It searches for the standard Debian installer, tries one piece, and adds the result stopped. A public swarm can return no reachable peers. The field comparisons below retain the original provider estimates and observation limits.

The peer parser negotiates the Fast Extension and accepts negotiated Have All and Have None messages. After negotiation it immediately sends Have None, as required by [BEP 6](https://www.bittorrent.org/beps/bep_0006.html), because the checker holds no content pieces. It also supports interleaved extended/BEP 6 control frames without stalling piece-map reads and retains an early unchoke for the transfer phase. Unnegotiated full-copy claims stay unknown, and a rejected piece request ends the trial promptly.

Run `python -B scripts/live_smoke.py --peer-fixture` to verify a generated 65,673-byte piece served by the installed Windows client in a temporary profile bound to loopback with discovery disabled. The fixture needs five blocks and exercises refilling the four-request window. Run `go test -v ./internal/peercheck -run TestPipelineTiming` for the controlled latency comparison. With a simulated 20 ms round trip per flight, the 256 KiB fixture verified in approximately 333 ms using one outstanding request and 84 ms using four. Both requested exactly 262,144 bytes. Live speed depends on peer scheduling and bandwidth.


## Compare against listed seeds

Run `python -B scripts/benchmark.py "your search"` and select two editions you would accept. This opt-in experiment compares the same pair of public peer observations under both selection rules and requests at most 8 MiB total. Its reported times reconstruct the sequential policy from the observed trial durations. Treat absent provider counts as unscorable. Public full-download completion is unmeasured. Run `go test -v ./internal/peercheck -run TestDecisionBenchmark` for the reproducible one-piece full-download fixtures and measured local timings.

For actual time from a decision to qBittorrent's first piece, run the command below with saved pairs of acceptable public torrents. Each policy gets a fresh temporary client. The listed-seed policy goes straight to the download. The compare-only policy uses the companion's completion leader and spends zero trial payload. It abstains if there is no unique leader with full advertised coverage. The checker policy adds the existing bounded piece verification. Each clock includes its decision work, adding the result stopped, confirming its identity, and starting it. The benchmark scores arrivals within the same 40 seconds from the decision and records later arrivals in a separate 40-second download window at 32 KiB/s. Sequential runs rotate the three policy positions across cases and rounds. Unknown outcomes and ties are retained. Completion runs are restricted to designated fixtures of at most 1 MiB.

~~~powershell
python -B scripts/live_smoke.py --workflow-pair experiments/public-film-720p-don-pair.json experiments/public-debian-pair.json --rounds 1 --output workflow-three-policies.json
~~~

### Warm-profile `n >= 20` 1 MiB/s evaluation guidance

For a properly powered comparative field evaluation (`n >= 20` distinct public pairs) under realistic desktop bandwidth (`1 MiB/s` = `1048576` bytes/s):

1. Pre-warm each isolated client profile (`--workflow-warmup 10` or similar) and pre-populate the shared `THC_CACHE_DIR` DHT routing table so cold bootstrap variance does not dominate short windows.
2. Run rotating sessions with `--workflow-rate 1048576 --session-index <next>` across at least 20 pairs (carrying `--session-index` across batches and capturing fresh provider seed counts at run time):
   ~~~powershell
   python -B scripts/live_smoke.py --workflow-pair <pair1.json> <pair2.json> ... --rounds 1 --session-index 0 --workflow-rate 1048576 --workflow-warmup 10 --candidate-followups --output warm-1mib-results.json
   ~~~
3. Compare the `checker` and `compare_only` arms against both:
   - the `highest_listed` baseline (plus the surfaced `tracker_scrape` seed/leech summaries recorded per candidate), and
   - an **"add top 2"** baseline (submitting the top two candidates concurrently without pre-check filtering) to quantify whether HealthChecker's pre-download check reduces dead starts or wasted bandwidth relative to simply starting the top two listed results.
4. Keep `decision_seconds` (pre-staging policy time) separate from `staging_s` (client add/stop staging time) when analyzing latency.

In the two live runs in `workflow-benchmark.json`, neither strategy produced a qBittorrent piece inside the equal 40-second decision window. For Big Buck Bunny the checker spent 22.131 seconds choosing and verifying the DON result. Its independent qBittorrent piece arrived at 50.569 seconds from the decision, including staging. The higher-listed choice yielded no piece during its 40-second transfer window. Neither Debian choice produced a qBittorrent piece in its transfer window. The cases use saved provider counts and sequential network conditions.

The workflow experiment allows both checker policies to run when listed counts are tied or missing. The highest-listed policy records an abstention in those cases. Each checker run records its completion leaders before verification. The verified policy classifies its decision on that same sample as confirmed choice, changed choice, abstention resolved, still undecided, or unchanged without verification evidence. Separate fresh-profile runs still measure actual time to qBittorrent's first piece.

With `--output`, the workflow runner retains the per-run JSON list and writes an additional `.summary.json` file. The summary reports eligible searches, recommendations, returned add requests, abstentions and failures by reason, starts within the shared deadline per eligible search and per submission, late arrivals, check payload, and individual decision durations. A submission counts when the stopped add call returns, even if subsequent staging fails. Such a failure remains in the denominator. Earlier reports without eligibility fields are counted as unrecorded and omitted from these rates.

The December 2 repeat in `workflow-three-policies-2026-12-02.json` includes compare-only. For Big Buck Bunny both checker policies abstained with zero responding sampled peers and zero trial payload. For Debian compare-only abstained on tied completion evidence. In its separate run the verifier confirmed a 256 KiB piece from DVD-1, keeping its pre-verification choice, with a total decision time of 10.442 seconds. No policy produced a qBittorrent piece inside the common decision deadline in these cases. Pairwise outcomes preserve the abstentions and failures. Public full completion remains unmeasured.

The workflow runner records each arm's client version, selected network settings, start/end timestamps and verification budget. Case records retain acceptance criteria and catalog refresh observations. Catalog failures leave current provider counts unknown. Historical counts remain available in the snapshot for inspection.

Run `python -B live_smoke.py --peer-completion-fixture --output peer-completion.json` for a native completion check from a controlled loopback TCP seed. It creates two 64 KiB torrents, disables discovery, binds the owned client profile to loopback, and uses TCP with unencrypted fixture handshakes. The fixture validates those settings before starting. A generated seed serves the blocks and qBittorrent validates and completes both files. The peer server caps total payload at 256 KiB, including retries. The output records transfer and completion times plus served bytes. The fixture uses the existing reference observer and the temporary client is closed afterward.

The C review repeat is saved in `review-c-workflows-2026-12-02.json` and its `.summary.json`. Both provider refreshes returned HTTP 403, so the new case snapshots leave current seed counts unknown and highest-listed abstains. Across two same-session rounds, the checker verified 256 KiB from Debian netinst twice and resolved tied advertised evidence in each of its samples. Compare-only independently selected DVD-1 twice. All four native reference submissions yielded no verified first piece in their observation windows. Film samples had incomplete or empty coverage and produced no verified trial. A fresh-count baseline comparison is pending provider access. The local TCP fixture completed both 64 KiB payloads in about 6.2 seconds each, as recorded in `review-c-peer-completion-2026-12-02.json`.

The benchmark also reports an experimental ordering using coverage, the fraction of covered pieces advertised by only one peer, complete-copy reports and responding peers. Its decision is evaluated using the same two observations and independent qBittorrent reference results. This rule is available for evaluation through the benchmark. Field results on acceptable public alternatives are still required before adopting it in the companion.

The benchmark uses the companion's shared-worker comparison path and includes its per-candidate metrics. Its checking cost reports requested payload and observed payload separately. The two transfer trials share the same observations across policies. For designated small completion fixtures, the outcome is determined by full completion and the first-piece outcome is also retained. Policy transfer times reconstructed from those observations are estimates.

`observation_check_requested_bytes` and `observation_check_received_bytes` report the cost actually spent collecting both candidates' trial observations. Each policy summary separately reconstructs only the checks that policy would attempt. The listed-count baseline has no extra pre-download checking cost, even though the experiment observes its candidate's trial for comparison.

The reference test checks that its nominal rate and time budget can accommodate at least one full piece from each candidate. A pair that exceeds that budget is reported as reference unscorable, with the piece sizes and budget recorded.

## Magnet metadata recovery

Run `python -B live_smoke.py --metadata-case comparison.json` for a bounded metadata-only diagnostic in an isolated Windows qBittorrent profile. The case needs a candidates array of magnets. The diagnostic uses qBittorrent 5.2's fetchMetadata and saveMetadata API, validates the exported public v1 metadata against each magnet hash using Go, then checks peer availability. The temporary client closes when the test ends, including when a metadata request times out. It creates no file-content download in the transfer list.

The temporary metadata client is capped at eight concurrent peer connections per torrent and 24 overall. It closes before the Go availability checks start, so unresolved metadata jobs cannot continue alongside those checks.

Historically, validated torrent metadata was stored in `.metadata-cache` beside the helper executable before moving to the bounded `THC_CACHE_DIR` / `%LocalAppData%\torrent-healthchecker` layout described above. Cached data is checked again before use; corrupt or mismatched data falls back to ordinary metadata discovery. The default standalone discovery command uses its discovery-only behavior.

The selected Sixth Sense comparison is recorded in `sixth-sense-comparison.json`. It contains the visible listed counts, the initial inconclusive UI result, metadata diagnostics and repeated availability samples. Its magnets were reconstructed from complete info hashes displayed in the UI; tracker and name parameters from the original URLs were not exported. A responding complete-copy peer was observed in one sample for the 70-listed-seed result. Subsequent samples had zero responding TCP peers. That result uses 8 MiB pieces with a final piece larger than 4 MiB, so it has no eligible trial piece. The 132-listed-seed result has 2 MiB pieces. Independent transfer and ranking accuracy for this pair remain unmeasured.

In a later benchmark, both candidates had one peer advertising a full copy. The checker and experimental rule selected the 132-listed-seed result. Its trial requested 81,920 bytes and read 16,405 payload bytes before the 30-second deadline. The incomplete piece earned an inconclusive result. The other candidate had no eligible piece under the trial cap. The reference budget check marked the pair unscorable before adding reference downloads. This run supplies no transfer-confirmed winner.

The lawful public-film follow-up is recorded in `public-film-clean-pair.json`. Both 1080p Big Buck Bunny listings reported zero seeds. Metadata was available for one single-file listing. Its sample found one responding peer advertising no pieces, so the checker requested zero payload bytes. Neither candidate delivered a complete piece during the separate 40-second qBittorrent reference window. Equal listed counts and no completed pieces leave this case inconclusive. A previous listing with unsolicited JPG and TXT extras was excluded from further payload testing after inspecting its metadata.

The default ranking remains unchanged. The next accuracy milestone is a repeatable set of acceptable public alternatives with unequal provider estimates and independently observed transfers. Record failures and ties along with successes before choosing a new ranking rule. Shared-worker lifecycle tests also cover a comparison arriving during shutdown, so closing an old helper cannot clear a newly started helper's requests.

`public-debian-pair.json` records a successful matched public benchmark. The declared request accepts either the standard net installer or DVD-1 to install Debian 13.8 on an internet-connected amd64 PC. Official torrent hashes agree with the catalog detail pages. Listed estimates of 11 and 13 came from the same cached LinuxTracker listing, marked crawled four days before retrieval; direct catalog access was unavailable. The original catalog detail links and replacement official metadata links are retained explicitly. These are dated provider estimates, not a fresh scrape.

Both candidates verified a 256 KiB piece from their web seed. The checker and experimental rule chose netinst by stable input order because both peer-coverage samples were unknown. Highest listed seeds chose DVD-1. Independent qBittorrent first-piece times were 24.109 and 24.100 seconds under the same 32 KiB/s limit, within the polling resolution. Both selected results started; neither policy earned an accuracy win. The experiment spent 512 KiB collecting the two trial observations. Full public downloads were not measured. More cases with informative peer samples are still needed to evaluate the proposed redundancy rule.

A later repeat, retained in the same history, found one sampled complete copy for netinst and two for DVD-1. Both delivered a valid 256 KiB piece from a peer, in 3.866 and 3.123 seconds respectively after ranking. The current rule, experimental rule and retained listed-count baseline all chose DVD-1. Neither independent qBittorrent reference completed a piece within 40 seconds in that repeat. Failures are retained alongside the earlier successful starts.

`public-film-720p-don-pair.json` records a first-piece selection success on two accepted 720p Big Buck Bunny releases. Matching metadata for both contained one MKV file with no ancillary payloads. The original provider estimates, captured November 30, listed one seed for NhaNc3 and zero for DON. The checker found no advertised pieces in the former sample and 29 of 740 in the latter. Both ranking rules chose DON, verified a 512 KiB piece from a peer, and its independent qBittorrent reference produced a piece in 28.448 seconds. The higher-listed alternative produced none within 40 seconds. One such result establishes a first-piece success in that run, not a general accuracy advantage. The low advertised coverage also leaves completion uncertain. Resolution and film identity were accepted from release descriptions and metadata names, not independently decoded from video payload. No evidence yet favors replacing the default rule with the experimental redundancy ordering.

## Comparison timing

Provider preparation and peer sampling overlap. Up to three sources are prepared and three distinct torrents sampled concurrently, with at most eight sampled peers per torrent. A ready result can appear while a slow provider is still preparing. Equal hashes share one discovery. A later matching torrent file can validate piece maps already received, including negotiated complete-copy and empty-copy messages. Duplicate sources remain available in Inspect files and saved observations. Results appear as checks finish, with a provisional ranking and a checked count. Ties follow the original selection order. Verification becomes available after the final comparison.

Within each metadata-backed check, peer discovery and handshakes overlap. A controlled timing fixture with 300 ms of lookup time and a 200 ms peer check took approximately 301 ms with overlap and 502 ms sequentially. If the only peer arrives at the end of discovery, it still gets its full check window. This change mainly benefits early arrivals and leaves the maximum lookup-plus-check duration in place. Run `go test -v ./internal/peercheck -run TestStreaming` to reproduce the scheduling and late-arrival checks.

Metadata retrieval for uncached magnets also overlaps discovery. Each of up to eight distinct public endpoints gets a four-second metadata deadline from arrival. The first hash-validated response cancels other metadata requests, and those requests finish closing before availability sampling starts. This preserves the per-candidate connection cap. A controlled fixture with 300 ms of discovery and 200 ms of metadata latency took 501 ms sequentially and 301 ms with overlap, about a 40% reduction for those two phases. Run `go test -v ./internal/peercheck -run TestMetadata` to reproduce the overlap, connection cap and cleanup checks. Public-network gains remain unmeasured.

The status line reports when the first result appeared and when the comparison finished. The current window retains detailed timings in its `metrics` field, including peer responses, unknown coverage, errors and verification outcomes. Time to the first verified piece combines ranking and verification durations and excludes time spent deciding when to click Verify best match. A helper that produces no sample within 20 seconds is terminated and shown as a failed check.

The UI total uses the final visible ranking time, including its polling and rendering delay, plus the verification display time. `ui_timing.py --count 1 --output ui-one.json` opens a controlled GUI fixture; use count 5 for the larger selection. Check the rows, Compare selected, then Verify best match. Every observation and delay in this fixture is simulated, including verification. It validates measurement and UI scheduling only and supplies no transfer-integrity or public-network accuracy evidence. The December 1 captures are retained in `ui-one-2026-12-01.json` and `ui-five-2026-12-01.json`. First results appeared at 364 and 485 ms, final rankings at 364 and 733 ms, and simulated verification totals at 609 and 975 ms, respectively.

For actual public-network UI timing, run `python -B live_smoke.py --ui-timing-case live-ui-one-case.json --output live-ui-one.json`, or use `live-ui-five-case.json` for five candidates. This opens the real companion against an isolated authenticated client. Check the rows, Compare selected, then Verify best match. Closing the window closes the worker and temporary client. These live measurements retain all observed reports and trials and are separate from simulated fixtures and comparative accuracy benchmarks. Some listed candidates may still lack metadata or reachable peers.

The live December 1 captures are retained in `live-ui-one-2026-12-01.json` and `live-ui-five-2026-12-01.json`. With one candidate, first and final visible results appeared at 9.605 and 9.606 seconds, with a verified piece at a combined 15.903 seconds excluding the wait before clicking Verify. With five candidates, first visible results appeared at 6.792 seconds and the final ranking at 21.729 seconds. Its two trials were inconclusive, so the first verified time remains null. The leading peer closed before requesting payload, and the runner-up advertised no eligible piece. These sequential live runs reflect changing swarm conditions and are not a controlled comparison between candidate counts.

Run `python -B comparison_timing.py` for a reproducible scheduler measurement using simulated 50 ms metadata preparation and 300 ms peer checks. On the development machine, five sequential checks took 1.79 seconds and three concurrent checks took 0.71 seconds. The first sample was available at 0.56 seconds and 0.40 seconds respectively. One candidate took approximately 0.36 seconds with either worker limit. These measurements exercise scheduling with identical observations. They do not measure public network speed or ranking accuracy.

For live timing, save an array of one to five original public search rows and run `python -B comparison_timing.py --candidates candidates.json`. Each row needs the original `fileUrl` and name. The runner samples the first candidate and the full selection with one and three workers, closes every helper, and prints JSON measurements. It requests zero file payload. Runs occur sequentially, so swarm changes can affect the comparison. The independent qBittorrent reference tests below measure actual download outcomes.

Run `python -B live_smoke.py --warm-check` to compare two fresh Debian samples using one retained routing table in an isolated Windows client profile. On one live run the initial comparison took 8.23 seconds and the next took 6.16 seconds, with nine routing nodes retained. Both returned 64 addresses, and zero of the eight sampled TCP peers responded. The run requested zero file payload. It establishes routing reuse and a timing improvement in that run. It leaves the cause of the TCP failures and the gain across other swarms unmeasured.



## Compare live discovery with qBittorrent

For a payload-free connectivity diagnostic, run `python -B live_smoke.py --network-diagnostic --output network-diagnostic.json`. It requires the cached official Debian 13.8 amd64 netinst metadata used by the retained benchmark. Both the metadata identity and the supported network preferences are checked. The runner starts an isolated qBittorrent metadata-only request, polls the documented `transfer/info` DHT node count and connection status, and performs repeated checker lookups using one retained routing table. It adds no content download and requests zero payload. The temporary client and worker close when it finishes.

The default diagnostic window is 30 seconds. Add `--diagnostic-seconds 90` to allow more bootstrap time. The checker retains its normal eight-second discovery and eight-peer check limits for each lookup. A final pending check may finish after the observation window. Missing observations remain unknown; zero node counts or a firewalled status alone do not identify the cause of a connectivity problem.

`network-diagnostic-2026-12-01.json` records the first 30-second run. All three checker lookups received zero DHT replies, and the isolated installed client reported zero DHT nodes throughout. It changed from disconnected to firewalled status. This limits what those public samples can say about peer availability. The actual pinned DHT library separately passed a controlled UDP round trip through full traversal completion, sending a read-only query for the correct info hash and no `announce_peer` despite receiving a token. Reproduce it with `go test -v ./internal/discovery -run TestLibraryUDPDiscoveryDoesNotAnnounce`.

The subsequent `network-diagnostic-90s-2026-12-01.json` run received DHT replies and advertised piece maps in its first checker sample. qBittorrent reported a nonzero DHT node count at 2.53 seconds and reached 77 nodes while still reporting firewalled status. No network switch or settings change was made. This establishes recovery in that run; it does not establish why the earlier lookups failed or that a longer window caused recovery.

Run `python -B live_smoke.py --paired` on Windows after building the helper. The diagnostic uses a fresh temporary qBittorrent profile with default routing and the official Debian netinst provider. It matches the info hash, then starts the checker and a reference download together. The helper uses its standard peer sample and one-piece limits. qBittorrent may announce to trackers and use web seeds. Its reference download is limited to 32 KiB/s and stopped at the first observed complete piece or after a 40-second observation window. The temporary profile and downloaded bytes are cleaned up on exit.

The JSON output includes DHT endpoints, the checker trial, peak observed connections, time to the first observed complete piece, and connection types with downloaded bytes. Tracker counts are reports. Listed web-seed URLs alone do not establish which source delivered the piece. Timings include polling delay. This diagnostic compares two discovery paths for the same torrent. It does not measure which torrent ranks best.

The December 1 diagnostic is retained in `validation-2026-12-01.json`. The Debian sample found zero DHT endpoints, while the checker verified 262,144 bytes from a web seed. qBittorrent also reported data from its Web connection type and reached its first piece at 24.15 seconds under its 32 KiB/s reference limit. Its observed µTP connection delivered no recorded bytes. These different transfer limits do not support a speed comparison between clients. The run supports retaining web-seed fallback without turning its success into a peer-coverage claim.



### Independent download outcomes

Run `python -B live_smoke.py --field-pair pair.json` on Windows for two selected public listings. The JSON object takes a `candidates` array with two original search rows containing `fileName`, `fileUrl` and the observed numeric `nbSeeders`. Confirm that both downloads satisfy the same request before running. A negative listed count leaves the baseline unscorable. Distinct names or hashes alone do not establish equivalent contents.

The runner records both recommendations, then starts both matching torrents in a fresh qBittorrent profile. Each gets a separate empty download folder, a 32 KiB/s rate limit and a shared 40-second observation window. Each download stops at the first observed complete piece. Add `"small_completion_fixture": true` to observe full completion for designated fixtures up to 1 MiB each. First-piece times are measured from reference start and include polling delay. Verification costs and reference-download outcomes are reported separately. Equal listed counts have no unique baseline winner.

Run `python -B live_smoke.py --reference-fixture` to exercise both paths on the same generated 64 KiB file packaged with two different piece sizes. The catalog candidates screened for the November batch are recorded in `field-screening.json`; their provider estimates and matching file contents could not be verified.

Add `--reference-count 1` or `--reference-count 5` to measure those candidate counts in separate temporary profiles. In one run the single candidate completed in 3.09 seconds. With five equivalent candidates, first pieces appeared between 2.87 and 7.59 seconds and all five completed between 4.48 and 7.59 seconds. These controlled outcomes validate measurement and cleanup across the supported selection range.

Use `--output result.json` with `--reference-fixture` or `--paired` to retain diagnostic output. New December 1 reference fixtures are saved in `reference-one-2026-12-01.json` and `reference-five-2026-12-01.json`. The single 64 KiB fixture completed in 4.439 seconds; all five equivalent fixtures completed between 4.421 and 9.004 seconds. These are local generated-content outcomes observed through the real installed client, separate from the simulated GUI timings.
