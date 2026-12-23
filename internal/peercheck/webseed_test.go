package peercheck

import (
	"context"
	"crypto/sha1"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/torrent-healthchecker/torrent-healthchecker/internal/netutil"
)

func localTestDial(ctx context.Context, addr string) (net.Conn, error) {
	return (&net.Dialer{}).DialContext(ctx, "tcp", addr)
}

func TestVerificationFallbackSharesDeadlineAndBudget(t *testing.T) {
	digest := sha1.Sum([]byte("data"))
	meta := Metadata{4, 4, digest[:]}
	for _, mode := range []string{"early failure", "cancelled", "payload requested", "deadline"} {
		t.Run(mode, func(t *testing.T) {
			var gets atomic.Int32
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
				if mode == "deadline" {
					<-req.Context().Done()
					return
				}
				if req.Method == "HEAD" {
					return
				}
				gets.Add(1)
				w.Header().Set("Content-Range", "bytes 0-3/4")
				w.WriteHeader(206)
				fmt.Fprint(w, "data")
			}))
			defer server.Close()
			ctx, cancel := context.WithTimeout(context.Background(), 200*time.Millisecond)
			defer cancel()
			report := Report{}
			if mode == "cancelled" {
				cancel()
			}
			if mode == "early failure" || mode == "payload requested" {
				listener, err := net.Listen("tcp", "127.0.0.1:0")
				if err != nil {
					t.Fatal(err)
				}
				defer listener.Close()
				done := make(chan struct{})
				go func() {
					defer close(done)
					c, err := listener.Accept()
					if err != nil {
						return
					}
					defer c.Close()
					c.SetDeadline(time.Now().Add(time.Second))
					if mode == "early failure" {
						return
					}
					var hello [68]byte
					if _, err := io.ReadFull(c, hello[:]); err != nil {
						return
					}
					hello[48] ^= 1
					c.Write(hello[:])
					sendFrame(c, []byte{5, 128})
					frame(c, 1)
					frame(c, 1)
					sendFrame(c, []byte{1})
					frame(c, 13)
				}()
				report.sources = []source{{listener.Addr().String(), []byte{128}}}
				defer func() { listener.Close(); <-done }()
			}
			started := time.Now()
			trial := report.verifyWithWebSeeds(ctx, [20]byte{}, meta, []string{server.URL}, server.Client(), localTestDial)
			if trial.Requested > 4 || trial.Received > 4 || time.Since(started) > time.Second {
				t.Fatal(trial)
			}
			if mode == "early failure" {
				if trial.Status != "piece verified" || trial.Source != "web seed" || trial.Requested != 4 || trial.Received != 4 || gets.Load() != 1 {
					t.Fatal(trial, gets.Load())
				}
			} else if trial.Status == "piece verified" || gets.Load() != 0 {
				t.Fatal(trial, gets.Load())
			}
			if mode == "payload requested" && trial.Requested != 4 {
				t.Fatal(trial)
			}
		})
	}
}

