# Torrent HealthChecker v2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stabilize Torrent HealthChecker with a clean git baseline, modular architecture, and zero critical Go/Python bugs (Phase 1), then upgrade it with warm persistent DHT, read-only tracker scrapes, pipelined BEP 9, a 24-peer pool, and smarter verification—all strictly non-announcing and offline-testable (Phase 2).

**Architecture:** Extract three small zero-dep Go foundation packages (`internal/netutil`, `internal/bencodeguard`, `internal/cacheutil`) and one read-only scrape package (`internal/scrape`), fix protocol/security/worker defects in `internal/discovery`, `internal/peercheck`, `internal/magnet`, and `cmd/healthchecker`, then decompose `companion.py` into headless `thc/` modules + thin Tkinter `thc/ui.py` routed through a single versioned `CheckerWorker` JSON-lines protocol (`v: 1`). Organize repo root cleanly into `scripts/`, `tests/`, `docs/reports/`, and `experiments/` while keeping `companion.py` at root as launcher + compatibility shim.

**Tech Stack:** Go 1.25 (offline existing module cache: `anacrolix/dht/v2 v2.24.0`, `anacrolix/torrent v1.48.1-0.20230103142631-c20f73d53e9f`), Python 3.9+ stdlib (`tkinter`, `urllib`, `subprocess`, `unittest`), Windows-first PowerShell compatibility.

**Spec:** `docs/superpowers/specs/2026-12-23-healthchecker-v2-design.md`

## Global Constraints

- **Offline-safe Go build & tests:** Must compile and pass `go test ./...` using only the existing Go module cache; do not run `go get` / require network.
- **Zero external Python dependencies:** Python runtime stays stdlib-only (Python 3.9+); no `tkinter` imports outside `thc/ui.py`.
- **Strictly read-only / zero announces:** Never send DHT `announce_peer` or tracker `announce` during pre-download checking.
- **Unchanged budgets & guards:** Max 5 selected candidates, max 2 verification attempts per comparison, max 4 MiB / 30 s per trial (8 MiB max per comparison), qBittorrent `check_network()` guards untouched.
- **Honest separate signals:** Never silently turn `unknown` into `0`, never blend tracker-reported counts into peer-observed piece coverage or `completion_leaders()`.
- **Exact `rank()` key:** `(verified_ok, coverage, complete_copies, active_peers)` where `verified_ok` is `True` only when `trial.Status == "piece verified"`.
- **Hard candidate cap:** `8 s` DHT max + at most `4 s` post-DHT tail = **`12 s` hard cap per candidate**; Python per-sample worker RPC timeout = **`30 s`**.
- **Cache path & eviction:** `THC_CACHE_DIR` → `os.UserCacheDir()/torrent-healthchecker` (subfolders `metadata/`, `dht/nodes.json`), symlink-safe, metadata TTL **30 days**, max **200 files / 64 MiB**, DHT cache TTL **7 days** / max **256 nodes** / max **64 KiB** file.
- **No destructive data loss:** Preserve all historical JSON/JSONL/report/pilot/validation files by moving them into `docs/reports/` and `experiments/`.

## Review Focus

1. **Duplicate/reordered `open_shortlist()` → `recheck_alternatives()` → `save_shortlist()` cycle with a realistic mock that preserves `previous_observation`:** must show fresh results in the table and persist fresh `report`/`trial`/`error` instead of stale cached text. (Pinned in Task 8.)
2. **Oversized/corrupt/symlinked `.torrent` files and deeply nested bencode (`llll...`):** must be rejected cleanly with zero stack overflow, zero memory spike, and zero symlink following. (Pinned in Tasks 2 & 5.)
3. **IPv4-mapped IPv6 (`::ffff:1.2.3.4`), NAT64 (`64:ff9b::`), 6to4 (`2002::`), Teredo (`2001::`), and `https://`→`http://` redirect downgrade:** must all be rejected/canonicalized identically across DHT, peers, web seeds, and tracker scrape. (Pinned in Tasks 2, 4, 6 & 7.)
4. **Stale `WorkerTrial.terminate()` after a worker restart, plus malformed JSON (`[]`/`123`) on worker stdout:** must not kill a live restarted worker, and must cleanly reap a corrupt worker without leaking `pending` futures. (Pinned in Task 8.)
5. **Web-seed fallback on 404/403/500/gzip with a 4 MiB piece:** failed non-206/200 headers must record `0` requested bytes so backup seed #2/#3 still run inside the 4 MiB budget. (Pinned in Task 4.)

---

## File Map

