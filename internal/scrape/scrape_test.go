package scrape

import (
	"context"
	"encoding/binary"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"net/url"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/anacrolix/torrent/bencode"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/bencodeguard"
)

func testLoopbackOptions() options {
	opts := defaultOptions()
	opts.allowNonPublic = true
	opts.dialPublic = (&net.Dialer{}).DialContext
	opts.lookupNetIP = func(ctx context.Context, network, host string) ([]netip.Addr, error) {
		if addr, err := netip.ParseAddr(host); err == nil {
			return []netip.Addr{addr}, nil
		}
		return net.DefaultResolver.LookupNetIP(ctx, network, host)
	}
	return opts
}

func testHash() [20]byte {
	// Include space (0x20), '&', '%', and high bytes to verify raw binary percent-encoding.
	return [20]byte{0x01, 0x20, '&', '%', 0x7f, 0x80, 0xfe, 0xff, 'a', 'b', 'c', 'd', 'e', 'f', '0', '1', '2', '3', '4', '5'}
}

func startMockUDPTracker(t *testing.T, handler func(conn net.PacketConn, addr net.Addr, pkt []byte, announceSeen *atomic.Bool)) (string, *atomic.Bool) {
	t.Helper()
	pc, err := net.ListenPacket("udp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	var announceSeen atomic.Bool
	done := make(chan struct{})
	go func() {
		defer close(done)
		buf := make([]byte, 2048)
		for {
			n, addr, err := pc.ReadFrom(buf)
			if err != nil {
				return
			}
			pkt := append([]byte(nil), buf[:n]...)
			if len(pkt) >= 12 && binary.BigEndian.Uint32(pkt[8:12]) == 1 {
				announceSeen.Store(true)
			}
			handler(pc, addr, pkt, &announceSeen)
		}
	}()
	t.Cleanup(func() {
		_ = pc.Close()
		<-done
	})
	return "udp://" + pc.LocalAddr().String() + "/announce", &announceSeen
}

func TestUDPBEP15ScrapeSuccessAndZeroAnnounces(t *testing.T) {
	hash := testHash()
	const connID uint64 = 0x1122334455667788
	var connectSeen, scrapeSeen atomic.Bool

	trackerURL, announceSeen := startMockUDPTracker(t, func(pc net.PacketConn, addr net.Addr, pkt []byte, _ *atomic.Bool) {
		if len(pkt) == 16 && binary.BigEndian.Uint64(pkt[0:8]) == udpProtocolID && binary.BigEndian.Uint32(pkt[8:12]) == udpActionConnect {
			connectSeen.Store(true)
			resp := make([]byte, 16)
			binary.BigEndian.PutUint32(resp[0:4], udpActionConnect)
			copy(resp[4:8], pkt[12:16])
			binary.BigEndian.PutUint64(resp[8:16], connID)
			_, _ = pc.WriteTo(resp, addr)
			return
		}
		if len(pkt) == 36 && binary.BigEndian.Uint64(pkt[0:8]) == connID && binary.BigEndian.Uint32(pkt[8:12]) == udpActionScrape {
			var got [20]byte
			copy(got[:], pkt[16:36])
			if got != hash {
				t.Errorf("unexpected info hash in UDP scrape: %x != %x", got, hash)
				return
			}
			scrapeSeen.Store(true)
			resp := make([]byte, 20)
			binary.BigEndian.PutUint32(resp[0:4], udpActionScrape)
			copy(resp[4:8], pkt[12:16])
			binary.BigEndian.PutUint32(resp[8:12], 42)  // seeders
			binary.BigEndian.PutUint32(resp[12:16], 100) // completed
			binary.BigEndian.PutUint32(resp[16:20], 7)   // leechers
			_, _ = pc.WriteTo(resp, addr)
		}
	})

	res := scrapeWithOptions(context.Background(), hash, []string{trackerURL}, testLoopbackOptions())
	if announceSeen.Load() {
		t.Fatal("UDP scrape must never send action=1 (announce)")
	}
	if !connectSeen.Load() || !scrapeSeen.Load() {
		t.Fatalf("expected connect and scrape packets, got connect=%v scrape=%v", connectSeen.Load(), scrapeSeen.Load())
	}
	if res.Attempted != 1 || res.Responded != 1 {
		t.Fatalf("unexpected counts: %+v", res)
	}
	if res.BestSeeders != 42 || res.BestCompleted != 100 || res.BestLeechers != 7 {
		t.Fatalf("unexpected best stats: %+v", res)
	}
	if len(res.Trackers) != 1 || res.Trackers[0].Status != "ok" || res.Trackers[0].Seeders != 42 || res.Trackers[0].Completed != 100 || res.Trackers[0].Leechers != 7 {
		t.Fatalf("unexpected tracker entry: %+v", res.Trackers)
	}
}

func TestUDPMismatchedTxIDAndShortReply(t *testing.T) {
	hash := testHash()
	const connID uint64 = 0xabcdef0123456789

	t.Run("connect txID mismatch", func(t *testing.T) {
		u, announceSeen := startMockUDPTracker(t, func(pc net.PacketConn, addr net.Addr, pkt []byte, _ *atomic.Bool) {
			resp := make([]byte, 16)
			binary.BigEndian.PutUint32(resp[0:4], udpActionConnect)
			binary.BigEndian.PutUint32(resp[4:8], binary.BigEndian.Uint32(pkt[12:16])^1)
			binary.BigEndian.PutUint64(resp[8:16], connID)
			_, _ = pc.WriteTo(resp, addr)
		})
		res := scrapeWithOptions(context.Background(), hash, []string{u}, testLoopbackOptions())
		if announceSeen.Load() || res.Attempted != 1 || res.Responded != 0 || res.Trackers[0].Status != "error" {
			t.Fatalf("unexpected result: %+v announce=%v", res, announceSeen.Load())
		}
	})

	t.Run("scrape txID mismatch", func(t *testing.T) {
		u, announceSeen := startMockUDPTracker(t, func(pc net.PacketConn, addr net.Addr, pkt []byte, _ *atomic.Bool) {
			action := binary.BigEndian.Uint32(pkt[8:12])
			if action == udpActionConnect {
				resp := make([]byte, 16)
				binary.BigEndian.PutUint32(resp[0:4], udpActionConnect)
				copy(resp[4:8], pkt[12:16])
				binary.BigEndian.PutUint64(resp[8:16], connID)
				_, _ = pc.WriteTo(resp, addr)
				return
			}
			resp := make([]byte, 20)
			binary.BigEndian.PutUint32(resp[0:4], udpActionScrape)
			binary.BigEndian.PutUint32(resp[4:8], binary.BigEndian.Uint32(pkt[12:16])^0xff)
			binary.BigEndian.PutUint32(resp[8:12], 99)
			_, _ = pc.WriteTo(resp, addr)
		})
		res := scrapeWithOptions(context.Background(), hash, []string{u}, testLoopbackOptions())
		if announceSeen.Load() || res.Attempted != 1 || res.Responded != 0 || res.Trackers[0].Status != "error" {
			t.Fatalf("unexpected result: %+v announce=%v", res, announceSeen.Load())
		}
	})

	t.Run("short scrape reply", func(t *testing.T) {
		u, _ := startMockUDPTracker(t, func(pc net.PacketConn, addr net.Addr, pkt []byte, _ *atomic.Bool) {
			action := binary.BigEndian.Uint32(pkt[8:12])
			if action == udpActionConnect {
				resp := make([]byte, 16)
				binary.BigEndian.PutUint32(resp[0:4], udpActionConnect)
				copy(resp[4:8], pkt[12:16])
				binary.BigEndian.PutUint64(resp[8:16], connID)
				_, _ = pc.WriteTo(resp, addr)
				return
			}
			resp := make([]byte, 19)
			binary.BigEndian.PutUint32(resp[0:4], udpActionScrape)
			copy(resp[4:8], pkt[12:16])
			_, _ = pc.WriteTo(resp, addr)
		})
		res := scrapeWithOptions(context.Background(), hash, []string{u}, testLoopbackOptions())
		if res.Attempted != 1 || res.Responded != 0 || res.Trackers[0].Status != "error" {
			t.Fatalf("unexpected result: %+v", res)
		}
	})
}

func TestUDPTimeout(t *testing.T) {
	u, announceSeen := startMockUDPTracker(t, func(net.PacketConn, net.Addr, []byte, *atomic.Bool) {
		// Intentionally do not reply.
	})
	opts := testLoopbackOptions()
	opts.deadline = 150 * time.Millisecond
	start := time.Now()
	res := scrapeWithOptions(context.Background(), testHash(), []string{u}, opts)
	elapsed := time.Since(start)
	if announceSeen.Load() {
		t.Fatal("UDP announce sent")
	}
	if res.Attempted != 1 || res.Responded != 0 || res.Trackers[0].Status != "timeout" {
		t.Fatalf("unexpected result: %+v", res)
	}
	if elapsed > time.Second {
		t.Fatalf("UDP timeout took too long: %v", elapsed)
	}
}

func TestHTTPBEP48RewriteAndParse(t *testing.T) {
	hash := testHash()
	var gotPath, gotPasskey, gotRawQuery string
	var gotHash string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotPath = r.URL.Path
		gotRawQuery = r.URL.RawQuery
		q, err := url.ParseQuery(r.URL.RawQuery)
		if err != nil {
			t.Errorf("ParseQuery failed: %v", err)
		}
		gotPasskey = q.Get("passkey")
		gotHash = q.Get("info_hash")
		payload, err := bencode.Marshal(map[string]any{
			"files": map[string]any{
				string(hash[:]): map[string]any{
					"complete":   15,
					"incomplete": 4,
					"downloaded": 88,
				},
			},
		})
		if err != nil {
			t.Errorf("marshal failed: %v", err)
			return
		}
		_, _ = w.Write(payload)
	}))
	t.Cleanup(srv.Close)

	res := scrapeWithOptions(context.Background(), hash, []string{srv.URL + "/sub/announce?passkey=secret-token"}, testLoopbackOptions())
	if res.Attempted != 1 || res.Responded != 1 {
		t.Fatalf("unexpected counts: %+v", res)
	}
	wantRawQuery := "info_hash=" + escapeBinaryQuery(hash[:])
	if gotPath != "/sub/scrape" || gotPasskey != "" || gotRawQuery != wantRawQuery || gotHash != string(hash[:]) {
		t.Fatalf("unexpected HTTP request: path=%q rawQuery=%q wantRawQuery=%q passkey=%q hash=%x", gotPath, gotRawQuery, wantRawQuery, gotPasskey, []byte(gotHash))
	}
	if res.Trackers[0].URL != srv.URL+"/sub/announce" {
		t.Fatalf("expected query string stripped from Entry.URL, got %q", res.Trackers[0].URL)
	}
	if !strings.Contains(gotRawQuery, "%20") || strings.Contains(gotRawQuery, "+") {
		t.Fatalf("expected strict RFC 3986 percent-encoding for space byte, got rawQuery=%q", gotRawQuery)
	}
	if res.BestSeeders != 15 || res.BestLeechers != 4 || res.BestCompleted != 88 {
		t.Fatalf("unexpected best stats: %+v", res)
	}
}

