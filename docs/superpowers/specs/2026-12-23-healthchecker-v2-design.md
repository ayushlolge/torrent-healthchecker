# Torrent HealthChecker v2 — Design Specification

Date: 2026-12-23  
Status: Approved (2026-12-23)  
Selected Approach: **Approach 2 — Stabilize + Targeted Read-Only Engine Upgrades**

---

## 1. Intent & Why

The initial build of Torrent HealthChecker established strong safety habits (non-announcing DHT, info-hash verification, strict `unknown` vs `0` semantics, atomic writes, fuzzing) and verified unit suites (Go + 52 Python tests). However, the full-project audit exposed two major gaps:

1. **Correctness & trust gaps:** 4 critical Python/IPC bugs (stale `previous_observation` masking rechecks and clobbering saved shortlists, stale `WorkerTrial.terminate()` killing restarted workers, unbounded `proc.communicate()` on the Tkinter main thread), 3 critical Go/security/protocol gaps (unbounded `.torrent` load & bencode nesting-depth DoS, BEP 6/9 peer-interop bugs, inconsistent IP/SSRF filtering & HTTPS→HTTP redirect downgrade), an O(n²) tracker dedup & cap bug in `merge.go`, an orphaned stale `plugin/healthchecker.exe` binary, and zero git commit history.
2. **Speed & decisiveness gaps:** Cold DHT-only lookups with an 8-peer cap, lockstep BEP 9 metadata fetching, rarest-piece-first single-shot verification, and ignored trackers produced **0/11 on-time native piece starts** across workflow benchmarks and **3/3 abstentions** (median 12.1–13.6 s) on the only fresh-search pilot.

This design makes the existing tool **solid, secure, clean, and maintainable** (Phase 1) and then **faster and more decisive while remaining strictly read-only and non-announcing** (Phase 2).

---

## 2. Goals, Non-Goals & Anti-Goals

### Goals
- **Repo baseline & hygiene:** Establish a clean git baseline, ignore all compiled `healthchecker.exe` binaries, delete stale `plugin/healthchecker.exe`, and organize root clutter without breaking imports or tests.
- **Zero critical bugs in Go & Python:** Fix every critical and high-impact bug surfaced by the audit with regression tests that fail before the fix and pass after.
- **Unified safety boundary:** Single `internal/netutil` public-unicast validator used identically by DHT peer filtering, peer TCP dialers, web-seed dialer/redirects, and tracker scrape.
- **Unified worker protocol:** Route all Python→Go session operations through `CheckerWorker` (one versioned JSON-lines worker protocol) and remove duplicate legacy `Popen` session code.
- **Headless modular Python architecture:** Split `companion.py` into clean non-UI modules (`qbt_client.py`, `ranking.py`, `shortlist.py`, `worker_client.py`) plus a thin Tkinter `ui.py`, preserving `companion.py` as a clean entrypoint and compatibility re-export shim for existing scripts.
- **Faster, more decisive read-only engine:**
  - Persistent DHT routing cache (`os.UserCacheDir()`) for warm lookups.
  - Read-only tracker scrapes (BEP 15 UDP + HTTP `/scrape`) for trackers already listed in the magnet/`.torrent`, reported distinctly from peer-observed coverage and verified transfers.
  - Pipelined BEP 9 metadata fetch (4 pieces in flight) and fixed BEP 6/9 interop.
  - Larger bounded public peer pool (**up to 24 distinct public peers**, concurrency 8, 3 s per-dial timeout) and smarter piece selection (**complete-copy peers preferred** before rarest-only, with clean pre-payload fallback).
  - Bounded, symlink-safe metadata cache under `os.UserCacheDir()`.

### Non-Goals
- Full rewrite onto `anacrolix/torrent`'s internal downloader/scheduler.
- Adding a Go µTP transport stack in this cycle (deferred until warm DHT + 24-peer pool + tracker scrape are measured).
- Replacing Tkinter with a local web UI in this cycle (focus on targeted Tkinter UX fixes: vertical scrollbar, Enter-to-search, busy state, cancel button, scrollable file viewer).
- Distributing a signed Windows installer / PyInstaller bundle in this cycle.
- Solving provider-side HTTP 403 scraping blocks.

### Anti-Goals (Failure Even If It Technically Works)
- **Never send `announce_peer` on DHT or `announce` on trackers** during pre-download checking.
- **Never silently turn `unknown` into `0`** or blend tracker-reported counts into peer-observed piece coverage.
- **Never weaken payload caps** (4 MiB per trial piece, max 2 verification attempts = 8 MiB per comparison).
- **Never weaken qBittorrent's `check_network()` pre-flight guard** (proxy, interface binding, I2P, DHT disabled, required encryption, µTP-only).
- **Never run destructive/irreversible git operations** or discard existing validation artifacts/data — relocate cleanly to `experiments/` and `docs/`.

---