func TestWebSeedPiece(t *testing.T) {
	hash := sha1.Sum([]byte("data"))
	for _, mode := range []string{"valid", "corrupt", "ignored range", "wrong range", "short"} {
		t.Run(mode, func(t *testing.T) {
			count := 0
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Method == "HEAD" {
					return
				}
				count++
				if r.Header.Get("Range") != "bytes=0-3" {
					t.Error("wrong request range")
				}
				if mode == "ignored range" {
					w.WriteHeader(200)
					return
				}
				interval := "bytes 0-3/4"
				if mode == "wrong range" {
					interval = "bytes 1-4/5"
				}
				w.Header().Set("Content-Range", interval)
				if mode == "short" {
					w.Header().Set("Content-Length", "4")
				}
				w.WriteHeader(206)
				switch mode {
				case "corrupt":
					fmt.Fprint(w, "oops")
				case "short":
					fmt.Fprint(w, "a")
				default:
					fmt.Fprint(w, "data")
				}
			}))
			defer server.Close()
			trial := webPiece(context.Background(), server.Client(), server.URL, Metadata{4, 4, hash[:]})
			if (trial.Status == "piece verified") != (mode == "valid") || trial.Source != "web seed" || trial.Requested != 4 || count != 1 {
				t.Fatal(trial, count)
			}
			wantReceived := 0
			if mode == "valid" || mode == "corrupt" {
				wantReceived = 4
			}
			if mode == "short" {
				wantReceived = 1
			}
			if trial.Received != wantReceived {
				t.Fatalf("received %d expected %d", trial.Received, wantReceived)
			}
		})
	}
}
func TestSeedConstraints(t *testing.T) {
	if got := SingleFileSeed([]string{"file:///local", "https://mirror.example/path/"}, "file x"); got != "https://mirror.example/path/file%20x" {
		t.Fatal(got)
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	hash := sha1.Sum([]byte("a"))
	trial := webPiece(ctx, http.DefaultClient, "https://example.org", Metadata{1, 1, hash[:]})
	if trial.Status == "piece verified" || trial.Requested != 0 {
		t.Fatal(trial)
	}
	trial = webPiece(ctx, http.DefaultClient, "https://example.org", Metadata{maxPiece + 1, maxPiece + 1, hash[:]})
	if trial.Status != "trial unavailable" || trial.Requested != 0 {
		t.Fatal(trial)
	}
	if _, err := netutil.DialPublic(context.Background(), "tcp", "127.0.0.1:80"); err == nil {
		t.Fatal("loopback accepted")
	}
}

func TestSingleFileSeedsAndControlCharRejection(t *testing.T) {
	seeds := []string{
		"file:///local",
		"https://mirror.example/path/\r\nX-Injected: 1",
		"https://mirror1.example/dir/",
		"https://MIRROR1.EXAMPLE/dir/",
		"https://mirror2.example/file.bin",
		"http://mirror3.example/file.bin",
		"https://mirror4.example/file.bin",
	}
	got := SingleFileSeeds(seeds, "file x", 0)
	want := []string{
		"https://mirror1.example/dir/file%20x",
		"https://mirror2.example/file.bin",
		"http://mirror3.example/file.bin",
	}
	if strings.Join(got, "|") != strings.Join(want, "|") {
		t.Fatalf("got %v want %v", got, want)
	}
	if first := SingleFileSeed(seeds, "file x"); first != want[0] {
		t.Fatalf("SingleFileSeed got %q want %q", first, want[0])
	}
	for _, bad := range []string{
		"https://example.com/\x00file",
		"https://example.com/\nfile",
		"https://example.com/\x1ffile",
		"https://example.com/\x7ffile",
	} {
		u := &url.URL{Scheme: "https", Host: "example.com", Path: strings.TrimPrefix(bad, "https://example.com")}
		if allowedSeed(u) {
			t.Fatalf("allowedSeed accepted control char URL %q", bad)
		}
	}
	if got := SingleFileSeeds([]string{"https://mirror.example/dir/"}, "bad\nname", 3); len(got) != 0 {
		t.Fatalf("expected control char name rejected, got %v", got)
	}
}

func TestCheckWebSeedRedirect(t *testing.T) {
	httpsReq, _ := http.NewRequest(http.MethodHead, "https://a.example/file", nil)
	httpsNext, _ := http.NewRequest(http.MethodHead, "https://b.example/file", nil)
	httpDowngrade, _ := http.NewRequest(http.MethodHead, "http://b.example/file", nil)
	getReq, _ := http.NewRequest(http.MethodGet, "https://b.example/file", nil)

	if err := checkWebSeedRedirect(httpsNext, []*http.Request{httpsReq}); err != nil {
		t.Fatalf("expected HTTPS->HTTPS allowed, got %v", err)
	}
	if err := checkWebSeedRedirect(httpDowngrade, []*http.Request{httpsReq}); !errors.Is(err, http.ErrUseLastResponse) {
		t.Fatalf("expected HTTPS->HTTP downgrade blocked, got %v", err)
	}
	if err := checkWebSeedRedirect(httpDowngrade, []*http.Request{httpsReq, httpsNext}); !errors.Is(err, http.ErrUseLastResponse) {
		t.Fatalf("expected multi-hop HTTPS->HTTPS->HTTP downgrade blocked, got %v", err)
	}
	if err := checkWebSeedRedirect(getReq, []*http.Request{httpsReq}); !errors.Is(err, http.ErrUseLastResponse) {
		t.Fatalf("expected non-HEAD redirect blocked, got %v", err)
	}
	via5 := []*http.Request{httpsReq, httpsReq, httpsReq, httpsReq, httpsReq}
	if err := checkWebSeedRedirect(httpsNext, via5); !errors.Is(err, http.ErrUseLastResponse) {
		t.Fatalf("expected >4 redirects blocked, got %v", err)
	}
	ctrlReq := &http.Request{Method: http.MethodHead, URL: &url.URL{Scheme: "https", Host: "b.example", Path: "/a\nb"}}
	if err := checkWebSeedRedirect(ctrlReq, []*http.Request{httpsReq}); !errors.Is(err, http.ErrUseLastResponse) {
		t.Fatalf("expected control char redirect blocked, got %v", err)
	}
}

func TestWebSeedFallbackPreservesBudgetFor4MiBPiece(t *testing.T) {
	payload := strings.Repeat("Z", maxPiece)
	digest := sha1.Sum([]byte(payload))
	meta := Metadata{Total: maxPiece, PieceLength: maxPiece, Hashes: digest[:]}

	var seed1Gets, seed2Gets, seed3Gets, seed4Gets atomic.Int32
	seed1 := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodHead {
			w.WriteHeader(http.StatusNotFound)
			return
		}
		seed1Gets.Add(1)
	}))
	defer seed1.Close()

	seed2 := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodHead {
			w.WriteHeader(http.StatusOK)
			return
		}
		seed2Gets.Add(1)
		w.Header().Set("Content-Encoding", "gzip")
		w.Header().Set("Content-Range", fmt.Sprintf("bytes 0-%d/%d", maxPiece-1, maxPiece))
		w.WriteHeader(http.StatusPartialContent)
	}))
	defer seed2.Close()

	seed3 := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodHead {
			w.WriteHeader(http.StatusOK)
			return
		}
		seed3Gets.Add(1)
		w.Header().Set("Content-Encoding", "identity")
		w.Header().Set("Content-Range", fmt.Sprintf("bytes 0-%d/%d", maxPiece-1, maxPiece))
		w.Header().Set("Content-Length", fmt.Sprintf("%d", maxPiece))
		w.WriteHeader(http.StatusPartialContent)
		io.WriteString(w, payload)
	}))
	defer seed3.Close()

	seed4 := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		seed4Gets.Add(1)
		w.WriteHeader(http.StatusOK)
	}))
	defer seed4.Close()

	// Also verify gzip alone returns explicit error with 0 requested / 0 received.
	gzipOnly := webPiece(context.Background(), seed2.Client(), seed2.URL, meta)
	if gzipOnly.Requested != 0 || gzipOnly.Received != 0 || !strings.Contains(strings.ToLower(gzipOnly.Detail), "unsupported content encoding") {
		t.Fatalf("unexpected gzip result: %+v", gzipOnly)
	}
	seed2Gets.Store(0)

	trial := (Report{}).verifyWithWebSeeds(context.Background(), [20]byte{}, meta, []string{seed1.URL, seed2.URL, seed3.URL, seed4.URL}, seed1.Client(), localTestDial)
	if trial.Status != "piece verified" || trial.Source != "web seed" || trial.Requested != maxPiece || trial.Received != maxPiece {
		t.Fatalf("unexpected fallback trial: %+v", trial)
	}
	if seed1Gets.Load() != 0 {
		t.Fatalf("HEAD 404 still issued GET (%d)", seed1Gets.Load())
	}
	if seed2Gets.Load() != 1 || seed3Gets.Load() != 1 || seed4Gets.Load() != 0 {
		t.Fatalf("unexpected GET counts: s2=%d s3=%d s4=%d", seed2Gets.Load(), seed3Gets.Load(), seed4Gets.Load())
	}
}