func TestUDPRedactsQueryFromEntryURL(t *testing.T) {
	u, _ := startMockUDPTracker(t, func(net.PacketConn, net.Addr, []byte, *atomic.Bool) {})
	opts := testLoopbackOptions()
	opts.deadline = 50 * time.Millisecond
	res := scrapeWithOptions(context.Background(), testHash(), []string{u + "?passkey=secret"}, opts)
	if res.Attempted != 1 || res.Trackers[0].URL != u {
		t.Fatalf("expected redacted UDP Entry.URL %q, got %+v", u, res.Trackers)
	}
}

func TestHTTPSkipsInvalidAnnounceURLs(t *testing.T) {
	var hits atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits.Add(1)
		w.WriteHeader(http.StatusOK)
	}))
	t.Cleanup(srv.Close)

	bad := []string{
		srv.URL + "/foo/bar",
		srv.URL + "/announce/",
		srv.URL + "/announce/extra",
		srv.URL + "/announce.php",
		strings.Replace(srv.URL, "http://", "http://user:pass@", 1) + "/announce",
		srv.URL + "/announce#frag",
		srv.URL + "/announce\r\nX:1",
		"udp://tracker.example/announce",
		"ftp://tracker.example/announce",
	}
	res := scrapeWithOptions(context.Background(), testHash(), bad, testLoopbackOptions())
	if hits.Load() != 0 {
		t.Fatalf("invalid tracker URLs triggered %d HTTP hits", hits.Load())
	}
	if res.Attempted != 0 || res.Responded != 0 || len(res.Trackers) != 0 || res.Trackers == nil {
		t.Fatalf("unexpected result for skipped URLs: %+v", res)
	}
}