## 3. Constraints
- **Offline-safe Go build & tests:** Sandbox has no network access. All Go changes must compile and pass `go test ./...` using only the existing Go module cache (`anacrolix/dht/v2 v2.24.0`, `anacrolix/torrent v1.48.1-0.20230103142631-c20f73d53e9f`). Upgrading `go.mod` versions online is documented as a separate follow-up step, not a blocker.
- **Zero external Python dependencies:** Python runtime stays stdlib-only (Python 3.9+).
- **Windows-first, portable paths:** Must work cleanly on Windows 10/11 (PowerShell, `CREATE_NO_WINDOW`, `os.UserCacheDir()` → `%LocalAppData%\torrent-healthchecker`), without breaking Linux/macOS path handling.
- **Single-piece & comparison budgets unchanged:** Max 5 selected candidates, max 2 verification attempts per comparison, max 4 MiB / 30 s per verification trial.
- **Backward compatibility for existing scripts:** Keep `companion.py` exporting `Client`, `EXE`, `METADATA_CACHE`, `ROOT`, `NoRedirect`, `add_result`, `close`, `compare_candidates`, `completion_leaders`, `open_session` (thin wrapper or deprecated alias), `prepare_candidate`, `rank`, `trial_candidates`, `verify_best` — OR update the 8 scripts in the same refactor and keep `companion.py` clean. (Decision below: **update internal imports cleanly AND keep minimal shim in `companion.py` for `python companion.py` entrypoint** so zero scripts break.)

---

## 4. Approaches Considered

| Approach | Summary | Trade-offs | Verdict |
| --- | --- | --- | --- |
| **1. Patch in place** | Fix critical Go/Python bugs, git baseline, remove stale binary. | Fast & safe, but leaves DHT cold-start, 8-peer cap, lockstep BEP 9, and ignored trackers intact — tool stays slow and inconclusive. | Rejected |
| **2. Stabilize + targeted read-only upgrades** | Phase 1: hygiene, critical bug/security fixes, module split, unified worker protocol. Phase 2: warm DHT cache, read-only tracker scrape, pipelined BEP 9, 24-peer pool, complete-peer-first verify. | Preserves zero-dep Python + Go architecture and strict non-announcing/byte-capped auditability while addressing every measured bottleneck. Defers µTP until warm metrics justify it. | **Selected** |
| **3. Full rewrite onto `anacrolix/torrent` + web UI** | Replace hand-rolled peer wire stack with full client and swap Tkinter for loopback HTTP UI. | Gains µTP & slick UI, but vastly increases complexity and weakens auditability of read-only/non-announcing/byte-cap invariants. | Deferred |

---

## 5. Architecture & Detailed Design

### 5.1 Phase 1 — Repo Hygiene, Baseline & Structure

1. **Git baseline:**
   - Update `.gitignore` to ignore `**/healthchecker.exe`, `**/healthchecker`, `*.test`, `/.go-cache/`, `/.toolchains/`, `/.metadata-cache/`, `__pycache__/`, `.pytest_cache/`.
   - Remove orphaned stale `plugin/healthchecker.exe` (built 2026-11-29, 3.1 MB behind root binary, unreferenced anywhere).
   - Organize root directory cleanly (preserving all historical data — zero deletion of reports/results):
     - Production Go: `cmd/healthchecker/`, `internal/` (plus new `internal/netutil/`, `internal/bencodeguard/`, `internal/scrape/`).
     - Production Python: `companion.py` (thin launcher + re-export shim), `thc/` package (`__init__.py`, `qbt_client.py`, `ranking.py`, `shortlist.py`, `worker_client.py`, `ui.py`), `plugin/healthchecker.py`.
     - Tests: `tests/` (existing `test_*.py` moved intact + new regression tests).
     - Benchmark/diagnostic scripts: `scripts/` (`benchmark.py`, `live_smoke.py`, `field_reference.py`, `metadata_probe.py`, `paired_check.py`, `comparison_timing.py`, `ui_timing.py`, `network_diagnostic.py`, `reference_fixture.py`, `peer_reference_fixture.py`).
     - Reports & handoff docs: `docs/reports/` (`ASTRA_*.md`, `SOL_HANDOFF.md`), `docs/superpowers/specs/`.
     - Historical JSON/JSONL & run folders: `experiments/` (`*.json`, `go-tests-2026-12-01.jsonl`, `pilot-*`, `validation-*`).
   - Rebuild root `healthchecker.exe` (ignored by git) after Go edits and create clean, atomic git commits per logical milestone (NOT one giant unreviewable commit).

> **Builder's note:** `companion.py` remains at repo root as `python companion.py` so `README.md`'s launch command stays unchanged. `scripts/` scripts add repo root to `sys.path` or run via `python -m scripts.<name>`? **Decision:** Use a tiny `ROOT = Path(__file__).resolve().parent.parent` + `sys.path` insert at top of CLI scripts in `scripts/` (same pattern Python stdlib scripts use) so `python -B scripts/benchmark.py ...` works directly on Windows without needing `pip install -e .`.

