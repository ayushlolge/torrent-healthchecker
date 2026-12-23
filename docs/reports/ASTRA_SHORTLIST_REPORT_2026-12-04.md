# Saved shortlists and independent candidate observations

December 4, 2026. The shortlist milestone is implemented and verified against the real companion widgets and qBittorrent 5.2.0. Fresh evidence is in pilot-2026-12-04-run1.

## User workflow

Check two to five acceptable search results and click Save shortlist. The JSON file preserves original links, names, provider counts, query and observations. Open shortlist restores the releases and checks their selection boxes. Historical transfer and coverage labels explicitly say Previous check and show the observation age. Listed seed estimates also show their provider observation age when the timestamp is available. Saved reports never recreate a live verification session. Recheck alternatives compares every saved release through the existing comparison and network checks. It preserves alternatives even after results merge by hash or the user selects only one row to add.

Adding a release stopped records its name, source link, checked hash when available and add time. Reopening displays the chosen name. A declined add preserves the earlier choice. Fresh observations and choices update the opened file automatically. Writes use a complete temporary file followed by replacement, preserving the previous file if replacement fails. The user selects the local file location. Search history and credentials are outside the shortlist.

The existing Save comparison export remains available for benchmarks. Save shortlist and Open shortlist use a versioned format. Closing the companion and opening the file later restores the workflow without another search.

Changed production files are companion.py, benchmark.py and live_smoke.py. README.md documents the user actions and the diagnostic flag. test_shortlist.py adds four regression methods.

## Benchmark behavior

The optional --candidate-followups flag checkpoints all three strategy decisions before probing either original candidate. It records decisions_frozen_at and then observes each candidate independently in a fresh owned client profile. The existing session-index rotation reverses candidate order on alternating sessions. Each native trial uses the configured per-torrent rate, warm-up and a 40-second native-start observation window. It retains bytes, connection observations, piece states, identity and outcome.

Actual strategy scores still use time from the user's decision, including checking and staging. The follow-up has a separate clock because its purpose is to discover working alternatives encountered after a decision. Swarm conditions can change between those observations. The .followups.json output counts fully observed abstentions, incomplete observations and abstentions with at least one later native verified piece. It also counts evaluable recommendations where only the alternative worked in the later probes. Helper verification and partial native bytes cannot supply a native piece success.

Each follow-up source is identified again before staging and compared with its expected hash. Failed observations remain inconclusive. A successful submission still requires the existing empty-profile checks and stopped staging. The temporary client shuts down on exit.

Helper verification retains its existing explicit request, two-candidate maximum, 4 MiB per piece, 30 seconds per candidate and 8 MiB total requested payload. Native benchmark downloads have their own time and rate controls and can receive more than that helper-trial budget.

## Verification

The full Python suite passed 52 methods in 6.492 seconds reported by unittest. The final log is python-tests.log. The new tests exercise actual Tk widgets through save, reopen, fresh comparison, choice persistence, rejected add and another reopen. Worker responses and the client add are controlled in that regression so its outcome is deterministic.

A disk failure regression verifies that a failed replacement preserves the previous file and removes the temporary file. A runner regression verifies that all three decisions are persisted before the first follow-up, and that both candidate identities reach their own native observation.

The scoring fixture includes only-first-starts, only-second-starts, both-start, neither-starts and an incomplete observation. It yields four fully observed abstentions, three with a later working candidate, and one incomplete pair. The recommendation variant yields four evaluable choices, two chosen successes and one alternative-only success. A started outcome missing its native piece timestamp is excluded. Partial byte counts and helper-only verification in unsuccessful records never create a native success.

shortlist_live.py then exercises the real companion against a temporary qBittorrent 5.2.0 profile. It saves and reopens the fresh pair, runs an actual payload-free recheck, adds one choice stopped and reopens again. shortlist-live.json records two retained candidates, the chosen CLASSiCALHD hash, historical labels, state stoppedDL and zero native downloaded bytes. All assertions passed. This live check used zero warm-up and is a UI workflow observation, separate from the controlled benchmark conditions.

No Go implementation changed. The existing helper fingerprint is recorded alongside final Python sources in source-sha256.json.

## Fresh lawful session

declaration.json was saved before search. The primary query was Sintel 720p, with Big Buck Bunny as fallback. Acceptance required the full conventional 2D film in 720p, common containers, and exclusion of trailers, 3D and soundtracks. The first two distinct locally identified public v1 rows were selected before peer sampling.

The real search returned 13 Sintel rows on December 4. It selected CLASSiCALHD with five listed seeds and MitZep with zero. These repeat the earlier Sintel hash pair with fresh provider observations. Neither candidate had cached metadata before the workflow. Names establish the source's advertised format. Video content was outside this check.

Session index two ran checker, highest listed, compare-only. Candidate order was CLASSiCALHD then MitZep. Each of the five profiles used ten seconds of warm-up and a 1,048,576-byte-per-second per-torrent download limit. The three strategy decisions were frozen before either later candidate probe began. Network settings and timestamps are recorded per profile.

| Strategy | Decision seconds | Result | Checking bytes requested |
| --- | --- | --- | --- |
| Compare plus verification | 13.593 | Abstained, no clear winner | 0 |
| Highest listed | 0.000 | Submitted CLASSiCALHD, zero payload, window elapsed | 0 |
| Compare-only | 12.092 | Abstained, no clear winner | 0 |

| Independent later candidate | Observation | Native verified piece |
| --- | --- | --- |
| CLASSiCALHD | Window elapsed, zero downloaded bytes | None |
| MitZep | Window elapsed, zero downloaded bytes | None |

For each checker policy, this supplies one fully observed abstention, zero later working alternatives and zero incomplete follow-up pairs. The listed policy supplies one evaluable recommendation, zero later chosen successes and zero alternative-only successes. These are observations of one pair during one later period.

There are now three eligible search sessions across two distinct hash pairs and two actual observation days, December 2 and December 4. All three strategies have zero native piece successes in these search sessions. The first two sessions had no follow-up probes, so they contribute no evidence to the new missed-alternative denominator. Combined strategy counts are in combined.summary.json. Results from the separate fixed-hash Debian experiment remain in their original report.

summary-audit.json verifies the new session order, distinct identities, freeze-before-follow-up timestamps, measured byte totals, completed follow-up denominator and zero successes. Original pilot files were preserved. The new follow-up summary was regenerated from raw records after the final scoring guards were added. Those guards affect aggregation, and the live network observation paths retained the same behavior.

Exact commands were

~~~powershell
python -B -m unittest discover
python -B pilot-2026-12-04-run1/capture_search.py
python -B live_smoke.py --workflow-pair pilot-2026-12-04-run1/case.json --rounds 1 --session-index 2 --workflow-rate 1048576 --workflow-warmup 10 --candidate-followups --output pilot-2026-12-04-run1/results.json
python -B pilot-2026-12-04-run1/shortlist_live.py
~~~

## Next decision for Astra

The saved shortlist is usable now. The new benchmark closes the specific measurement gap for this session, and both later attempts received no payload. This observation supports an inconclusive answer for this pair during the tested period. It supplies no measured ranking advantage or broad accuracy estimate.

The next session index is three. Continue toward the ten-search, three-day exploratory pilot with fresh counts and predeclared acceptable alternatives, including healthy-looking results as encountered. Then use missing metadata, missed responding peers and decision delay to choose the next improvement. A standalone installer and first-time-user usability study remain later product milestones.