func TestHTTPBlocksHTTPSDowngradeAndRedirectLimit(t *testing.T) {
	hash := testHash()
	var httpTargetHits atomic.Int32
	plainTarget := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		httpTargetHits.Add(1)
		payload, _ := bencode.Marshal(map[string]any{
			"files": map[string]any{string(hash[:]): map[string]any{"complete": 9}},
		})
		_, _ = w.Write(payload)
	}))
	t.Cleanup(plainTarget.Close)

	var tlsSrv *httptest.Server
	tlsSrv = httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/downgrade/scrape":
			http.Redirect(w, r, plainTarget.URL+"/scrape", http.StatusFound)
		case "/hop0/scrape":
			http.Redirect(w, r, tlsSrv.URL+"/hop1/scrape", http.StatusFound)
		case "/hop1/scrape":
			http.Redirect(w, r, tlsSrv.URL+"/hop2/scrape", http.StatusFound)
		case "/hop2/scrape":
			http.Redirect(w, r, tlsSrv.URL+"/hop3/scrape", http.StatusFound)
		case "/hop3/scrape":
			payload, _ := bencode.Marshal(map[string]any{
				"files": map[string]any{string(hash[:]): map[string]any{"complete": 3}},
			})
			_, _ = w.Write(payload)
		case "/too-many0/scrape":
			http.Redirect(w, r, tlsSrv.URL+"/too-many1/scrape", http.StatusFound)
		case "/too-many1/scrape":
			http.Redirect(w, r, tlsSrv.URL+"/too-many2/scrape", http.StatusFound)
		case "/too-many2/scrape":
			http.Redirect(w, r, tlsSrv.URL+"/too-many3/scrape", http.StatusFound)
		case "/too-many3/scrape":
			http.Redirect(w, r, tlsSrv.URL+"/too-many4/scrape", http.StatusFound)
		case "/too-many4/scrape":
			payload, _ := bencode.Marshal(map[string]any{
				"files": map[string]any{string(hash[:]): map[string]any{"complete": 4}},
			})
			_, _ = w.Write(payload)
		default:
			http.NotFound(w, r)
		}
	}))
	t.Cleanup(tlsSrv.Close)

	opts := testLoopbackOptions()
	opts.tlsClientConfig = tlsSrv.Client().Transport.(*http.Transport).TLSClientConfig.Clone()

	t.Run("https to http downgrade blocked", func(t *testing.T) {
		res := scrapeWithOptions(context.Background(), hash, []string{tlsSrv.URL + "/downgrade/announce"}, opts)
		if httpTargetHits.Load() != 0 {
			t.Fatalf("HTTPS->HTTP downgrade reached plain HTTP target (%d hits)", httpTargetHits.Load())
		}
		if res.Attempted != 1 || res.Responded != 0 || res.Trackers[0].Status != "rejected" {
			t.Fatalf("expected rejected downgrade, got %+v", res)
		}
	})

	t.Run("3 redirects allowed", func(t *testing.T) {
		res := scrapeWithOptions(context.Background(), hash, []string{tlsSrv.URL + "/hop0/announce"}, opts)
		if res.Attempted != 1 || res.Responded != 1 || res.BestSeeders != 3 {
			t.Fatalf("expected 3 redirects to succeed, got %+v", res)
		}
	})

	t.Run("4 redirects blocked", func(t *testing.T) {
		res := scrapeWithOptions(context.Background(), hash, []string{tlsSrv.URL + "/too-many0/announce"}, opts)
		if res.Attempted != 1 || res.Responded != 0 || res.Trackers[0].Status != "rejected" {
			t.Fatalf("expected 4th redirect rejected, got %+v", res)
		}
	})
}