2. **Cache directory helper (`internal/cacheutil` or shared helper in `cmd/healthchecker/cache.go`):**
   - Resolve cache dir in priority order: `THC_CACHE_DIR` env var (for isolated tests/portable runs) → `os.UserCacheDir()/torrent-healthchecker` → fallback beside executable only if `UserCacheDir()` errors.
   - Subdirectories: `metadata/` (`.torrent` cache), `dht/` (`nodes.json` routing table cache).
   - Provide `EnsureDir()`, atomic temp-file write + rename, `Lstat` + symlink rejection + `io.LimitReader(f, maxBytes+1)` bounded reads.
   - Metadata cache eviction: TTL **30 days**, max **200 files / 64 MiB** total (evict oldest mtime lazily on write).
   - **Who writes `metadata/`:** Both the Go engine (when BEP 9 peer metadata passes SHA-1 + `bencodeguard` + `PublicInfo` validation, saving a **minimal `info`-only `.torrent`** with zero magnet-supplied trackers/web seeds persisted) and `metadata_probe.py` write via the same atomic, symlink-safe helper and lazy eviction rules. Persisting only the `info` dict ensures cached files remain pure content-addressed identity caches and never pollute future scrapes or source merges.
   - Python side mirrors the same `THC_CACHE_DIR` / `%LocalAppData%\torrent-healthchecker` resolution.

---

### 5.2 Phase 1 — Go Security & Correctness Fixes

#### A. Unified Public IP Guard (`internal/netutil`)
New tiny package with zero external deps:
- `IsPublicUnicast(addr netip.Addr) bool`:
  1. Reject `!addr.IsValid()`.
  2. `addr = addr.Unmap()`.
  3. Reject `!addr.IsGlobalUnicast()`, `addr.IsPrivate()`, `addr.IsLoopback()`, `addr.IsLinkLocalUnicast()`, `addr.IsLinkLocalMulticast()`, `addr.IsMulticast()`, `addr.IsUnspecified()`.
  4. Reject special/transition/non-public prefixes:
     - IPv4: `100.64.0.0/10` (CGNAT), `192.0.0.0/24` (IETF protocol), `192.0.2.0/24` (TEST-NET-1), `198.18.0.0/15` (benchmarking), `198.51.100.0/24` (TEST-NET-2), `203.0.113.0/24` (TEST-NET-3), `240.0.0.0/4` (reserved).
     - IPv6: require `2000::/3`; reject `2001::/32` (Teredo), `2001:2::/48` (benchmarking), `2001:db8::/32` (documentation), `2002::/16` (6to4), `64:ff9b::/96` (NAT64, already outside `2000::/3`).
- `CanonicalAddrPort(addr netip.Addr, port int) (string, bool)`: unmaps IPv4-mapped IPv6 and rejects port outside `1..65535`. Returns canonical `netip.AddrPort.String()` for deduplication across DHT, peercheck, metadata, and scrape.
- Unit tests cover IPv4, IPv6, IPv4-mapped IPv6 (`::ffff:1.2.3.4`), NAT64, 6to4, Teredo, CGNAT, loopback, private, link-local, TEST-NET, and valid global addresses.
- **Note for existing tests:** Check whether any existing Go tests use `192.0.2.x` or `198.51.100.x` expecting `publicPeer` to return `true`; if so, replace those test fixtures with a real global-unicast dummy address (`1.1.1.1`/`8.8.8.8` with mocked dialer, NEVER dialed over the network) or inject a test-only validator hook cleanly — do **not** weaken `IsPublicUnicast` in production code.

#### B. Bounded Bencode Validator (`internal/bencodeguard`)
New small zero-dep package run **before** passing untrusted bytes to `anacrolix/torrent/bencode` or `metainfo`:
- `Validate(data []byte, opts Options) error` with defaults:
  - `MaxBytes`: `2 << 20` (2 MiB)
  - `MaxDepth`: `32`
  - `MaxStringLen`: `2 << 20` (2 MiB; `pieces` hash arrays fit cleanly inside 2 MiB metadata)
  - `MaxItems`: `200_000` (total strings/ints/lists/dicts parsed)
  - Rejects: invalid syntax, trailing garbage bytes, nesting > `MaxDepth`, integer length > 20 ASCII digits (prevents `big.Int` allocation bombs), leading zeros / `-0`, string length exceeding `MaxStringLen` or remaining buffer.