func TestWebSeedStopsOnTruncated206AndCapsAtThreeSeeds(t *testing.T) {
	digest := sha1.Sum([]byte("data"))
	meta := Metadata{Total: 4, PieceLength: 4, Hashes: digest[:]}

	var backupCalled atomic.Bool
	shortSeed := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodHead {
			w.WriteHeader(http.StatusOK)
			return
		}
		w.Header().Set("Content-Range", "bytes 0-3/4")
		w.Header().Set("Content-Length", "4")
		w.WriteHeader(http.StatusPartialContent)
		io.WriteString(w, "a")
	}))
	defer shortSeed.Close()

	backupSeed := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		backupCalled.Store(true)
		w.WriteHeader(http.StatusOK)
	}))
	defer backupSeed.Close()

	trial := (Report{}).verifyWithWebSeeds(context.Background(), [20]byte{}, meta, []string{shortSeed.URL, backupSeed.URL}, shortSeed.Client(), localTestDial)
	if trial.Status == "piece verified" || trial.Requested != 4 || trial.Received != 1 || backupCalled.Load() {
		t.Fatalf("expected truncated 206 to commit budget and stop fallback: %+v backup=%v", trial, backupCalled.Load())
	}

	var calls atomic.Int32
	failSeed := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		w.WriteHeader(http.StatusInternalServerError)
	}))
	defer failSeed.Close()
	seeds := []string{failSeed.URL + "/1", failSeed.URL + "/2", failSeed.URL + "/3", failSeed.URL + "/4"}
	trial = (Report{}).verifyWithWebSeeds(context.Background(), [20]byte{}, meta, seeds, failSeed.Client(), localTestDial)
	if trial.Requested != 0 || trial.Received != 0 || calls.Load() != 3 {
		t.Fatalf("expected exactly 3 seeds attempted with 0 budget, got %+v calls=%d", trial, calls.Load())
	}
}
