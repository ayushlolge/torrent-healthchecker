package main

import (
	"context"
	"crypto/sha1"
	"errors"
	"fmt"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/peercheck"
	"net"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/anacrolix/torrent/bencode"
	"github.com/anacrolix/torrent/metainfo"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/discovery"
)

func TestRejectedMagnetStopsBeforePeerSampling(t *testing.T) {
	for _, mode := range []string{"private", "invalid"} {
		t.Run(mode, func(t *testing.T) {
			listener, err := net.Listen("tcp", "127.0.0.1:0")
			if err != nil {
				t.Fatal(err)
			}
			var availability atomic.Int32
			done := make(chan struct{})
			go func() {
				defer close(done)
				c, err := listener.Accept()
				if err == nil {
					availability.Add(1)
					c.Close()
				}
			}()
			rejection := fmt.Errorf("rejected matching %s metadata", mode)
			state, err := inspectWithMetadata(context.Background(), inspectInput{
				Magnet: "magnet:?xt=urn:btih:0123456789012345678901234567890123456789", Session: true,
			}, func(ctx context.Context, hash [20]byte, options discovery.Options) (discovery.Result, error) {
				peer := discovery.Peer{IP: "127.0.0.1", Port: listener.Addr().(*net.TCPAddr).Port}
				options.OnPeer(peer)
				return discovery.Result{Peers: []discovery.Peer{peer}}, nil
			}, func(ctx context.Context, hash [20]byte, peers <-chan discovery.Peer) peercheck.InfoResult {
				for range peers {
				}
				return peercheck.InfoResult{Err: rejection}
			})
			listener.Close()
			<-done
			if state != nil || !errors.Is(err, rejection) || availability.Load() != 0 {
				t.Fatal("rejected session reached sampling or retained a trial state", state, err, availability.Load())
			}
		})
	}
}

func TestMagnetMetadataStreamIsStartedAndClosedOnDiscoveryFailure(t *testing.T) {
	lookupErr := errors.New("fixture lookup failure")
	state, err := inspect(context.Background(), inspectInput{Magnet: "magnet:?xt=urn:btih:0123456789012345678901234567890123456789", Session: true},
		func(ctx context.Context, hash [20]byte, options discovery.Options) (discovery.Result, error) {
			if options.OnPeer == nil {
				t.Fatal("magnet metadata did not attach to live discovery")
			}
			options.OnPeer(discovery.Peer{IP: "127.0.0.1", Port: 1})
			return discovery.Result{}, lookupErr
		})
	if state != nil || !errors.Is(err, lookupErr) {
		t.Fatal("discovery failure was lost", state, err)
	}
}

func TestInspectionValidatesPublicMetadataBeforeDiscovery(t *testing.T) {
	for _, test := range []struct {
		name        string
		private     int
		pieceLength int64
		wrongHash   bool
		valid       bool
	}{
		{"public", 0, 4, false, true},
		{"private", 1, 4, false, false},
		{"invalid piece size", 0, 0, false, false},
		{"different hash", 0, 4, true, false},
	} {
		t.Run(test.name, func(t *testing.T) {
			digest := sha1.Sum([]byte("data"))
			raw, err := bencode.Marshal(map[string]any{"name": "fixture", "length": 4, "piece length": test.pieceLength, "pieces": string(digest[:]), "private": test.private})
			if err != nil {
				t.Fatal(err)
			}
			hash := sha1.Sum(raw)
			if test.wrongHash {
				hash[0] ^= 1
			}
			path := filepath.Join(t.TempDir(), "fixture.torrent")
			if err = os.WriteFile(path, append(append([]byte("d4:info"), raw...), 'e'), 0600); err != nil {
				t.Fatal(err)
			}
			called := false
			state, err := inspect(context.Background(), inspectInput{Magnet: fmt.Sprintf("magnet:?xt=urn:btih:%x&dn=search-label", hash), Torrent: path, JSON: true},
				func(context.Context, [20]byte, discovery.Options) (discovery.Result, error) {
					called = true
					return discovery.Result{}, nil
				})
			if test.valid {
				if err != nil || !called || state.report()["metadata_name"] != "fixture" || state.report()["eligible_trial_pieces"] != 1 {
					t.Fatal(state, err, called)
				}
				if state.fileCount != 1 || len(state.files) != 1 || state.files[0].Path != "fixture" || state.files[0].Length != 4 {
					t.Fatal("missing metadata file description", state.files)
				}
			} else if err == nil || called {
				t.Fatal("invalid metadata reached discovery", err, called)
			}
			late := new(inspection)
			late.parsed.InfoHash = hash
			err = late.attachTorrent(path)
			if (err == nil) != test.valid || (late.pieces == 1) != test.valid {
				t.Fatal("late metadata validation", err, late.report())
			}
		})
	}
}