func TestHTTPRedirectHardening(t *testing.T) {
	hash := testHash()
	var crossHits, announceHits atomic.Int32
	crossSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		crossHits.Add(1)
		payload, _ := bencode.Marshal(map[string]any{
			"files": map[string]any{string(hash[:]): map[string]any{"complete": 9}},
		})
		_, _ = w.Write(payload)
	}))
	t.Cleanup(crossSrv.Close)

	var srv *httptest.Server
	srv = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/to-announce/scrape":
			http.Redirect(w, r, srv.URL+"/target/announce", http.StatusFound)
		case "/target/announce":
			announceHits.Add(1)
			w.WriteHeader(http.StatusOK)
		case "/cross-host/scrape":
			http.Redirect(w, r, crossSrv.URL+"/scrape", http.StatusFound)
		case "/with-frag/scrape":
			w.Header().Set("Location", srv.URL+"/ok/scrape#frag")
			w.WriteHeader(http.StatusFound)
		default:
			http.NotFound(w, r)
		}
	}))
	t.Cleanup(srv.Close)

	opts := testLoopbackOptions()
	for _, path := range []string{"/to-announce/announce", "/cross-host/announce", "/with-frag/announce"} {
		res := scrapeWithOptions(context.Background(), hash, []string{srv.URL + path}, opts)
		if res.Attempted != 1 || res.Responded != 0 || res.Trackers[0].Status != "rejected" {
			t.Fatalf("expected redirect %s rejected, got %+v", path, res)
		}
	}
	if crossHits.Load() != 0 || announceHits.Load() != 0 {
		t.Fatalf("blocked redirects hit target: cross=%d announce=%d", crossHits.Load(), announceHits.Load())
	}

	origReq, _ := http.NewRequest(http.MethodGet, "https://tracker.example/scrape", nil)
	for _, tc := range []struct {
		name    string
		target  string
		rawPath string
	}{
		{"invalid port", "https://tracker.example:99999/scrape", ""},
		{"zero port", "https://tracker.example:0/scrape", ""},
		{"different host", "https://other.example/scrape", ""},
		{"raw path not scrape", "https://tracker.example/scrape", "/%73crape"},
	} {
		req, _ := http.NewRequest(http.MethodGet, tc.target, nil)
		if tc.rawPath != "" {
			req.URL.RawPath = tc.rawPath
		}
		if err := checkRedirect(req, []*http.Request{origReq}); err != http.ErrUseLastResponse {
			t.Fatalf("checkRedirect(%s) = %v, want ErrUseLastResponse", tc.name, err)
		}
	}
}

