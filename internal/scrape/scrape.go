// Package scrape performs strict read-only BEP 15 (UDP) and BEP 48 (HTTP/HTTPS)
// tracker scrapes with SSRF protection, bounded responses, and zero announces.
package scrape

import (
	"context"
	"crypto/rand"
	"crypto/tls"
	"encoding/binary"
	"errors"
	"io"
	"math"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/anacrolix/torrent/bencode"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/bencodeguard"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/netutil"
)

const (
	maxDefaultTrackers = 5
	defaultDeadline    = 2500 * time.Millisecond
	defaultMaxBody     = 64 << 10 // 64 KiB
	maxRedirects       = 3

	udpProtocolID    uint64 = 0x41727101980
	udpActionConnect uint32 = 0
	udpActionScrape  uint32 = 2
	// Action 1 (announce) is intentionally never defined or sent.
)

// Entry reports the read-only scrape outcome for a single tracker URL.
type Entry struct {
	URL       string `json:"url"`
	Status    string `json:"status"`
	Seeders   int    `json:"seeders,omitempty"`
	Leechers  int    `json:"leechers,omitempty"`
	Completed int    `json:"completed,omitempty"`
	MS        int64  `json:"ms"`
}

// Result aggregates read-only scrape outcomes across up to 5 distinct trackers.
type Result struct {
	Attempted     int     `json:"attempted"`
	Responded     int     `json:"responded"`
	BestSeeders   int     `json:"best_seeders"`
	BestLeechers  int     `json:"best_leechers"`
	BestCompleted int     `json:"best_completed"`
	Trackers      []Entry `json:"trackers"`
}

type options struct {
	deadline        time.Duration
	maxTrackers     int
	allowNonPublic  bool
	dialPublic      func(ctx context.Context, network, addr string) (net.Conn, error)
	lookupNetIP     func(ctx context.Context, network, host string) ([]netip.Addr, error)
	tlsClientConfig *tls.Config
	maxBodyBytes    int
	bencodeOpts     bencodeguard.Options
}

func defaultOptions() options {
	bOpts := bencodeguard.DefaultOptions()
	bOpts.MaxBytes = defaultMaxBody
	bOpts.MaxDepth = 16
	bOpts.MaxStringLen = defaultMaxBody
	bOpts.MaxItems = 4096
	return options{
		deadline:     defaultDeadline,
		maxTrackers:  maxDefaultTrackers,
		dialPublic:   netutil.DialPublic,
		lookupNetIP:  net.DefaultResolver.LookupNetIP,
		maxBodyBytes: defaultMaxBody,
		bencodeOpts:  bOpts,
	}
}

func normalizeOptions(opts options) options {
	def := defaultOptions()
	if opts.deadline <= 0 {
		opts.deadline = def.deadline
	}
	if opts.maxTrackers <= 0 {
		opts.maxTrackers = def.maxTrackers
	}
	if opts.dialPublic == nil {
		opts.dialPublic = def.dialPublic
	}
	if opts.lookupNetIP == nil {
		opts.lookupNetIP = def.lookupNetIP
	}
	if opts.maxBodyBytes <= 0 {
		opts.maxBodyBytes = def.maxBodyBytes
	}
	if opts.bencodeOpts == (bencodeguard.Options{}) {
		opts.bencodeOpts = def.bencodeOpts
	}
	return opts
}

// Scrape queries up to 5 distinct eligible trackers concurrently using read-only
// BEP 15 UDP or BEP 48 HTTP/HTTPS scrape requests. It never sends an announce.
func Scrape(ctx context.Context, infoHash [20]byte, trackers []string) Result {
	return scrapeWithOptions(ctx, infoHash, trackers, defaultOptions())
}

type preparedTracker struct {
	original  string
	scheme    string
	host      string
	port      int
	scrapeURL *url.URL
	key       string
}