func TestLoadPublicTorrentRejectsOversizedDeeplyNestedAndSymlink(t *testing.T) {
	dir := t.TempDir()

	t.Run("oversized", func(t *testing.T) {
		raw := []byte("d4:name4:test6:lengthi4e6:pieces20:1234567890123456789012:piece lengthi4ee")
		data, err := bencode.Marshal(map[string]any{
			"info":    bencode.Bytes(raw),
			"comment": strings.Repeat("x", (2<<20)+1),
		})
		if err != nil {
			t.Fatal(err)
		}
		p := filepath.Join(dir, "big.torrent")
		if err := os.WriteFile(p, data, 0o600); err != nil {
			t.Fatal(err)
		}
		if _, _, err := loadPublicTorrent(p, nil); err == nil || !strings.Contains(err.Error(), "exceeds max") {
			t.Fatalf("expected size limit error for >2 MiB valid torrent, got %v", err)
		}
	})

	t.Run("deeply nested", func(t *testing.T) {
		raw := []byte("d4:name4:test6:lengthi4e6:pieces20:1234567890123456789012:piece lengthi4ee")
		nested := strings.Repeat("l", 40) + "i1e" + strings.Repeat("e", 40)
		data := append([]byte("d4:info"), raw...)
		data = append(data, []byte("5:extra"+nested+"e")...)
		p := filepath.Join(dir, "nested.torrent")
		if err := os.WriteFile(p, data, 0o600); err != nil {
			t.Fatal(err)
		}
		if _, _, err := loadPublicTorrent(p, nil); err == nil || !strings.Contains(strings.ToLower(err.Error()), "depth") {
			t.Fatalf("expected bencode depth error, got %v", err)
		}
	})

	t.Run("symlink", func(t *testing.T) {
		digest := sha1.Sum([]byte("data"))
		raw, err := bencode.Marshal(map[string]any{"name": "fixture", "length": 4, "piece length": 4, "pieces": string(digest[:])})
		if err != nil {
			t.Fatal(err)
		}
		target := filepath.Join(dir, "target.torrent")
		if err := os.WriteFile(target, append(append([]byte("d4:info"), raw...), 'e'), 0o600); err != nil {
			t.Fatal(err)
		}
		link := filepath.Join(dir, "link.torrent")
		if err := os.Symlink(target, link); err != nil {
			t.Skipf("symlink creation unavailable: %v", err)
		}
		if _, _, err := loadPublicTorrent(link, nil); err == nil {
			t.Fatal("expected error for symlink torrent file")
		}
	})
}