func TestHTTPRejectsOversizedDeeplyNestedFailureAndNoData(t *testing.T) {
	hash := testHash()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/big/scrape":
			data, _ := bencode.Marshal(map[string]any{"pad": strings.Repeat("x", (64<<10)+10)})
			_, _ = w.Write(data)
		case "/deep/scrape":
			nested := strings.Repeat("l", 20) + "i1e" + strings.Repeat("e", 20)
			_, _ = io.WriteString(w, "d5:extra"+nested+"e")
		case "/fail/scrape":
			data, _ := bencode.Marshal(map[string]any{"failure reason": "unregistered"})
			_, _ = w.Write(data)
		case "/nodata/scrape":
			data, _ := bencode.Marshal(map[string]any{"files": map[string]any{}})
			_, _ = w.Write(data)
		default:
			http.NotFound(w, r)
		}
	}))
	t.Cleanup(srv.Close)

	opts := testLoopbackOptions()
	cases := []struct {
		path   string
		status string
	}{
		{"/big/announce", "rejected"},
		{"/deep/announce", "rejected"},
		{"/fail/announce", "error"},
		{"/nodata/announce", "no_data"},
	}
	for _, tc := range cases {
		t.Run(tc.path, func(t *testing.T) {
			res := scrapeWithOptions(context.Background(), hash, []string{srv.URL + tc.path}, opts)
			if res.Attempted != 1 || res.Responded != 0 || res.Trackers[0].Status != tc.status {
				t.Fatalf("path %s: want status %q, got %+v", tc.path, tc.status, res)
			}
		})
	}
}