**New Go packages:**
- `internal/netutil/netutil.go`, `internal/netutil/netutil_test.go` — `IsPublicUnicast`, `CanonicalAddrPort`, `DialPublic`.
- `internal/bencodeguard/bencodeguard.go`, `internal/bencodeguard/bencodeguard_test.go` — `Validate`, `Options`.
- `internal/cacheutil/cacheutil.go`, `internal/cacheutil/cacheutil_test.go` — `Dir`, `MetadataDir`, `DHTNodesPath`, `ReadBoundedFile`, `WriteAtomic`, `EvictOld`.
- `internal/scrape/scrape.go`, `internal/scrape/scrape_test.go` — `Scrape` (BEP 15 UDP + BEP 48 HTTP/HTTPS read-only), `Result`, `Entry`.
- `internal/peercheck/wire.go` — shared `frame`, `sendFrame`, `blockSize`, `maxPiece`, `dialPublicPeer`.

**Modified Go files:**
- `internal/magnet/magnet.go`, `internal/magnet/magnet_test.go` — reject non-empty host/path/fragment.
- `internal/discovery/dht.go`, `internal/discovery/dht_test.go`, `internal/discovery/library_test.go` — shared options/collect path, `netutil` filtering & dedup, `Session` lock fix, `resolveBootstrapNodes` fix, persistent DHT node cache.
- `internal/peercheck/manifest.go`, `internal/peercheck/manifest_test.go` — `bencodeguard`, `ErrPrivateTorrent`, path segment validation (`Path` + `PathUtf8`).
- `internal/peercheck/check.go`, `internal/peercheck/check_test.go`, `internal/peercheck/stream_test.go` — 24-peer/8-concurrent/3s pool, `netutil`, BEP 6 `Allowed Fast`/`Suggest Piece`/lazy-bitfield, separate `Have` counter.
- `internal/peercheck/metadata.go`, `internal/peercheck/metadata_test.go`, `internal/peercheck/metadata_stream_test.go` — self-check, pipelined 4-in-flight BEP 9, typed header struct, `msg_type: 2`, 24-peer/8-concurrent/4s pool, `bencodeguard`, smaller frame caps.
- `internal/peercheck/verify.go`, `internal/peercheck/verify_test.go` — complete-peer-first `pickPiece`, fallback to max redundancy.
- `internal/peercheck/webseed.go`, `internal/peercheck/webseed_test.go` — `netutil`, explicit transport timeouts, HTTPS→HTTP redirect block, `HEAD` 2xx check, `Content-Encoding` check, 3-seed fallback with post-header `Requested` accounting.
- `cmd/healthchecker/inspect.go`, `cmd/healthchecker/inspect_test.go` — `loadPublicTorrent` symlink+2 MiB+`bencodeguard`, `cacheutil` read/write (minimal `info`-only `.torrent`), non-blocking `OnPeer`, early DHT cancel on `ErrPrivateTorrent`, 12 s hard cap, overlapped `scrape.Scrape`.
- `cmd/healthchecker/merge.go`, `cmd/healthchecker/merge_test.go` — O(n) dedup, true `<= 5` total source cap, tracker/seed caps, control-char & portless-UDP rejection, marshal error checks.
- `cmd/healthchecker/worker.go`, `cmd/healthchecker/worker_test.go` — `"v": 1`, `"identify"` action, `attachTorrent` I/O outside `mu.Lock()`, `activeTrials` counter, distinct duplicate-ID error, zeroed ID on parse error, channel-barrier test replacing `time.Sleep`.
- `cmd/healthchecker/main.go` — updated usage text, checked `json.Encode` / `scanner.Err()` in `-session`.

**New Python package (`thc/`):**
- `thc/__init__.py`, `thc/paths.py`, `thc/qbt_client.py`, `thc/ranking.py`, `thc/shortlist.py`, `thc/worker_client.py`, `thc/ui.py`
- `companion.py` — thin root launcher + compatibility re-exports.

**Repo reorganization:**
- `.gitignore` (updated to ignore `**/healthchecker.exe`, `**/healthchecker`, `.pytest_cache/`)
- Delete stale `plugin/healthchecker.exe`
- Move `ASTRA_*.md`, `SOL_HANDOFF.md` → `docs/reports/`
- Move root `*.json`, `go-tests-2026-12-01.jsonl`, `pilot-*`, `validation-*` → `experiments/`
- Move `benchmark.py`, `live_smoke.py`, `field_reference.py`, `metadata_probe.py`, `paired_check.py`, `comparison_timing.py`, `ui_timing.py`, `network_diagnostic.py`, `reference_fixture.py`, `peer_reference_fixture.py` → `scripts/`
- Move `test_*.py` → `tests/` (plus new `test_qbt_client.py`, `test_ranking.py`)
- Update `README.md` with new paths/features/warm-profile benchmark command.

---

### Task 1: Establish Git Baseline, Fix `.gitignore`, Remove Stale Binary & Reorganize Root

**Files:**
- Modify: `.gitignore`
- Delete: `plugin/healthchecker.exe`
- Move: `ASTRA_*.md`, `SOL_HANDOFF.md` → `docs/reports/`
- Move: root `*.json`, `go-tests-2026-12-01.jsonl`, `pilot-*`, `validation-*` → `experiments/`
- Move: `benchmark.py`, `live_smoke.py`, `field_reference.py`, `metadata_probe.py`, `paired_check.py`, `comparison_timing.py`, `ui_timing.py`, `network_diagnostic.py`, `reference_fixture.py`, `peer_reference_fixture.py` → `scripts/`
- Move: `test_*.py` → `tests/`