func scrapeWithOptions(ctx context.Context, infoHash [20]byte, trackers []string, opts options) Result {
	opts = normalizeOptions(opts)

	seen := make(map[string]struct{}, opts.maxTrackers)
	selected := make([]preparedTracker, 0, min(len(trackers), opts.maxTrackers))
	for _, raw := range trackers {
		pt, ok := prepareTracker(raw)
		if !ok {
			continue
		}
		if _, dup := seen[pt.key]; dup {
			continue
		}
		seen[pt.key] = struct{}{}
		selected = append(selected, pt)
		if len(selected) == opts.maxTrackers {
			break
		}
	}

	result := Result{
		Attempted: len(selected),
		Trackers:  make([]Entry, len(selected)),
	}
	if len(selected) == 0 {
		return result
	}

	scrapeCtx, cancel := context.WithTimeout(ctx, opts.deadline)
	defer cancel()

	transport := &http.Transport{
		DialContext:            opts.dialPublic,
		TLSHandshakeTimeout:    3 * time.Second,
		ResponseHeaderTimeout:  3 * time.Second,
		DisableCompression:     true,
		DisableKeepAlives:      true,
		MaxResponseHeaderBytes: 32768,
		TLSClientConfig:        opts.tlsClientConfig,
	}
	defer transport.CloseIdleConnections()
	client := &http.Client{
		Transport:     transport,
		CheckRedirect: checkRedirect,
	}

	var wg sync.WaitGroup
	wg.Add(len(selected))
	for i, pt := range selected {
		go func(idx int, tracker preparedTracker) {
			defer wg.Done()
			start := time.Now()
			var status string
			var seeders, leechers, completed int
			if tracker.scheme == "udp" {
				status, seeders, leechers, completed = scrapeUDP(scrapeCtx, infoHash, tracker, opts)
			} else {
				status, seeders, leechers, completed = scrapeHTTP(scrapeCtx, client, infoHash, tracker, opts)
			}
			entry := Entry{
				URL:    tracker.original,
				Status: status,
				MS:     time.Since(start).Milliseconds(),
			}
			if status == "ok" {
				entry.Seeders = seeders
				entry.Leechers = leechers
				entry.Completed = completed
			}
			result.Trackers[idx] = entry
		}(i, pt)
	}
	wg.Wait()

	for _, entry := range result.Trackers {
		if entry.Status != "ok" {
			continue
		}
		result.Responded++
		if entry.Seeders > result.BestSeeders {
			result.BestSeeders = entry.Seeders
		}
		if entry.Leechers > result.BestLeechers {
			result.BestLeechers = entry.Leechers
		}
		if entry.Completed > result.BestCompleted {
			result.BestCompleted = entry.Completed
		}
	}
	return result
}

func prepareTracker(raw string) (preparedTracker, bool) {
	if hasControlChar(raw) {
		return preparedTracker{}, false
	}
	raw = strings.TrimSpace(raw)
	if raw == "" || strings.Contains(raw, "#") {
		return preparedTracker{}, false
	}
	u, err := url.Parse(raw)
	if err != nil || !validBaseURL(u) {
		return preparedTracker{}, false
	}
	scheme := strings.ToLower(u.Scheme)
	switch scheme {
	case "udp":
		port, ok := parsePort(u.Port())
		if !ok {
			return preparedTracker{}, false
		}
		return preparedTracker{
			original: redactTrackerURL(u),
			scheme:   "udp",
			host:     u.Hostname(),
			port:     port,
			key:      canonicalTrackerKey(u),
		}, true
	case "http", "https":
		if u.Port() != "" {
			if _, ok := parsePort(u.Port()); !ok {
				return preparedTracker{}, false
			}
		}
		scrapeURL, ok := deriveHTTPScrapeURL(u)
		if !ok {
			return preparedTracker{}, false
		}
		return preparedTracker{
			original:  redactTrackerURL(u),
			scheme:    scheme,
			scrapeURL: scrapeURL,
			key:       canonicalTrackerKey(u),
		}, true
	default:
		return preparedTracker{}, false
	}
}

func redactTrackerURL(u *url.URL) string {
	clean := *u
	clean.RawQuery = ""
	clean.ForceQuery = false
	clean.Fragment = ""
	return clean.String()
}