- `loadPublicTorrent` ([inspect.go](file:///c:/Users/hp/OneDrive/Documents/ChatGPT/torrent%20healthchecker/cmd/healthchecker/inspect.go#L240)):
  - Reject symlinks (`os.Lstat`), enforce `stat.Mode().IsRegular()`, read via `io.LimitReader(f, 2<<20+1)` (reject > 2 MiB), run `bencodeguard.Validate`, then `metainfo.Load(bytes.NewReader(raw))`.
- `PublicInfo` (`manifest.go`):
  - Validate `bencodeguard.Validate(infoBytes, ...)` before `bencode.Unmarshal`.
  - Return sentinel `ErrPrivateTorrent` when `Private != nil && *Private`.
  - Validate every `file.Path` AND `file.PathUtf8` segment against `""`, `"."`, `".."`, `/`, `\`, and NUL.
- `readInfoResult` (`metadata.go`):
  - Validate complete assembled `info` dict with `bencodeguard.Validate` before `PublicInfo`.
  - Cap BEP 10 extended handshake frame at `64 << 10` (64 KiB) and `ut_metadata` data frame at `blockSize + 4096` (20 KiB) instead of `2 << 20`.

#### C. Webseed Hardening (`internal/peercheck/webseed.go`)
- Use `netutil.IsPublicUnicast` in `dialPublic`.
- Clone `http.DefaultTransport` (or explicitly set `TLSHandshakeTimeout: 5s`, `ResponseHeaderTimeout: 5s`, `IdleConnTimeout: 10s`) while keeping `DisableCompression: true`, `DisableKeepAlives: true`, `MaxResponseHeaderBytes: 32768`.
- `allowedSeed`: reject control characters (`\x00-\x1f`, `\x7f`).
- **Block HTTPS→HTTP redirect downgrade:** inside `CheckRedirect`, if any `via` request used `https` and `req.URL.Scheme != "https"`, return `http.ErrUseLastResponse`.
- Check `HEAD` response status (`200..299` only) before issuing `GET`.
- Reject non-empty / non-`identity` `Content-Encoding` on `GET` with explicit `"unsupported content encoding"` instead of misreporting `"hash mismatch"`.
- Support trying up to **3 distinct valid single-file web seeds** inside the shared 30 s deadline & 4 MiB byte budget if an earlier seed fails before returning payload bytes.
  - **Budget accounting rule:** Increment `Trial.Requested` by `int(size)` immediately **after** `client.Do(req)` returns HTTP `200`/`206` with acceptable `Content-Encoding` (absent or `identity`) and right **before** reading the body stream. Connection/TLS failures, `HEAD` non-2xx, `GET` non-200/206 responses, and unsupported `Content-Encoding` record `0` requested and `0` received bytes, allowing fallback to seed #2/#3 even for pieces > 2 MiB (up to 4 MiB). Any truncated `200`/`206` body commits `size` requested and `n` received and stops immediately.
- Add unit tests exercising the real `CheckRedirect` closure (HTTPS→HTTP downgrade, >4 redirects, redirect to private IP) and `dialPublic` filtering.

#### D. `merge.go` O(n) Dedup & Source Cap Fix
- Deduplicate URLs via `map[string]struct{}` (O(n) instead of O(n²)), normalized by lowercased scheme+host for dedup comparison while preserving valid original syntax.
- Fix source cap: `len(request.Torrents)+len(request.Magnets) > 5` (matching `"at most five matching sources"`).
- Hard cap merged trackers at `128` and web seeds at `32`; reject control characters (`c < 0x20 || c == 0x7f`) and portless `udp://` URLs.
- Check and return errors from every `bencode.Marshal`.

#### E. `worker.go` Lifecycle & Locking Fixes
- Add protocol field `"v": 1` on requests/responses (accept missing `"v"` as `1` for compatibility).
- Add no-network `"identify"` action to `worker.go` (`{"v": 1, "id": ..., "action": "identify", "magnet": ..., "torrent": ...}` → `{"v": 1, "id": ..., "hash": "<40-hex>"}`) so `prepare_candidate()` avoids spawning separate `healthchecker.exe -identify` subprocesses per candidate. Keep `-identify` and `-merge-metadata` CLI flags for standalone use; `merge_metadata()` stays a bounded one-shot subprocess (`timeout=10`) since it runs only on user Add and can carry multi-MiB `.torrent` payloads.
- Keep `-session` in `main.go` as a standalone CLI mode (with checked `json.Encode` and `scanner.Err()`), while removing `start_session` from Python production comparisons and updating all in-repo callers (`live_smoke.py`, `comparison_timing.py`, `ui_timing.py`, `test_comparison.py`) to use `CheckerWorker`.
- Move `attachTorrent` disk I/O **outside** `mu.Lock()` (snapshot path & validate job state before lock, attach under lock only after reading & validating bytes in memory). `attachTorrent` (`metadata` action) remains strictly **local-only** and does **not** trigger a `tracker_scrape` (scraping happens once during the initial `inspect()` pass).
- Return distinct error `"Duplicate sample ID"` when `jobs[req.ID] != nil` (instead of `"Comparison already has five samples"`).
- Track `activeTrials int` guarded by `mu`, decrementing when each `verify` goroutine finishes, and only reset `trials = 0` when `len(jobs) == 0 && activeTrials == 0`.
- Clear `req.ID` to `0` if JSON unmarshal fails so partial IDs aren't echoed.
- When `writeMu` encode fails, call `cancel()` and stop dispatching new work cleanly.
- Fix `main.go` usage string to list all flags.

#### F. `magnet.go` Tightening
- Reject non-empty `u.Host`, `u.Path`, or `u.Fragment` on `magnet:` URIs.
- Preserve existing v1 `btih` support and explicit error on v2-only `urn:btmh:`.

---

### 5.3 Phase 1 — Python Modularization, Critical Fixes & Unified Worker

#### New `thc/` Package (zero `tkinter` imports outside `thc/ui.py`)
1. `thc/paths.py`: `ROOT`, `EXE`, `cache_dir()` (`THC_CACHE_DIR` → platform user cache dir), `metadata_cache_dir()`.
2. `thc/qbt_client.py`: `NoRedirect`, `Client` (adds `Origin` alongside `Referer` on POSTs, specific HTTP 401/403 `AuthError` vs `ConnectionError`, cancellable `search(query, cancel_event=None)` with independent `search/stop` and `search/delete` cleanup, warning flag when results hit `limit=500`, `add_message()` tolerant of omitted `failure_count` only when HTTP 200 & `"Ok."`), `validate_port()` for `QBT_PORT`.
3. `thc/ranking.py`: `provider_number`, `provider_error`, `provider_fields`, `rank`, `completion_leaders`, `recommendation`, `evidence`, `human_size`, `metadata_details`, `trial_candidates`, `merged_metadata`, `add_result`, unified `normalize_url_scheme()`.
   - **Exact `rank()` ordering (single deterministic key):** `(verified_ok, coverage, complete_copies, active_peers)`, where `verified_ok` is `True` only when `trial.Status == "piece verified"` (matching existing `test_companion.py` invariants). Because `verify_best()` runs *after* comparison, initial ranking and `trial_candidates()` selection are strictly `(coverage, complete_copies, active_peers)`. After verification, `recommendation()` continues to report **Verified to start** and **Strongest evidence of finishing** independently so a verified partial/unknown-coverage row is never misrepresented as having strong completion evidence.
4. `thc/shortlist.py`: `write_shortlist` (with `fsync` + `unlink(missing_ok=True)`), `read_shortlist` (2 MiB file-size cap, validates `candidates` are dicts, `observations` list matches length, `chosen` is `None` or valid dict), `observation_age` (handles naive timestamps & multi-day `"X days ago"`), `comparison_input`.
5. `thc/worker_client.py`: Hardened `CheckerWorker` + `WorkerTrial`:
   - **Fixes Critical #3:** Store `self._owner_proc` on `WorkerTrial`. In `terminate()`, if `self.worker.proc is not self._owner_proc`, return immediately (no-op). Only call `self.worker.close()` on genuine transport/pipe failures (`OSError`, `TimeoutError`), **never** on a protocol `"error"` response like unknown sample ID.
   - Catch `TypeError` in `_read()` (e.g. JSON `[]` or `123`), terminate the worker process on protocol corruption.
   - Catch `(OSError, ValueError, TypeError)` in `request()` and always pop `identifier` from `self.pending` on send failure.
   - Perform `subprocess.Popen` outside `self.lock` (only serialize state transitions under `self.lifecycle`), reap dead `self.proc` before replacing, release locks before calling `future.set_exception(...)`.
   - Drain/capture bounded tail (last 4 KiB) of `stderr` into a ring buffer instead of `DEVNULL`, so worker crash messages are surfaced cleanly without pipe deadlock risk.
   - In `close()`, only close `proc.stdout` after `reader.join(timeout=2)` confirms the reader exited.
   - **Add `close_proc(proc)`** helper with `communicate(timeout=5)` → `kill()` → `communicate(timeout=2)` (**fixes Critical #4**).
   - **Add `identify()` and `merge_metadata()`** helpers (`identify()` via `worker.go`'s `"identify"` action; `merge_metadata()` via bounded one-shot subprocess); **remove `start_session`** from production comparison code so all comparisons use `CheckerWorker`.
   - **Per-sample worker RPC timeout:** `30 s` in `CheckerWorker.sample()` (accommodates queuing behind `slots = 3` in a 5-candidate comparison where worst-case `inspect()` is `12 s`, i.e., 2 waves × 12 s = 24 s + 6 s margin).
   - **Cancellation semantics (`cancel_event`):**
     - *Search:* sets `cancel_event`, stops polling, triggers `search/stop` + `search/delete` cleanup, restores idle UI.
     - *Compare:* signals `compare_candidates()` to stop scheduling new samples, sends `drop` for active samples (falls back to `worker.close()` if `drop` times out), **keeps already-completed partial rows visible** marked `"Comparison cancelled (partial)"`, and keeps Verify disabled until a full compare finishes.
     - *Verify:* calls `worker.close()` (cancelling in-flight Go verification via stdin EOF), keeps comparison rows visible, marks the cancelled trial `"trial cancelled"`, and **leaves `self.used = True`** if a trial had started (so cancelling cannot bypass the 2-attempt / 8 MiB comparison budget).
   - Expose `compare_candidates()` & `verify_best()` here (headless, zero Tk):
     - **Fix duplicate HTTPS metadata failure:** catch errors when applying a duplicate's metadata over an already-working live sample, record a non-fatal `metadata_warning` instead of tearing down the live session.
     - **Fix `BaseException` cleanup order:** close live processes before waiting on executor shutdown; track closed procs with an idempotent flag so no double-close.
     - **Fix `first_result_ms`:** record when the first *non-error* sample completes (also keep `first_completion_ms` for diagnostics).
     - **Fix `finished_ms`:** record when sampling finishes, not overwritten by later duplicate metadata prep.
6. `thc/ui.py`: Thin Tkinter UI:
   - **Fixes Critical #1:** `Window.compare()` strips `"previous_observation"` (and `"checked_at"`). `Window.render()` only displays `"previous_observation"` when `"report" not in row and "error" not in row`.
   - **Fixes Critical #2:** `save_shortlist()` builds fresh observations first, only falling back to `previous_observation` for rows that have no `"checked_at"`.
   - **Fixes `Window.search()`:** Moves `app/version` + `auth/login` off the Tk main thread into `self.run(...)`; only prompts for login on HTTP 401/403 (`AuthError`), shows real connection error otherwise.
   - **Fixes `Window.verify()`:** Sets `self.used = True` only after `check_network()` passes and a trial actually begins; per-candidate timeout/parse errors fall through to candidate #2 cleanly; emits progress updates between candidates.
   - **Fixes `Window.render()`:** Drains `updates` queue to the **latest** snapshot and renders once per tick.
   - **Fixes `Window.update_shortlist()` / `add()`:** Only mutates `self.shortlist` in memory **after** `write_shortlist()` succeeds; preserves `"sources"`.
   - **UX polish (minimal, high-value):**
     - Vertical scrollbar on table, narrower responsive column widths (~1050 px total), `<Return>` bound on search box, visual busy state (disable action buttons + enable **Cancel** button during search/compare/verify).
     - Scrollable `Toplevel` dialog for **Inspect files** (instead of unscrollable `messagebox.showinfo`).
     - Human-readable sizes (`1.4 GiB`, `256 KiB`) in table and file inspector.
     - Plain-English **Tracker** column (separate from **Observed transfer** and **Peer coverage**).
     - `filetypes=[("Shortlist", "*.json")]` on Save shortlist; handle duplicate-merged shortlists cleanly.
7. `companion.py`: Thin launcher (`if __name__ == "__main__":`) + clean re-exports for any script importing from `companion`.

---

### 5.4 Phase 2 — Speed & Decisiveness Engine Upgrades (Read-Only, Zero Announces)

#### A. Persistent DHT Routing Cache (`internal/discovery/dht.go`)
- Refactor `discoverWithFactory` and `Session.Discover` to share one validated options + `collectPeers` path (fixes `s.mu.Lock()` held across blocking DNS/DHT init, fixes `resolveBootstrapNodes` early-return leaving goroutine unjoined, fixes missing `DeadlineExceeded` check in `Session.Discover`).
- Add `CachePath string` option to `Session` (default: `cacheutil.DHTNodesPath()` when run via `runWorker`).
- On startup: load up to 256 cached `{ip, port, seen_unix}` entries (reject file > 64 KiB, reject symlinks, drop entries older than **7 days**, validate every entry with `netutil.IsPublicUnicast`). Pass cached addresses first in `StartingNodes`, appending resolved global bootstrap hosts as fallback (cap total starting nodes at 64).
- On `Session.Close()` (and optionally after a lookup completes with ≥ 16 nodes): export `s.server.Nodes()`, filter to `netutil.IsPublicUnicast`, cap at 256 entries, write atomically to `nodes.json`.
- Also filter discovered peers in `validPeer` using `netutil.IsPublicUnicast` + canonical `netip.AddrPort` dedup (no more private/CGNAT peers burning `MaxPeers`).

#### B. Read-Only Tracker Scrape (`internal/scrape`)
New zero-dep package performing **strictly read-only scrapes** (NEVER announces!):
- Supported schemes (already listed in magnet `tr=` or `.torrent` `announce`/`announce-list`):
  1. **UDP tracker scrape (BEP 15):** Connect (`action=0`, magic `0x41727101980`) → Scrape (`action=2`). Parses `(seeders, completed, leechers)`. Strictly enforces `netutil.IsPublicUnicast` on resolved IP and dials the validated IP directly (no DNS rebinding).
  2. **HTTP/HTTPS tracker scrape (BEP 48):** Derive scrape URL strictly by replacing the final path segment `announce` with `scrape` (skip URLs without `/announce` segment — do not guess paths). Uses the same hardened HTTP transport (`dialPublic`, `TLSHandshakeTimeout: 3s`, `ResponseHeaderTimeout: 3s`, no HTTPS→HTTP downgrade, max 64 KiB body, `bencodeguard.Validate` before parsing `files[<20-byte-hash>]` `{complete, incomplete, downloaded}`).
- Concurrency & budgets:
  - Query up to **5 distinct trackers** concurrently per candidate, **2.5 s** overall deadline per candidate (overlapped with DHT lookup — adds ~0 ms to wall clock!).
  - Single-tracker failures fail silently into per-tracker diagnostics; never block or fail the peer check.
- Report schema addition (strictly separate from peer-observed fields):
  ```json
  "tracker_scrape": {
    "attempted": 3,
    "responded": 2,
    "best_seeders": 14,
    "best_leechers": 3,
    "best_completed": 82,
    "trackers": [
      {"url": "udp://...", "status": "ok", "seeders": 14, "leechers": 3, "completed": 82, "ms": 142},
      {"url": "https://...", "status": "timeout", "ms": 2500}
    ]
  }
  ```
- **Epistemic honesty invariant:** `tracker_scrape` counts are **tracker-reported claims**, NOT peer-verified coverage.
  - `completion_leaders()` / `Strongest evidence of finishing` continue to rely strictly on peer-observed piece maps.
  - UI shows tracker scrape in its own clearly labeled column (e.g., `Tracker: 14 seed / 3 leech (2/3)` or `Tracker: no reply` or `Tracker: none listed`).
  - `compare_candidates` ranking keeps peer-verified/peer-coverage evidence first; when peer coverage is unknown/tied, tracker scrape is **displayed** alongside listed seeds so the user can decide—without silently pretending a tracker report is verified coverage. (Phase 2 re-benchmark will measure whether scrape should influence auto-tie-breaking!)

#### C. Stronger Peer Sampling, Pipelined BEP 9 & Smarter Verification (`internal/peercheck`)
- **Shared wire helpers:** Move `frame`, `sendFrame`, `blockSize`, `maxPiece` into `internal/peercheck/wire.go` to eliminate cross-file scattering.
- **Unified streaming pool & deadlines (`SampleStream` & `FetchInfoStreamChecked`):**
  - Both sample up to **24 distinct canonical public peers** with **max 8 concurrent dials** at a time (tripling hit rate on swarms with 50–80% stale DHT entries).
  - `SampleStream`: **3 s per-peer timeout**.
  - `FetchInfoStreamChecked`: **4 s per-peer timeout** (extra headroom for multi-piece BEP 9 metadata up to 2 MiB with 4-in-flight pipelining).
  - **Hard overall `inspect()` deadline:** `8 s` DHT max + at most **`4 s` post-DHT tail** (**12 s hard cap per candidate**), ensuring `slots = 3` in a 5-candidate comparison finishes well inside Python's `30 s` RPC timeout.
  - Canonicalize dedup keys via `netutil.CanonicalAddrPort`.
- **BEP 6 fixes in `exchangeState`:**
  - Ignore (skip payload cleanly by reading `length-1` bounded bytes) valid Fast Extension control messages: `Suggest Piece` (13), `Allowed Fast` (17), `Reject Request` (16).
  - Handle `Have None` (15) cleanly without immediately discarding subsequent `Have` messages (Wait up to a small bounded window, e.g. 500 ms or 64 `Have` frames, to distinguish empty peers from lazy-bitfield peers? Better: wait for `Bitfield` (5) / `Have All` (14); if `Have None` (15) arrives, mark `kind = 15` AND keep reading remaining already-queued `Have` messages up to 256 ms / 32 frames—if any `Have` arrives, build a partial sparse bitfield instead of falsely reporting 0 pieces!).
  - Do not abort on `Have` bursts (track non-`Have` control messages separately, cap total frames at 2048).
- **Pipelined BEP 9 in `readInfoResult`:**
  - Add self-connection check (`bytes.Equal(reply[48:], hello[48:])`).
  - Keep up to **4 metadata piece requests in flight** (reassembled by `piece` index into a pre-sized slice, validating `len(data) == min(blockSize, total-piece*blockSize)`).
  - Decode `ut_metadata` data header into a typed struct ignoring unknown extension keys (instead of `map[string]int`).
  - Handle `msg_type == 2` (reject) cleanly by closing that peer.
  - Separate `Have` frames from control frames (cap total frames at 2048).
  - Validate assembled `info` bytes with `bencodeguard.Validate` before `PublicInfo`.
- **Smarter `Verify()` piece selection & fallback:**
  - Previously: `pickPiece` broke on the first `count == 1` (rarest!) piece — maximizing chance of hitting a flaky leecher — and aborted after any byte requested.
  - New: **Prefer pieces advertised by peers with a complete copy** (`completePeer` first), picking a small/eligible piece ≤ 4 MiB; fall back to highest-redundancy eligible piece (`count` **max**, not min!) if no complete peer is present.
  - Keep up to **2 peer attempts** inside the 30 s deadline and 4 MiB trial budget. If peer #1 disconnects/rejects **before any payload bytes are requested (`Requested == 0 && Received == 0`)**, try peer #2 (unchanged budget safety invariant!).
  - Reuse the `Report` source list cleanly, and keep single-file web-seed fallback (now trying up to 3 valid seeds) when peer trials are inconclusive before requesting payload.
- **No-stall early cancel in `inspect.go`:**
  - Replace hardcoded `chan Peer` buffer `256` with a non-blocking send (`select { case ch <- p: default: }`) or cancel-aware send so `OnPeer` can never deadlock even if `maxPeers` changes.
  - When `metadataFetched` returns a terminal rejection (`ErrPrivateTorrent`), cancel the DHT lookup context immediately instead of waiting out all 8 s.

#### D. Honest Warm-Profile Re-Benchmark Design (Script Update, No Over-Engineering)
- Fix the 3 minor harness bugs found in the audit:
  - `field_reference.py`: check `if 2 in pieces:` **before** breaking on `elapsed > window`, handle case-insensitive hashes, fix hardcoded `"both matching torrents"` message, distinguish `sync/torrentPeers` failure from `"no observed connection"`.
  - `live_smoke.py`: guard `observations` index bounds (`if candidate_index < len(observations)`).
  - `benchmark.py`: record `highest_listed` `decision_seconds` consistently (clearly separating `decision_overhead_s` and `staging_s`), and check `reference_budget_issue` against live-fetched metadata when available.
  - `ui_timing.py`: restore monkeypatched `companion.prepare_candidate` in `finally`.
- Add `tracker_scrape` baseline metric to `benchmark.py` summary output (without building new JSON schema sprawl).
- Do **not** run live internet swarms inside automated unit tests — document the exact manual command for the user to run a warm-profile 1 MiB/s comparison (`n >= 20` pairs) once ready.

---

## 6. Testing & Verification Strategy

Every phase uses TDD / verification-before-completion:
- **New Go unit tests:**
  - `internal/netutil/netutil_test.go`: full matrix of public, private, loopback, CGNAT, NAT64, 6to4, Teredo, IPv4-mapped IPv6, TEST-NET, canonical dedup.
  - `internal/bencodeguard/bencodeguard_test.go`: nesting depth overflow (`llll...`), oversized string, `big.Int` > 20 digits, trailing bytes, valid real torrent & metadata dict.
  - `internal/scrape/scrape_test.go`: local loopback UDP BEP 15 mock server (connect→scrape, bad txid, timeout, zero announces) + local `httptest` BEP 48 mock server (valid scrape, `/announce`→`/scrape` rewrite, non-`/announce` skipped, redirect downgrade blocked, oversized body rejected).
  - `internal/peercheck`: tests for BEP 6 `Allowed Fast`/`Suggest Piece`, lazy-bitfield (`Have None` + `Have`), pipelined BEP 9 out-of-order metadata pieces, non-int extra dict keys, `msg_type: 2` reject, self-connection check, 24-peer pool cycling past 8 dead peers, complete-peer-first `pickPiece`, `VerifyWithWebSeed` real `CheckRedirect` HTTPS→HTTP downgrade & `HEAD` 404 check, `Have` burst (>1024 frames) resilience.
  - `internal/discovery`: DHT cache load/save/evict/symlink/private-IP filtering test, `resolveBootstrapNodes` partial invalid input test, concurrent `Session.Discover` + `Session.Close`.
  - `cmd/healthchecker`: `merge.go` O(n) dedup (10k URLs fast), `5+5=10` cap rejection, control-char/portless UDP rejection, `loadPublicTorrent` >2 MiB & symlink rejection, `worker.go` duplicate ID error, `attachTorrent` non-blocking, `trials` not reset while verify in flight.
  - Replace `time.Sleep`-based race assertions in `worker_test.go` with channel barriers where clean.
- **New Python unit tests:**
  - Real-widget `test_shortlist.py` test confirming `open_shortlist()` → `recheck_alternatives()` displays **fresh** results in the table (not stale `previous_observation`) AND saving preserves fresh `report`/`trial`/`error`.
  - `test_checker_worker.py`: stale `WorkerTrial.terminate()` after worker restart does **not** close the new worker; JSON `[]`/`123` (`TypeError`) cleanly terminates corrupt worker; `request()` send error cleans `pending`; `close_proc()` timeout→kill fallback.
  - `test_qbt_client.py`: `Client.call()` headers (`Origin`+`Referer`), 401/403 vs connection error, `search()` cleanup doesn't mask original exception, `add_message()` variants, `validate_port()`.
  - `test_ranking.py` / `test_shortlist.py`: invalid shortlist JSON matrix, oversized file rejection, `normalize_url_scheme()` case-insensitivity, `human_size()`, `observation_age()` multi-day/naive.
  - Fix Tk `Variable.__del__` cleanup warnings in test teardowns.
- **Final verification:** `go vet ./...`, `go test ./...`, `go build -o healthchecker.exe ./cmd/healthchecker`, `python -B -m unittest discover -s tests -p "test_*.py" -v`, plus `git status` / `git log` clean check. (Note: check `-race` if portable `llvm-mingw` in `.toolchains/` is present; leave untouched if absent.)

---

## 7. Left to the Builder
- Exact file-internal helper decomposition and variable names inside `internal/scrape`, `internal/bencodeguard`, `internal/netutil`, and `thc/`.
- Exact Tkinter widget padding/column widths (target comfortable fit at 1280×720 without horizontal scrolling where practical).
- Order of `git mv` steps when tidying root into `scripts/`, `docs/`, `experiments/`, `tests/` so commits stay clean and easy to review.
- Whether `internal/cacheutil` lives as its own package or a small helper file in `cmd/healthchecker/` + `internal/discovery/` (prefer small shared `internal/cacheutil` only if 2+ packages use it — here both `cmd/healthchecker` and `internal/discovery` do, so `internal/cacheutil` is clean).
