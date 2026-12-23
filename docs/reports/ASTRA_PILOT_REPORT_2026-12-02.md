# Sol’s first ranking pilot report

December 2, 2026. The fresh search was captured at approximately 21:30 IST. Raw evidence and capture code are in pilot-day1-run1.

## Result for review

One fresh search completed all three strategies under the predeclared condition. The listed strategy submitted a download and observed no verified piece within its window. Both checker strategies abstained. All strategies produced zero native starts within the common deadline. Total checking payload was zero.

This supplies one eligible search with an available listed-seed baseline. There are zero pairs with two submitted downloads and complete observations, because both checker strategies abstained. The paired summary preserves that reason. No ranking advantage is inferred from this session.

## Changes

field_reference.py now probes torrent-info and peer-list independently. A failed torrent-info query permits the peer query to proceed. downloaded_bytes starts as null and becomes a number only after a valid counter arrives. A connection with no observed byte counter produces “peer connected; byte count unknown.” Genuine zero retains the existing zero-byte message. A previous positive payload observation still establishes partial transfer if later information becomes unavailable or counters reset.

The final code records optional connection and byte offsets after a successful probe response. The pilot process had already imported the observer before this final timestamp-placement adjustment. Its optional offsets use poll-entry time. Its first-native-piece clock, deadline, byte-counter semantics, observations and strategy scoring use the same logic as the final code. Interpret optional probe timestamps at their sampling precision.

benchmark.py adds paired summaries for compare-only and verification against highest listed. Each of the four outcome cells contains totals split by same or different chosen hash. Missing arms, abstentions, failed observations and incompatible deadlines retain separate reasons. Both-started pairs retain signed time differences, timing outcomes and distribution statistics. Per-policy decision time and requested-byte statistics contain count, median, minimum and maximum. Existing per-search and submission denominators remain available.

The deterministic scoring fixture is hand-counted before aggregation. It has five scoreable pairs, including two checker-only starts (one same hash), one listed-only, one both-started and one neither-started. Two other comparisons are excluded for baseline abstention and incomplete observation. The both-started difference is minus one second. A helper-only verified trial in the neither-started cell produces no native success. The 39-second and 41-second fixture arrivals exercise the common 40-second boundary.

Changed product files are field_reference.py and benchmark.py. Regression changes are in test_reference_telemetry.py and test_benchmark.py.

## Fresh search capture

The user’s main Web UI on port 8080 refused the initial connection. The capture harness reused live_smoke’s temporary profile, copied five existing installed provider scripts into that profile and queried qBittorrent’s actual search API. The source providers were Pirate Bay, ThePirateBay, SolidTorrents, TorrentsCSV and LimeTorrents, alongside the bundled Debian provider. Jackett configuration was outside the capture. Original user profiles and downloads were preserved.

The Big Buck Bunny 720p query returned ten rows. The predetermined criterion was the full conventional 2D film in 720p, with common video containers accepted and trailers and soundtracks excluded. The harness retained the first two matching rows with distinct locally identified hashes, before peer sampling. Selected rows came from the piratebay provider.

| Selected row | Listed seeds | Listed peers | Hash |
| --- | --- | --- | --- |
| Big Buck Bunny (2008) BRRip 720p x264 -MitZep | 0 | 0 | 54dec3e7b1169fad5587d5a9e30fafa92097eab7 |
| Big Buck Bunny (2008) 720p Bluray nHD x264-NhaNc3 | 1 | 0 | a9df29de659e590a8ad3cb084407be38ec2ce4f2 |

These are contemporaneous provider estimates as returned by qBittorrent. Acceptance of release and format came from the displayed names. No video payload was decoded to establish those content attributes. The MitZep manifest remained unavailable in the comparison. NhaNc3 metadata described one MKV file.

The capture instantiated the real companion Window with a withdrawn Tk root and invoked its Save comparison method. The save dialog destination was supplied by the harness. case.json therefore uses the existing export path and preserves names, links, counts, providers, timestamps and expected identities in observations.

NhaNc3 already had 17,287 bytes of validated metadata in the local cache. MitZep had no cached metadata. The cache state is recorded in cache-state.json. The helper and capture path have no cache writer, so the subsequent filesystem inspection reflects the state available to these runs.

## Execution

The three-strategy command was

```powershell
python -B live_smoke.py --workflow-pair pilot-day1-run1/case.json --rounds 1 --workflow-rate 1048576 --workflow-warmup 10 --output pilot-day1-run1/results.json
```

Policy order was highest listed, compare-only, then checker. Candidate order was MitZep then NhaNc3. Each strategy had a fresh qBittorrent 5.2.0 profile with ten seconds of warm-up. The rate cap was 1,048,576 bytes per second and the decision deadline was 40 seconds. Effective network settings and timestamps are retained for each arm. The observation can also retain a first piece arriving later than the decision deadline.

| Strategy | Choice or reason | Decision seconds | Checking bytes requested | Native first piece from decision |
| --- | --- | --- | --- | --- |
| Highest listed | NhaNc3, displayed seeds 1 versus 0 | 0.000 | 0 | None observed within its window |
| Compare-only | Abstained, no clear winner | 10.421 | 0 | No submission |
| Compare plus verification | Abstained, no clear winner | 14.957 | 0 | No submission |

The listed arm reached a native start offset of 0.028 seconds. It observed peer connections, but its valid native byte samples all reported zero. The last piece-state list was empty. Its outcome was window elapsed.

Compare-only sampled eight NhaNc3 endpoints. Three answered and supplied maps advertising zero covered pieces. MitZep discovery returned no endpoints and lacked metadata. The verified strategy’s independent sample had one answering NhaNc3 peer with zero covered pieces. MitZep had no answering sampled peers and no metadata. Its eligible NhaNc3 trial ended immediately because no sampled peer advertised an eligible piece. Requested and received checking bytes both stayed zero.

The extra checker time supplied an abstention and no working alternative in this search. The result is retained in success-per-eligible-search counts. It belongs in the pilot’s inconclusive selection evidence.

## Validation and files

- Both observer methods passed, covering independent probe failures, unknown counters, genuine zero, partial transfer and verified-piece cleanup.
- All fourteen benchmark methods passed, including the hand-counted paired outcomes.
- The final ordinary Python suite passed all 46 methods in 1.964 seconds.
- summary-audit.json records a hand audit of the real pilot. It agrees with the generated summary on one eligible search per policy, one baseline submission, zero checker submissions, zero starts and zero check bytes.
- source-sha256.json fingerprints the final root Python sources and existing helper. Go production source was outside this change.

checks.json and the test logs retain commands and exit statuses. search-attempts.json contains the original returned rows. plugins.json and capture-outcome.json record provider inventory, client and capture settings. case.json is the selected snapshot. results.json contains all arms, and results.summary.json contains the denominators, exclusions and paired cells. capture_search.py reproduces the capture mechanism, although a fresh capture naturally obtains a new observation period.

## Next work for Astra

Review the scoring and missing-data contracts, then use another fresh search session on a later observation period. Carry candidate and policy rotation forward when restarting the runner. Continue toward the proposed ten-search, three-day pilot while tracking distinct hash pairs. Preserve fresh source counts, abstentions and missing metadata. This first session has a usable catalog baseline and zero submitted checker comparisons, so further eligible searches are needed to evaluate improved torrent selection.
