package peercheck

import (
	"context"
	"crypto/sha1"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"
	"time"
)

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
			trial := report.verifyWithWebSeed(ctx, [20]byte{}, meta, server.URL, server.Client())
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
	if _, err := dialPublic(context.Background(), "tcp", "127.0.0.1:80"); err == nil {
		t.Fatal("loopback accepted")
	}
}
