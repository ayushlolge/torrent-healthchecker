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
	"sync/atomic"
	"testing"

	"github.com/anacrolix/torrent/bencode"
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