**Interfaces:**
- Produces: Clean git baseline with zero untracked junk, working `python -B scripts/<name>.py` and `python -B -m unittest discover -s tests -p "test_*.py"`.

- [ ] **Step 1: Update `.gitignore` to ignore all compiled binaries and caches**
  Replace `/healthchecker.exe` and `/healthchecker` with `**/healthchecker.exe`, `**/healthchecker`, and add `.pytest_cache/`.
- [ ] **Step 2: Delete orphaned stale `plugin/healthchecker.exe`** (verified 3 days older / 3.1 MB smaller than root build, unreferenced anywhere).
- [ ] **Step 3: Move historical files, scripts, and tests into `docs/reports/`, `experiments/`, `scripts/`, `tests/`** (preserving every file verbatim).
- [ ] **Step 4: Add lightweight repo-root `sys.path` bootstrap to each CLI script in `scripts/` and each test file in `tests/`** so `python -B scripts/benchmark.py` and `python -B -m unittest discover -s tests -p "test_*.py"` resolve `companion`, `thc`, and sibling script modules cleanly (also update `field_reference`/`benchmark`/`live_smoke` cross-imports where scripts import other scripts).
- [ ] **Step 5: Run baseline verification**
  - `python -B -m unittest discover -s tests -p "test_*.py"` → Expected: 52/52 OK
  - `go test ./...` (with `GOCACHE=.go-cache`) → Expected: all 4 packages ok
- [ ] **Step 6: Create initial baseline git commit(s)**
  - Commit 1: `chore: establish baseline with clean repo layout and gitignore` (excluding `healthchecker.exe` and caches). Verify `git status` is clean.

---

### Task 2: Go Foundation Packages (`internal/netutil`, `internal/bencodeguard`, `internal/cacheutil`)

**Files:**
- Create: `internal/netutil/netutil.go`, `internal/netutil/netutil_test.go`
- Create: `internal/bencodeguard/bencodeguard.go`, `internal/bencodeguard/bencodeguard_test.go`
- Create: `internal/cacheutil/cacheutil.go`, `internal/cacheutil/cacheutil_test.go`

**Interfaces:**
- Produces:
  - `netutil.IsPublicUnicast(addr netip.Addr) bool`
  - `netutil.CanonicalAddrPort(addr netip.Addr, port int) (string, bool)`
  - `netutil.ParseCanonicalPeer(ip string, port int) (string, bool)`
  - `netutil.DialPublic(ctx context.Context, network, address string) (net.Conn, error)`
  - `bencodeguard.Options{MaxBytes, MaxDepth, MaxStringLen, MaxItems int}`
  - `bencodeguard.DefaultOptions() Options` (`2<<20`, `32`, `2<<20`, `200_000`)
  - `bencodeguard.Validate(data []byte, opts Options) error`
  - `cacheutil.Dir() (string, error)` (`THC_CACHE_DIR` → `os.UserCacheDir()/torrent-healthchecker`)
  - `cacheutil.MetadataDir() (string, error)`, `cacheutil.DHTNodesPath() (string, error)`
  - `cacheutil.ReadBoundedFile(path string, maxBytes int64) ([]byte, error)` (`Lstat`, reject symlink/non-regular, `LimitReader(maxBytes+1)`)
  - `cacheutil.WriteAtomic(path string, data []byte) error` (create parent dir, temp file in same dir, sync, close, rename)
  - `cacheutil.EvictOld(dir string, maxAge time.Duration, maxFiles int, maxTotalBytes int64) error`

- [ ] **Step 1: Write failing tests for all three packages**
  - `netutil_test.go`: reject invalid, `0.0.0.0`, `127.0.0.1`, `10.0.0.1`, `172.16.0.1`, `192.168.1.1`, `169.254.1.1`, `100.64.0.1`, `192.0.0.1`, `192.0.2.1`, `198.18.0.1`, `198.51.100.1`, `203.0.113.1`, `240.0.0.1`, `::1`, `fc00::1`, `fe80::1`, `64:ff9b::1.2.3.4`, `2002:7f00:0001::1`, `2001::1`, `2001:db8::1`, `2001:2::1`; accept `1.1.1.1`, `8.8.8.8`, `2606:4700:4700::1111`; assert `CanonicalAddrPort(::ffff:1.1.1.1, 6881) == "1.1.1.1:6881"`; reject ports `0`, `65536`.
  - `bencodeguard_test.go`: valid dict/list/int/string; reject depth 33 (`strings.Repeat("l", 33)`), int > 20 digits, `-0`, `01`, trailing garbage, string > `MaxStringLen`, item count > `MaxItems`, data > `MaxBytes`.
  - `cacheutil_test.go`: `THC_CACHE_DIR` override; `ReadBoundedFile` rejects oversized file & symlink (skip symlink assertion cleanly only if OS denies symlink privilege); `WriteAtomic` overwrites cleanly; `EvictOld` deletes expired files and enforces `maxFiles` / `maxTotalBytes` oldest-mtime-first.