func deriveHTTPScrapeURL(u *url.URL) (*url.URL, bool) {
	idx := strings.LastIndexByte(u.Path, '/')
	if idx < 0 || u.Path[idx+1:] != "announce" {
		return nil, false
	}
	out := *u
	out.Path = u.Path[:idx+1] + "scrape"
	out.RawQuery = ""
	out.ForceQuery = false
	if u.RawPath != "" {
		rawIdx := strings.LastIndexByte(u.RawPath, '/')
		if rawIdx < 0 || u.RawPath[rawIdx+1:] != "announce" {
			return nil, false
		}
		out.RawPath = u.RawPath[:rawIdx+1] + "scrape"
	}
	if !validHTTPURL(&out) {
		return nil, false
	}
	return &out, true
}

func canonicalTrackerKey(u *url.URL) string {
	key := strings.ToLower(u.Scheme) + "://" + strings.ToLower(u.Host) + u.EscapedPath()
	if u.ForceQuery || u.RawQuery != "" {
		key += "?" + u.RawQuery
	}
	return key
}

func validBaseURL(u *url.URL) bool {
	if u == nil || u.Opaque != "" || u.Hostname() == "" || u.User != nil || u.Fragment != "" {
		return false
	}
	return !hasControlChar(u.String()) &&
		!hasControlChar(u.Host) &&
		!hasControlChar(u.Path) &&
		!hasControlChar(u.RawPath) &&
		!hasControlChar(u.RawQuery) &&
		!hasControlChar(u.Opaque)
}

func validHTTPURL(u *url.URL) bool {
	if !validBaseURL(u) {
		return false
	}
	scheme := strings.ToLower(u.Scheme)
	return scheme == "http" || scheme == "https"
}

func hasTrailingScrape(p string) bool {
	idx := strings.LastIndexByte(p, '/')
	return idx >= 0 && p[idx+1:] == "scrape"
}

func checkRedirect(req *http.Request, via []*http.Request) error {
	if req.Method != http.MethodGet || len(via) == 0 || len(via) > maxRedirects || !validHTTPURL(req.URL) {
		return http.ErrUseLastResponse
	}
	if req.Response != nil && strings.Contains(req.Response.Header.Get("Location"), "#") {
		return http.ErrUseLastResponse
	}
	if port := req.URL.Port(); port != "" {
		if _, ok := parsePort(port); !ok {
			return http.ErrUseLastResponse
		}
	}
	if !hasTrailingScrape(req.URL.Path) {
		return http.ErrUseLastResponse
	}
	if req.URL.RawPath != "" && !hasTrailingScrape(req.URL.RawPath) {
		return http.ErrUseLastResponse
	}
	if via[0].URL == nil || !strings.EqualFold(req.URL.Host, via[0].URL.Host) {
		return http.ErrUseLastResponse
	}
	for _, prev := range via {
		if prev.URL != nil && strings.EqualFold(prev.URL.Scheme, "https") && !strings.EqualFold(req.URL.Scheme, "https") {
			return http.ErrUseLastResponse
		}
	}
	return nil
}

func parsePort(s string) (int, bool) {
	if s == "" {
		return 0, false
	}
	for i := 0; i < len(s); i++ {
		if s[i] < '0' || s[i] > '9' {
			return 0, false
		}
	}
	p, err := strconv.Atoi(s)
	if err != nil || p < 1 || p > 65535 {
		return 0, false
	}
	return p, true
}

func hasControlChar(s string) bool {
	for i := 0; i < len(s); i++ {
		if s[i] < 0x20 || s[i] == 0x7f {
			return true
		}
	}
	return false
}

func randomUint32() (uint32, error) {
	var b [4]byte
	if _, err := rand.Read(b[:]); err != nil {
		return 0, err
	}
	return binary.BigEndian.Uint32(b[:]), nil
}