func TestInspectCachesMinimalInfoOnlyTorrentAndReusesOffline(t *testing.T) {
	cacheDir := t.TempDir()
	t.Setenv("THC_CACHE_DIR", cacheDir)

	digest := sha1.Sum([]byte("data"))
	infoBytes, err := bencode.Marshal(map[string]any{
		"name":         "fixture.bin",
		"length":       4,
		"piece length": 4,
		"pieces":       string(digest[:]),
	})
	if err != nil {
		t.Fatal(err)
	}
	hash := sha1.Sum(infoBytes)
	mag := fmt.Sprintf("magnet:?xt=urn:btih:%x&tr=https://tracker.invalid/a&ws=https://seed.invalid/fixture.bin", hash)

	state, err := inspectWithMetadata(context.Background(), inspectInput{Magnet: mag, Session: true},
		func(ctx context.Context, h [20]byte, opts discovery.Options) (discovery.Result, error) {
			return discovery.Result{}, nil
		},
		func(ctx context.Context, h [20]byte, peers <-chan discovery.Peer) peercheck.InfoResult {
			return peercheck.InfoResult{Bytes: infoBytes}
		})
	if err != nil {
		t.Fatal(err)
	}
	if state.metadataSource != "peer" {
		t.Fatalf("expected peer metadata source, got %q", state.metadataSource)
	}

	cachedPath := filepath.Join(cacheDir, "metadata", fmt.Sprintf("%x.torrent", hash))
	rawCached, err := os.ReadFile(cachedPath)
	if err != nil {
		t.Fatalf("expected cached torrent at %s: %v", cachedPath, err)
	}
	var outer map[string]bencode.Bytes
	if err := bencode.Unmarshal(rawCached, &outer); err != nil {
		t.Fatal(err)
	}
	if len(outer) != 1 || outer["info"] == nil {
		t.Fatalf("expected minimal info-only torrent, got keys: %v", outer)
	}
	mi, err := metainfo.Load(strings.NewReader(string(rawCached)))
	if err != nil || mi.HashInfoBytes() != hash || mi.Announce != "" || len(mi.AnnounceList) != 0 || len(mi.UrlList) != 0 {
		t.Fatalf("cached torrent contained unexpected outer fields: %v %+v", err, mi)
	}

	// Second inspection reuses cached metadata offline without calling fetch.
	reused, err := inspectWithMetadata(context.Background(), inspectInput{Magnet: mag, Session: true},
		func(ctx context.Context, h [20]byte, opts discovery.Options) (discovery.Result, error) {
			return discovery.Result{}, nil
		},
		func(ctx context.Context, h [20]byte, peers <-chan discovery.Peer) peercheck.InfoResult {
			t.Fatal("metadata fetch must not run when cached info-only torrent exists")
			return peercheck.InfoResult{}
		})
	if err != nil {
		t.Fatal(err)
	}
	if reused.metadataSource != "cache" {
		t.Fatalf("expected cache metadata source, got %q", reused.metadataSource)
	}
}

func TestPrivateTorrentCancelsDHTEarly(t *testing.T) {
	cancelled := make(chan struct{})
	start := time.Now()
	state, err := inspectWithMetadata(context.Background(), inspectInput{
		Magnet:  "magnet:?xt=urn:btih:0123456789012345678901234567890123456789",
		Session: true,
	}, func(ctx context.Context, hash [20]byte, options discovery.Options) (discovery.Result, error) {
		options.OnPeer(discovery.Peer{IP: "1.1.1.1", Port: 6881})
		select {
		case <-ctx.Done():
			close(cancelled)
			return discovery.Result{}, ctx.Err()
		case <-time.After(8 * time.Second):
			return discovery.Result{}, nil
		}
	}, func(ctx context.Context, hash [20]byte, peers <-chan discovery.Peer) peercheck.InfoResult {
		<-peers
		return peercheck.InfoResult{Err: peercheck.ErrPrivateTorrent}
	})
	elapsed := time.Since(start)
	if state != nil || !errors.Is(err, peercheck.ErrPrivateTorrent) {
		t.Fatalf("expected ErrPrivateTorrent, got state=%v err=%v", state, err)
	}
	select {
	case <-cancelled:
	default:
		t.Fatal("DHT lookup context was not cancelled on ErrPrivateTorrent")
	}
	if elapsed > 2*time.Second {
		t.Fatalf("ErrPrivateTorrent took too long to cancel DHT: %v", elapsed)
	}
}