func TestConcurrencyCapDedupAndMaxAggregation(t *testing.T) {
	hash := testHash()
	var mu sync.Mutex
	var active, maxActive int
	hits := make(map[string]int)

	stats := map[string][3]int{
		"/t1/scrape": {10, 50, 1},
		"/t2/scrape": {30, 5, 200},
		"/t3/scrape": {5, 2, 100},
		"/t4/scrape": {20, 40, 300},
		"/t5/scrape": {12, 8, 50},
		"/t6/scrape": {999, 999, 999},
		"/t7/scrape": {999, 999, 999},
		"/t8/scrape": {999, 999, 999},
	}

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		hits[r.URL.Path]++
		active++
		if active > maxActive {
			maxActive = active
		}
		mu.Unlock()
		time.Sleep(30 * time.Millisecond)
		mu.Lock()
		active--
		mu.Unlock()

		s := stats[r.URL.Path]
		payload, _ := bencode.Marshal(map[string]any{
			"files": map[string]any{
				string(hash[:]): map[string]any{
					"complete":   s[0],
					"incomplete": s[1],
					"downloaded": s[2],
				},
			},
		})
		_, _ = w.Write(payload)
	}))
	t.Cleanup(srv.Close)

	trackers := []string{
		srv.URL + "/t1/announce",
		strings.Replace(srv.URL, "http://", "HTTP://", 1) + "/t1/announce", // duplicate
		srv.URL + "/t2/announce",
		srv.URL + "/t3/announce",
		srv.URL + "/t4/announce",
		srv.URL + "/t5/announce",
		srv.URL + "/t6/announce",
		srv.URL + "/t7/announce",
		srv.URL + "/t8/announce",
	}

	res := scrapeWithOptions(context.Background(), hash, trackers, testLoopbackOptions())
	if res.Attempted != 5 || res.Responded != 5 {
		t.Fatalf("expected 5 attempted and 5 responded, got %+v", res)
	}
	if res.BestSeeders != 30 || res.BestLeechers != 50 || res.BestCompleted != 300 {
		t.Fatalf("unexpected max aggregation: %+v", res)
	}
	if hits["/t1/scrape"] != 1 || hits["/t6/scrape"] != 0 || hits["/t7/scrape"] != 0 || hits["/t8/scrape"] != 0 {
		t.Fatalf("dedup or cap failed, hits=%v", hits)
	}
	if maxActive < 2 {
		t.Fatalf("expected concurrent scraping, maxActive=%d", maxActive)
	}
}

func TestProductionScrapeRejectsNonPublicWithoutDialing(t *testing.T) {
	var httpHits atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		httpHits.Add(1)
	}))
	t.Cleanup(srv.Close)

	var udpHits atomic.Int32
	udpURL, _ := startMockUDPTracker(t, func(net.PacketConn, net.Addr, []byte, *atomic.Bool) {
		udpHits.Add(1)
	})

	res := Scrape(context.Background(), testHash(), []string{
		srv.URL + "/announce",
		udpURL,
	})
	if httpHits.Load() != 0 || udpHits.Load() != 0 {
		t.Fatalf("production Scrape dialed non-public tracker: http=%d udp=%d", httpHits.Load(), udpHits.Load())
	}
	if res.Attempted != 2 || res.Responded != 0 {
		t.Fatalf("unexpected counts: %+v", res)
	}
	for _, entry := range res.Trackers {
		if entry.Status != "rejected" {
			t.Fatalf("expected rejected status for %s, got %q", entry.URL, entry.Status)
		}
	}

	// Ensure default bencode options remain tighter than global defaults.
	def := defaultOptions()
	if def.bencodeOpts.MaxBytes != 64<<10 || def.bencodeOpts.MaxDepth != 16 || def.bencodeOpts.MaxItems != 4096 || def.bencodeOpts.MaxStringLen != 64<<10 {
		t.Fatalf("unexpected bencodeguard options: %+v", def.bencodeOpts)
	}
	if bencodeguard.DefaultOptions().MaxBytes == def.bencodeOpts.MaxBytes {
		t.Fatal("expected scrape MaxBytes to be tighter than global DefaultOptions")
	}
}