func scrapeUDP(ctx context.Context, infoHash [20]byte, pt preparedTracker, opts options) (string, int, int, int) {
	ips, err := opts.lookupNetIP(ctx, "ip", pt.host)
	if err != nil {
		if isTimeoutErr(err) || isTimeoutErr(ctx.Err()) {
			return "timeout", 0, 0, 0
		}
		return "error", 0, 0, 0
	}

	targets := make([]netip.Addr, 0, len(ips))
	for _, ip := range ips {
		ip = ip.Unmap()
		if !ip.IsValid() {
			continue
		}
		if !opts.allowNonPublic && !netutil.IsPublicUnicast(ip) {
			continue
		}
		targets = append(targets, ip)
	}
	if len(targets) == 0 {
		return "rejected", 0, 0, 0
	}

	dialer := &net.Dialer{}
	var conn net.Conn
	for _, ip := range targets {
		if ctx.Err() != nil {
			break
		}
		target := netip.AddrPortFrom(ip, uint16(pt.port)).String()
		c, dialErr := dialer.DialContext(ctx, "udp", target)
		if dialErr == nil {
			conn = c
			break
		}
	}
	if conn == nil {
		if isTimeoutErr(ctx.Err()) {
			return "timeout", 0, 0, 0
		}
		return "error", 0, 0, 0
	}
	defer conn.Close()

	if deadline, ok := ctx.Deadline(); ok {
		_ = conn.SetDeadline(deadline)
	}
	stopCancel := context.AfterFunc(ctx, func() {
		_ = conn.SetDeadline(time.Now())
	})
	defer stopCancel()

	// Step 1: BEP 15 connect (action = 0).
	txID1, err := randomUint32()
	if err != nil {
		return "error", 0, 0, 0
	}
	var connectReq [16]byte
	binary.BigEndian.PutUint64(connectReq[0:8], udpProtocolID)
	binary.BigEndian.PutUint32(connectReq[8:12], udpActionConnect)
	binary.BigEndian.PutUint32(connectReq[12:16], txID1)
	if _, err := conn.Write(connectReq[:]); err != nil {
		if isTimeoutErr(err) || isTimeoutErr(ctx.Err()) {
			return "timeout", 0, 0, 0
		}
		return "error", 0, 0, 0
	}

	buf := make([]byte, 2048)
	n, err := conn.Read(buf)
	if err != nil {
		if isTimeoutErr(err) || isTimeoutErr(ctx.Err()) {
			return "timeout", 0, 0, 0
		}
		return "error", 0, 0, 0
	}
	if n < 16 || binary.BigEndian.Uint32(buf[0:4]) != udpActionConnect || binary.BigEndian.Uint32(buf[4:8]) != txID1 {
		return "error", 0, 0, 0
	}
	connID := binary.BigEndian.Uint64(buf[8:16])

	// Step 2: BEP 15 scrape (action = 2). Never send action = 1 (announce).
	txID2, err := randomUint32()
	if err != nil {
		return "error", 0, 0, 0
	}
	var scrapeReq [36]byte
	binary.BigEndian.PutUint64(scrapeReq[0:8], connID)
	binary.BigEndian.PutUint32(scrapeReq[8:12], udpActionScrape)
	binary.BigEndian.PutUint32(scrapeReq[12:16], txID2)
	copy(scrapeReq[16:36], infoHash[:])
	if _, err := conn.Write(scrapeReq[:]); err != nil {
		if isTimeoutErr(err) || isTimeoutErr(ctx.Err()) {
			return "timeout", 0, 0, 0
		}
		return "error", 0, 0, 0
	}

	n, err = conn.Read(buf)
	if err != nil {
		if isTimeoutErr(err) || isTimeoutErr(ctx.Err()) {
			return "timeout", 0, 0, 0
		}
		return "error", 0, 0, 0
	}
	if n < 20 || binary.BigEndian.Uint32(buf[0:4]) != udpActionScrape || binary.BigEndian.Uint32(buf[4:8]) != txID2 {
		return "error", 0, 0, 0
	}

	seeders := int32(binary.BigEndian.Uint32(buf[8:12]))
	completed := int32(binary.BigEndian.Uint32(buf[12:16]))
	leechers := int32(binary.BigEndian.Uint32(buf[16:20]))
	if seeders < 0 || completed < 0 || leechers < 0 {
		return "error", 0, 0, 0
	}
	return "ok", int(seeders), int(leechers), int(completed)
}