- [ ] **Step 2: Run tests to verify failure** (`go test ./internal/netutil ./internal/bencodeguard ./internal/cacheutil` → FAIL).
- [ ] **Step 3: Implement `netutil`, `bencodeguard`, and `cacheutil` cleanly** (zero external deps).
- [ ] **Step 4: Run tests to verify pass** (`go test -v ./internal/netutil ./internal/bencodeguard ./internal/cacheutil` → PASS).
- [ ] **Step 5: Commit** `feat(go): add netutil, bencodeguard, and cacheutil packages`.

---

### Task 3: Harden `internal/magnet` & `internal/peercheck/manifest.go` + Extract `wire.go`

**Files:**
- Modify: `internal/magnet/magnet.go`, `internal/magnet/magnet_test.go`
- Modify: `internal/peercheck/manifest.go`, `internal/peercheck/manifest_test.go`
- Create: `internal/peercheck/wire.go`
- Modify: `internal/peercheck/verify.go` (remove moved `frame`, `sendFrame`, `blockSize`, `maxPiece`)

**Interfaces:**
- Consumes: `bencodeguard.Validate`, `bencodeguard.DefaultOptions`
- Produces:
  - `peercheck.ErrPrivateTorrent` (exported sentinel error)
  - `peercheck.PublicInfo(raw []byte) (metainfo.Info, error)` (validates bencode + rejects private + validates `file.Path` and `file.PathUtf8` segments against `""`, `"."`, `".."`, `/`, `\`, `\x00`)
  - Shared `wire.go`: `maxPiece`, `blockSize`, `frame(io.Reader, uint32)`, `sendFrame(io.Writer, []byte)`, `dialPublicPeer(context.Context, string)`

- [ ] **Step 1: Write failing tests**
  - `magnet_test.go`: reject `magnet://evil.example/?xt=...`, `magnet:/foo?xt=...`, `magnet:?xt=...#frag`.
  - `manifest_test.go`: reject deeply nested `info` dict, reject `file.Path` with `..` / `.` / `""` / `a/b` / `a\b`, reject `file.PathUtf8` with `..`, assert `errors.Is(err, ErrPrivateTorrent)` for `private: 1`.
- [ ] **Step 2: Run tests to verify failure**.
- [ ] **Step 3: Implement magnet checks, `PublicInfo` hardening + `ErrPrivateTorrent`, and move shared wire helpers to `wire.go`**.
- [ ] **Step 4: Run `go test ./internal/magnet ./internal/peercheck` → PASS**.
- [ ] **Step 5: Commit** `fix(go): tighten magnet parsing, manifest validation, and extract wire helpers`.

---

### Task 4: Fix Webseed Security & Fallback + BEP 6 / BEP 9 / 24-Peer Pool / Complete-Peer Verify

**Files:**
- Modify: `internal/peercheck/webseed.go`, `internal/peercheck/webseed_test.go`
- Modify: `internal/peercheck/check.go`, `internal/peercheck/check_test.go`, `internal/peercheck/stream_test.go`
- Modify: `internal/peercheck/metadata.go`, `internal/peercheck/metadata_test.go`, `internal/peercheck/metadata_stream_test.go`
- Modify: `internal/peercheck/verify.go`, `internal/peercheck/verify_test.go`

**Interfaces:**
- Consumes: `netutil.IsPublicUnicast`, `netutil.ParseCanonicalPeer`, `netutil.DialPublic`, `bencodeguard.Validate`, `wire.go`
- Produces:
  - `peercheck.SingleFileSeeds(mi *metainfo.MetaInfo, fallback []string, limit int) []string` (up to 3 unique valid URLs; keeps `SingleFileSeed` returning first for compatibility)
  - `Report.VerifyWithWebSeeds(parent context.Context, hash [20]byte, m Metadata, seeds []string) Trial` (keeps `VerifyWithWebSeed` delegating to it)
  - `SampleStream` (up to **24** unique canonical public peers, **8** concurrent, **3 s**/peer)
  - `FetchInfoStreamChecked` (up to **24** unique canonical public peers, **8** concurrent, **4 s**/peer, pipelined **4** metadata pieces in flight)

- [ ] **Step 1: Update dummy test IPs in `stream_test.go` and `metadata_stream_test.go` from `192.0.2.x` to `1.1.1.x` (mocked dialer only, never dialed) and write failing tests covering:**
  - `webseed_test.go`: real `CheckRedirect` blocks HTTPS→HTTP downgrade & >4 redirects; `HEAD` 404 skips `GET`; non-identity `Content-Encoding: gzip` returns explicit encoding error and **0** `Requested`; 3-seed fallback succeeds on seed #2/#3 even for a **4 MiB** piece when seed #1 returns 404/gzip; control chars rejected by `allowedSeed`.
  - `check_test.go`: BEP 6 `Allowed Fast` (17) and `Suggest Piece` (13) before bitfield do not abort; lazy-bitfield (`Have None` 15 followed by `Have` 4) yields partial coverage instead of 0; >1024 `Have` frames do not abort; `::ffff:1.1.1.1:6881` and `1.1.1.1:6881` dedup as one peer; `stream_test.go` cycles past 8 dead peers to reach a healthy peer #12 (≤ 24 total, peak concurrency ≤ 8).
  - `metadata_test.go`: self-connection rejected; out-of-order pipelined metadata pieces assemble cleanly (up to 4 requests in flight); `ut_metadata` header with non-int extra field accepted; `msg_type: 2` reject ends peer cleanly; >512 `Have` frames don't abort; deeply nested metadata rejected by `bencodeguard`; 64 KiB cap on extended handshake / `blockSize+4096` cap on data frames.
  - `verify_test.go`: `pickPiece` prefers a complete-copy peer over a `count == 1` partial peer, falling back to max redundancy when no complete peer exists.
- [ ] **Step 2: Run `go test ./internal/peercheck` → verify new tests FAIL**.
- [ ] **Step 3: Implement `webseed.go`, `check.go`, `metadata.go`, and `verify.go` upgrades** (note: in `webseed.go`, increment `t.Requested += int(size)` strictly *after* HTTP `200`/`206` with acceptable `Content-Encoding`, right before reading the body stream; in `check.go`, on `Have None` (15) wait up to 256 ms / 32 `Have` frames to catch lazy bitfields before accepting empty).
- [ ] **Step 4: Run `go test ./internal/peercheck` → PASS**.
- [ ] **Step 5: Commit** `feat(peercheck): harden webseed, fix BEP 6/9, pipeline metadata, expand pool to 24`.

---

### Task 5: Fix `merge.go`, `worker.go`, `main.go` & `inspect.go` (Phase 1 Core Go)

**Files:**
- Modify: `cmd/healthchecker/merge.go`, `cmd/healthchecker/merge_test.go`
- Modify: `cmd/healthchecker/worker.go`, `cmd/healthchecker/worker_test.go`
- Modify: `cmd/healthchecker/inspect.go`, `cmd/healthchecker/inspect_test.go`
- Modify: `cmd/healthchecker/main.go`

**Interfaces:**
- Consumes: `netutil`, `bencodeguard`, `cacheutil`, `peercheck.ErrPrivateTorrent`, `peercheck.SingleFileSeeds`, `peercheck.VerifyWithWebSeeds`
- Produces:
  - Worker JSON-lines protocol `"v": 1` (optional on input, defaults to `1`; emitted on output) with actions `"identify"`, `"sample"`, `"metadata"`, `"verify"`, `"drop"`.
  - `inspect.go`: caches validated BEP 9 `info` dicts as minimal `info`-only `.torrent` files via `cacheutil`; enforces **12 s** hard candidate cap (`8 s` DHT max + `4 s` max tail); cancels DHT immediately on `ErrPrivateTorrent`; non-blocking `OnPeer` send.

- [ ] **Step 1: Write failing tests**
  - `merge_test.go`: 10,000 tracker URLs dedup fast (O(n) map); `3 torrents + 3 magnets = 6` rejected (true `<= 5` total); portless `udp://tracker.example/announce` and control chars rejected; tracker cap 128 / seed cap 32 enforced.
  - `worker_test.go`: `"identify"` action returns 40-hex hash without network; duplicate `req.ID` returns `"Duplicate sample ID"`; malformed JSON echoes `id: 0`; `trials` is **not** reset while an active `verify` goroutine finishes after `drop`; `attachTorrent` doesn't block concurrent `drop`; replace `time.Sleep(20ms)` concurrency check with a channel barrier.
  - `inspect_test.go`: `loadPublicTorrent` rejects >2 MiB file, symlink, and deeply nested bencode; BEP 9 fetch caches minimal `info`-only `.torrent` (no trackers/web seeds) under `THC_CACHE_DIR` and reuses it offline on next inspect; `ErrPrivateTorrent` cancels DHT early without waiting 8 s.
- [ ] **Step 2: Run `go test ./cmd/healthchecker` → FAIL**.
- [ ] **Step 3: Implement `merge.go`, `worker.go`, `inspect.go`, and `main.go` fixes**.
- [ ] **Step 4: Run `go test ./cmd/healthchecker` → PASS**.
- [ ] **Step 5: Commit** `fix(cmd): harden merge, worker v1 protocol, metadata cache, and 12s inspect cap`.

---

### Task 6: Upgrade `internal/discovery` with `netutil`, Shared Logic & Persistent DHT Cache

**Files:**
- Modify: `internal/discovery/dht.go`, `internal/discovery/dht_test.go`, `internal/discovery/library_test.go`
- Modify: `cmd/healthchecker/worker.go` (pass `cacheutil.DHTNodesPath()` to `discovery.NewSessionWithCache`)

**Interfaces:**
- Consumes: `netutil.IsPublicUnicast`, `netutil.ParseCanonicalPeer`, `cacheutil.ReadBoundedFile`, `cacheutil.WriteAtomic`
- Produces:
  - `discovery.NewSessionWithCache(cachePath string) *Session` (keeps `NewSession()` with empty path)
  - `Session.Discover` no longer holds `s.mu` across blocking DNS or `dht.NewServer` initialization; honors `context.DeadlineExceeded`; `resolveBootstrapNodes` validates all hostPorts *before* spawning goroutines.
  - DHT cache JSON schema: `[{"ip": "...", "port": 6881, "seen_unix": 1234567890}]`, max **256** entries, file cap **64 KiB**, TTL **7 days**, filtered through `netutil.IsPublicUnicast`, passed ahead of global bootstrap nodes (total starting nodes ≤ 64).

- [ ] **Step 1: Update dummy IP in `dht_test.go` and `library_test.go` (`192.0.2.10` → `1.1.1.10`) and write failing tests:**
  - `validPeer` drops private/loopback/CGNAT/NAT64 IPs; `::ffff:1.1.1.10:6881` dedups with `1.1.1.10:6881`.
  - `resolveBootstrapNodes` validates all entries before spawning goroutines (invalid entry #2 spawns zero goroutines).
  - Cache round-trip saves only public nodes, drops entries > 7 days old, rejects > 64 KiB / symlink file.
  - Concurrent `Session.Discover` + `Session.Close` finishes cleanly without deadlock.
- [ ] **Step 2: Run `go test ./internal/discovery` → FAIL**.
- [ ] **Step 3: Refactor `dht.go` shared setup/collect path, add `NewSessionWithCache`, wire `cacheutil.DHTNodesPath()` in `worker.go`**.
- [ ] **Step 4: Run `go test ./internal/discovery ./cmd/healthchecker` → PASS**.
- [ ] **Step 5: Commit** `feat(discovery): unify public IP filtering, fix session locking, add persistent DHT cache`.

---

### Task 7: Add Read-Only Tracker Scrape (`internal/scrape`) & Wire Into `inspect.go`

**Files:**
- Create: `internal/scrape/scrape.go`, `internal/scrape/scrape_test.go`
- Modify: `cmd/healthchecker/inspect.go`, `cmd/healthchecker/inspect_test.go`

**Interfaces:**
- Consumes: `netutil.IsPublicUnicast`, `netutil.DialPublic`, `bencodeguard.Validate`
- Produces:
  - `scrape.Entry{URL, Status string; Seeders, Leechers, Completed int; MS int64}`
  - `scrape.Result{Attempted, Responded, BestSeeders, BestLeechers, BestCompleted int; Trackers []Entry}`
  - `scrape.Scrape(ctx context.Context, infoHash [20]byte, trackers []string) Result` (max **5** distinct trackers concurrently, **2.5 s** overall deadline, BEP 15 UDP connect→scrape only, BEP 48 HTTP/HTTPS `/announce`→`/scrape` final-segment rewrite only, zero `announce` messages, max 64 KiB HTTP body, HTTPS→HTTP redirect downgrade blocked)
  - `inspect.go` runs `scrape.Scrape` concurrently with DHT lookup and includes `"tracker_scrape"` in `state.report()` (separate from `sample`). Does **not** scrape inside `attachTorrent`.

- [ ] **Step 1: Write failing tests**
  - `scrape_test.go`:
    - Local loopback UDP BEP 15 mock (test seam allowing loopback addr ONLY inside test helper): verifies connect (`action=0`) → scrape (`action=2`), parses `(seeders, completed, leechers)`, rejects mismatched transaction ID, handles timeout, asserts zero `action=1` announces.
    - Local `httptest` BEP 48 mock: verifies `/announce`→`/scrape` rewrite, skips URLs without final `/announce` segment, parses `files[<20-byte-hash>]`, blocks HTTPS→HTTP redirect downgrade, rejects >64 KiB body, rejects deeply nested bencode.
    - Concurrency cap: queries at most 5 distinct trackers and respects context deadline.
  - `inspect_test.go`: report includes `"tracker_scrape"` alongside `"sample"` without altering `sample.Active` / `sample.Maps` / `sample.Covered`.
- [ ] **Step 2: Run `go test ./internal/scrape ./cmd/healthchecker` → FAIL**.
- [ ] **Step 3: Implement `internal/scrape/scrape.go` and overlap it in `inspect.go`**.
- [ ] **Step 4: Run full Go suite + build binary:**
  - `go vet ./...`
  - `go test ./...`
  - `go build -o healthchecker.exe ./cmd/healthchecker`
  - Expected: zero warnings, all packages pass, fresh root `healthchecker.exe` built.
- [ ] **Step 5: Commit** `feat(scrape): add read-only BEP 15/48 tracker scrape overlapped with discovery`.

---

### Task 8: Modularize Python Into Headless `thc/` Package & Fix All 4 Critical Python/IPC Bugs

**Files:**
- Create: `thc/__init__.py`, `thc/paths.py`, `thc/qbt_client.py`, `thc/ranking.py`, `thc/shortlist.py`, `thc/worker_client.py`
- Modify: `companion.py` (re-export shim until Task 9 updates UI)
- Delete: `checker_worker.py` (replaced by `thc/worker_client.py`, re-exported if imported) — OR keep thin shim `checker_worker.py` re-exporting from `thc.worker_client` if tests/scripts import it directly; clean approach: update `tests/` and `scripts/` imports directly and delete `checker_worker.py`.
- Create: `tests/test_qbt_client.py`, `tests/test_ranking.py`
- Modify: `tests/test_checker_worker.py`, `tests/test_comparison.py`, `tests/test_metadata_cache.py`, `scripts/metadata_probe.py`, `scripts/field_reference.py`

**Interfaces:**
- Produces:
  - `thc.paths`: `ROOT`, `EXE`, `cache_dir()`, `metadata_cache_dir()` (`THC_CACHE_DIR` → `%LocalAppData%\torrent-healthchecker\metadata` / XDG cache)
  - `thc.qbt_client`: `AuthError`, `NoRedirect`, `validate_port(raw)`, `Client` (`Origin` + `Referer`, `search(query, cancel_event=None)` with independent cleanup & `truncated` flag on 500, `add_message()` tolerant of omitted `failure_count` on HTTP 200 `"Ok."`)
  - `thc.ranking`: `rank`, `completion_leaders`, `recommendation`, `evidence` (incl. `tracker_scrape` helper `tracker_summary(row)`), `human_size(num)`, `normalize_url_scheme(url)`, `provider_number`, `provider_error`, `provider_fields`, `metadata_details`, `trial_candidates`, `merged_metadata`, `add_result`
  - `thc.shortlist`: `write_shortlist` (`fsync` + `unlink(missing_ok=True)`), `read_shortlist` (2 MiB cap, validates `candidates` list of dicts, matching `observations` length, valid `chosen`), `observation_age` (naive + multi-day `"X days ago"`), `comparison_input`
  - `thc.worker_client`: `CheckerWorker` (`"v": 1`, `identify()`, `sample(..., timeout=30)`, `attach_metadata()`, `verify()`, `drop()`, bounded 4 KiB stderr ring buffer, safe `TypeError` handling in `_read()`, always pops `pending` on send error, `Popen` outside `self.lock`, reaps dead `self.proc`, joins reader before closing stdout), `WorkerTrial` (`_owner_proc` guard so stale `terminate()` never kills restarted worker; protocol `"error"` never calls `worker.close()`), `close_proc(proc)` (`timeout=5` → `kill()` → `timeout=2`), `merge_metadata()` (bounded `timeout=10` subprocess), `prepare_candidate()`, `compare_candidates(..., cancel_event=None)`, `verify_best(..., cancel_event=None, on_progress=None)` (duplicate HTTPS metadata failure keeps live session + sets `metadata_warning`; `BaseException` closes procs before waiting; `first_result_ms` skips error rows; `finished_ms` not overwritten by dup metadata prep).
- Zero `tkinter` imports anywhere in `thc/{paths,qbt_client,ranking,shortlist,worker_client}.py`.

- [ ] **Step 1: Write failing tests**
  - `tests/test_qbt_client.py`: `Origin`+`Referer` headers sent; HTTP 401/403 raises `AuthError` vs connection refused raises `OSError`/`URLError`; `search()` cleanup error does not mask primary exception; `cancel_event` stops polling; `add_message()` handles omitted `failure_count`; `validate_port()` rejects non-numeric/out-of-range.
  - `tests/test_ranking.py`: `rank()` exact key `(verified_ok, coverage, complete, active)`; `normalize_url_scheme("MAGNET:...")` / `"HTTPS:..."`; `human_size(1572864000)`; `tracker_summary(row)` distinguishes `ok`, `no reply`, `none listed`; `read_shortlist()` rejects >2 MiB, non-dict candidate, mismatched observations length, non-dict chosen; `observation_age()` handles naive & multi-day timestamps.
  - `tests/test_checker_worker.py`: stale `WorkerTrial.terminate()` after worker restart leaves new worker alive; JSON `[]`/`123` (`TypeError`) cleanly closes corrupt worker; send error cleans `pending`; `close_proc()` timeout→`kill()` fallback; `identify()` works through worker without extra subprocess.
  - `tests/test_comparison.py`: duplicate HTTPS metadata error keeps working magnet sample with `metadata_warning`; `cancel_event` stops scheduling and preserves completed partial rows; verify `field_reference` and `metadata_probe` import cleanly without `tkinter`.
- [ ] **Step 2: Run tests to verify failure**.
- [ ] **Step 3: Create `thc/` headless modules and update `scripts/metadata_probe.py` (using `cacheutil`-matching symlink-safe atomic write + eviction) and `scripts/field_reference.py`**.
- [ ] **Step 4: Run `python -B -m unittest discover -s tests -p "test_*.py"` → PASS** (wait for Task 9 for updated UI tests).
- [ ] **Step 5: Commit** `refactor(python): extract headless thc modules and harden worker IPC`.

---

### Task 9: Thin Tkinter `thc/ui.py`, Fix `previous_observation` Bugs & UX Polish

**Files:**
- Create: `thc/ui.py`
- Modify: `companion.py` (thin launcher + clean re-exports)
- Modify: `tests/test_shortlist.py`, `tests/test_companion.py`
- Modify: `scripts/live_smoke.py`, `scripts/comparison_timing.py`, `scripts/ui_timing.py` (migrate off removed `start_session`, use `CheckerWorker`)

**Interfaces:**
- Consumes: `thc.paths`, `thc.qbt_client`, `thc.ranking`, `thc.shortlist`, `thc.worker_client`
- Produces: Polished Tkinter `Window` with vertical scrollbar, `<Return>` search binding, busy-state button disabling + active **Cancel** button, scrollable `Toplevel` **Inspect files** dialog, human-readable sizes, separate **Tracker** column, fixed `previous_observation` display/save bugs, async login on background thread (`AuthError` vs connection error), safe `Window.verify()` (`self.used = True` only after network guard passes & trial begins), single render per tick, shortlist mutated only after `write_shortlist()` succeeds.

- [ ] **Step 1: Write failing tests in `tests/test_shortlist.py` and `tests/test_companion.py`**
  - Real-widget `open_shortlist()` → `recheck_alternatives()` test with a mock `compare_candidates` that **preserves `"previous_observation"` on input rows**: assert rendered table shows **fresh** `transfer`/`availability` text (NOT `"Previous check ..."`), AND `save_shortlist()` writes fresh `report`/`trial`/`error` (NOT stale values).
  - Test `Window.search()` distinguishes `AuthError` (prompts login) from connection refused (shows connection error, no login prompt).
  - Test `Window.verify()` keeps retry possible if `check_network()` fails before a trial starts, and keeps `self.used = True` if cancelled mid-trial.
  - Ensure all Tk test teardowns cleanly destroy widgets without emitting `RuntimeError: main thread is not in main loop`.
- [ ] **Step 2: Run `python -B -m unittest tests/test_shortlist.py tests/test_companion.py` → FAIL**.
- [ ] **Step 3: Implement `thc/ui.py`, slim `companion.py`, and migrate `scripts/` callers off `start_session`**.
- [ ] **Step 4: Run full Python test suite** (`python -B -m unittest discover -s tests -p "test_*.py" -v`) → Expected: ALL pass with zero Tk traceback warnings.
- [ ] **Step 5: Commit** `fix(ui): resolve previous_observation bugs, extract thc/ui.py, and polish UX`.

---

### Task 10: Harness Bug Fixes, Documentation Update & Final Verification

**Files:**
- Modify: `scripts/field_reference.py` (`if 2 in pieces:` before timeout break, case-insensitive hash compare, dynamic count error message, separate `sync/torrentPeers` failure from `"no observed connection"`)
- Modify: `scripts/live_smoke.py` (guard `observations` index bounds)
- Modify: `scripts/benchmark.py` (consistent `highest_listed` `decision_seconds` + `staging_s`, live-metadata `reference_budget_issue` check, surface `tracker_scrape` summary metric)
- Modify: `scripts/ui_timing.py` (restore monkeypatched `prepare_candidate` in `finally`)
- Modify: `README.md` (document new layout, `THC_CACHE_DIR`, warm DHT + read-only tracker scrape + 24-peer cap + 12 s hard cap, Cancel button, and manual warm-profile `n >= 20` 1 MiB/s benchmark command including tracker-scrape and "add top 2" baseline guidance + online `go.mod` upgrade note).

- [ ] **Step 1: Write/update targeted tests in `tests/test_reference_telemetry.py` and `tests/test_benchmark.py`** for the `field_reference.py` timeout-vs-completion edge case, case-insensitive hash match, and `sync/torrentPeers` failure wording.
- [ ] **Step 2: Apply the 4 harness fixes and update `README.md`**.
- [ ] **Step 3: Run full verification across the entire repository:**
  - `go vet ./...`
  - `go test ./...`
  - `go build -o healthchecker.exe ./cmd/healthchecker`
  - `python -B -m unittest discover -s tests -p "test_*.py" -v`
  - `python -B -c "import thc.paths, thc.qbt_client, thc.ranking, thc.shortlist, thc.worker_client; print('headless ok')"`
  - `git status` & `git log --oneline`
  - Verify `plugin/healthchecker.exe` is gone and no untracked stray files remain.
- [ ] **Step 4: Commit** `docs: fix harness edge cases and update README for v2`.