func TestInspectClampsDHTTimeoutToEightSeconds(t *testing.T) {
	var gotTimeout time.Duration
	var gotDeadline time.Time
	var hasDeadline bool
	start := time.Now()
	_, err := inspectWithMetadata(context.Background(), inspectInput{
		Magnet:  "magnet:?xt=urn:btih:0123456789012345678901234567890123456789",
		Timeout: 30 * time.Second,
		Session: true,
	}, func(ctx context.Context, hash [20]byte, options discovery.Options) (discovery.Result, error) {
		gotTimeout = options.Timeout
		gotDeadline, hasDeadline = ctx.Deadline()
		return discovery.Result{}, nil
	}, func(ctx context.Context, hash [20]byte, peers <-chan discovery.Peer) peercheck.InfoResult {
		return peercheck.InfoResult{}
	})
	if err != nil {
		t.Fatal(err)
	}
	if gotTimeout != 8*time.Second {
		t.Fatalf("expected DHT options.Timeout clamped to 8s, got %v", gotTimeout)
	}
	if !hasDeadline || time.Until(gotDeadline) > 8*time.Second+100*time.Millisecond || gotDeadline.Sub(start) > 8*time.Second+100*time.Millisecond {
		t.Fatalf("expected lookup ctx deadline <= 8s, hasDeadline=%v delta=%v", hasDeadline, gotDeadline.Sub(start))
	}
}

func TestInspectEnforcesPostDHTTailAndOverallDeadline(t *testing.T) {
	if defaultInspectTimeout != 12*time.Second || defaultDHTTimeout != 8*time.Second || defaultPostDHTTail != 4*time.Second {
		t.Fatalf("unexpected default timeouts: inspect=%v dht=%v tail=%v", defaultInspectTimeout, defaultDHTTimeout, defaultPostDHTTail)
	}
	origInspect, origDHT, origTail := defaultInspectTimeout, defaultDHTTimeout, defaultPostDHTTail
	t.Cleanup(func() {
		defaultInspectTimeout, defaultDHTTimeout, defaultPostDHTTail = origInspect, origDHT, origTail
	})
	defaultInspectTimeout = 250 * time.Millisecond
	defaultDHTTimeout = 150 * time.Millisecond
	defaultPostDHTTail = 60 * time.Millisecond

	ctx, cancel := context.WithTimeout(context.Background(), 500*time.Millisecond)
	defer cancel()
	start := time.Now()
	_, err := inspectWithMetadata(ctx, inspectInput{
		Magnet:  "magnet:?xt=urn:btih:0123456789012345678901234567890123456789",
		Session: true,
	}, func(ctx context.Context, hash [20]byte, options discovery.Options) (discovery.Result, error) {
		return discovery.Result{}, nil
	}, func(ctx context.Context, hash [20]byte, peers <-chan discovery.Peer) peercheck.InfoResult {
		<-ctx.Done()
		return peercheck.InfoResult{Err: ctx.Err()}
	})
	elapsed := time.Since(start)
	if !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("expected DeadlineExceeded from post-DHT tail, got %v", err)
	}
	if elapsed > 200*time.Millisecond {
		t.Fatalf("post-DHT tail did not cap metadata wait: elapsed=%v", elapsed)
	}
}

func TestInspectOnPeerDoesNotBlockWhenChannelFull(t *testing.T) {
	done := make(chan struct{})
	go func() {
		defer close(done)
		_, err := inspectWithMetadata(context.Background(), inspectInput{
			Magnet:  "magnet:?xt=urn:btih:0123456789012345678901234567890123456789",
			Session: true,
		}, func(ctx context.Context, hash [20]byte, options discovery.Options) (discovery.Result, error) {
			for i := 0; i < 400; i++ {
				options.OnPeer(discovery.Peer{IP: "198.51.100.1", Port: 1000 + i})
			}
			return discovery.Result{}, nil
		}, func(ctx context.Context, hash [20]byte, peers <-chan discovery.Peer) peercheck.InfoResult {
			return peercheck.InfoResult{}
		})
		if err != nil {
			t.Errorf("unexpected error: %v", err)
		}
	}()
	select {
	case <-done:
	case <-time.After(2 * time.Second):
		t.Fatal("OnPeer blocked when metadataIncoming channel filled")
	}
}