type httpScrapeResponse struct {
	FailureReason string                        `bencode:"failure reason"`
	Files         map[string]httpScrapeFileInfo `bencode:"files"`
}

type httpScrapeFileInfo struct {
	Complete   *int64 `bencode:"complete"`
	Incomplete *int64 `bencode:"incomplete"`
	Downloaded *int64 `bencode:"downloaded"`
}

func scrapeHTTP(ctx context.Context, client *http.Client, infoHash [20]byte, pt preparedTracker, opts options) (string, int, int, int) {
	u := *pt.scrapeURL
	encodedHash := "info_hash=" + escapeBinaryQuery(infoHash[:])
	if u.RawQuery != "" {
		u.RawQuery += "&" + encodedHash
	} else {
		u.RawQuery = encodedHash
	}

	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u.String(), nil)
	if err != nil {
		return "invalid_url", 0, 0, 0
	}
	req.Header.Set("Accept-Encoding", "identity")

	resp, err := client.Do(req)
	if err != nil {
		if isTimeoutErr(err) || isTimeoutErr(ctx.Err()) {
			return "timeout", 0, 0, 0
		}
		if strings.Contains(err.Error(), "no public unicast address") {
			return "rejected", 0, 0, 0
		}
		return "error", 0, 0, 0
	}
	defer resp.Body.Close()

	if resp.StatusCode >= 300 && resp.StatusCode < 400 {
		return "rejected", 0, 0, 0
	}
	if resp.StatusCode != http.StatusOK {
		return "error", 0, 0, 0
	}
	if enc := strings.TrimSpace(resp.Header.Get("Content-Encoding")); enc != "" && !strings.EqualFold(enc, "identity") {
		return "rejected", 0, 0, 0
	}

	body, err := io.ReadAll(io.LimitReader(resp.Body, int64(opts.maxBodyBytes)+1))
	if err != nil {
		if isTimeoutErr(err) || isTimeoutErr(ctx.Err()) {
			return "timeout", 0, 0, 0
		}
		return "error", 0, 0, 0
	}
	if len(body) > opts.maxBodyBytes {
		return "rejected", 0, 0, 0
	}
	if err := bencodeguard.Validate(body, opts.bencodeOpts); err != nil {
		return "rejected", 0, 0, 0
	}

	var decoded httpScrapeResponse
	if err := bencode.Unmarshal(body, &decoded); err != nil {
		return "rejected", 0, 0, 0
	}
	if decoded.FailureReason != "" {
		return "error", 0, 0, 0
	}
	info, ok := decoded.Files[string(infoHash[:])]
	if !ok || (info.Complete == nil && info.Incomplete == nil && info.Downloaded == nil) {
		return "no_data", 0, 0, 0
	}

	seeders, ok := nonNegInt(info.Complete)
	if !ok {
		return "rejected", 0, 0, 0
	}
	leechers, ok := nonNegInt(info.Incomplete)
	if !ok {
		return "rejected", 0, 0, 0
	}
	completed, ok := nonNegInt(info.Downloaded)
	if !ok {
		return "rejected", 0, 0, 0
	}
	return "ok", seeders, leechers, completed
}

func nonNegInt(v *int64) (int, bool) {
	if v == nil {
		return 0, true
	}
	if *v < 0 || *v > math.MaxInt {
		return 0, false
	}
	return int(*v), true
}

func escapeBinaryQuery(b []byte) string {
	const hexDigits = "0123456789ABCDEF"
	var out strings.Builder
	out.Grow(len(b) * 3)
	for _, c := range b {
		if (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-' || c == '.' || c == '_' || c == '~' {
			out.WriteByte(c)
			continue
		}
		out.WriteByte('%')
		out.WriteByte(hexDigits[c>>4])
		out.WriteByte(hexDigits[c&0x0f])
	}
	return out.String()
}

func isTimeoutErr(err error) bool {
	if err == nil {
		return false
	}
	if errors.Is(err, context.DeadlineExceeded) {
		return true
	}
	var ne net.Error
	return errors.As(err, &ne) && ne.Timeout()
}
