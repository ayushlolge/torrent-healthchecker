package peercheck

import (
	"bytes"
	"context"
	"sync/atomic"
	"testing"
	"time"

	"github.com/torrent-healthchecker/torrent-healthchecker/internal/discovery"
)

func TestMetadataStreamReturnsBeforeDiscoveryEndsAndJoinsLosers(t *testing.T) {
	incoming := make(chan discovery.Peer)
	started := make(chan int, 2)
	release := make(chan struct{})
	var active atomic.Int32
	done := make(chan []byte, 1)
	go func() {
		done <- fetchInfoStream(context.Background(), incoming, func(ctx context.Context, p discovery.Peer) []byte {
			active.Add(1)
			defer active.Add(-1)
			started <- p.Port
			if p.Port == 1 {
				<-ctx.Done()
				return nil
			}
			<-release
			return []byte("validated metadata")
		})
	}()
	for _, port := range []int{1, 2} {
		select {
		case incoming <- discovery.Peer{IP: "1.1.1.1", Port: port}:
		case <-time.After(time.Second):
			t.Fatal("metadata did not consume an arriving endpoint")
		}
		select {
		case <-started:
		case <-time.After(time.Second):
			t.Fatal("metadata waited for the end of discovery")
		}
	}
	close(release)
	select {
	case raw := <-done:
		if string(raw) != "validated metadata" || active.Load() != 0 {
			t.Fatal("metadata result lost or other requests still running", string(raw), active.Load())
		}
	case <-time.After(time.Second):
		t.Fatal("valid metadata waited for discovery to end")
	}
	close(incoming)
}

func TestMetadataStreamDeduplicatesCapsAndCancels(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	incoming := make(chan discovery.Peer, 40)
	incoming <- discovery.Peer{IP: "127.0.0.1", Port: 1}
	incoming <- discovery.Peer{IP: "::ffff:1.1.1.1", Port: 6881}
	incoming <- endpoint(1)
	for i := 1; i <= 32; i++ {
		incoming <- endpoint(i)
	}
	close(incoming)
	started := make(chan struct{}, 24)
	var active, peak, count atomic.Int32
	done := make(chan []byte, 1)
	go func() {
		done <- fetchInfoStream(ctx, incoming, func(ctx context.Context, p discovery.Peer) []byte {
			count.Add(1)
			cur := active.Add(1)
			for {
				prev := peak.Load()
				if cur <= prev || peak.CompareAndSwap(prev, cur) {
					break
				}
			}
			defer active.Add(-1)
			deadline, ok := ctx.Deadline()
			if !ok || time.Until(deadline) < 3*time.Second {
				t.Error("endpoint did not receive its own metadata window")
			}
			started <- struct{}{}
			<-ctx.Done()
			return nil
		})
	}()
	for range 8 {
		select {
		case <-started:
		case <-time.After(time.Second):
			t.Fatal("expected eight concurrent distinct public metadata requests")
		}
	}
	time.Sleep(50 * time.Millisecond)
	if peak.Load() > 8 {
		t.Fatalf("metadata concurrency exceeded 8: %d", peak.Load())
	}
	cancel()
	select {
	case raw := <-done:
		if raw != nil || active.Load() != 0 || count.Load() != 8 {
			t.Fatal("cancellation leaked requests or exceeded concurrency", raw, active.Load(), count.Load())
		}
	case <-time.After(time.Second):
		t.Fatal("metadata cancellation did not join requests")
	}
}

func TestMetadataOverlapTiming(t *testing.T) {
	want := []byte("validated metadata")
	check := func(ctx context.Context, p discovery.Peer) []byte {
		select {
		case <-time.After(200 * time.Millisecond):
			return want
		case <-ctx.Done():
			return nil
		}
	}
	for _, streaming := range []bool{false, true} {
		start := time.Now()
		incoming := make(chan discovery.Peer, 1)
		incoming <- endpoint(1)
		done := make(chan []byte, 1)
		if streaming {
			go func() { done <- fetchInfoStream(context.Background(), incoming, check) }()
		}
		time.Sleep(300 * time.Millisecond)
		close(incoming)
		if !streaming {
			done <- fetchInfoStream(context.Background(), incoming, check)
		}
		if raw := <-done; !bytes.Equal(raw, want) {
			t.Fatal("overlap changed validated metadata", string(raw))
		}
		t.Logf("streaming=%v elapsed=%s", streaming, time.Since(start))
	}
}
