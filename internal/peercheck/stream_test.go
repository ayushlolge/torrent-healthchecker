package peercheck

import (
	"context"
	"fmt"
	"sync/atomic"
	"testing"
	"time"

	"github.com/torrent-healthchecker/torrent-healthchecker/internal/discovery"
)

func endpoint(i int) discovery.Peer {
	return discovery.Peer{IP: fmt.Sprintf("192.0.2.%d", i), Port: 6881}
}

func TestStreamingStartsBeforeDiscoveryEndsAndChecksLatePeer(t *testing.T) {
	incoming := make(chan discovery.Peer)
	started := make(chan time.Time, 2)
	done := make(chan Report, 1)
	check := func(ctx context.Context, p discovery.Peer) observation {
		deadline, ok := ctx.Deadline()
		if !ok || time.Until(deadline) < 3*time.Second {
			t.Error("endpoint lost its full check window")
		}
		started <- deadline
		return observation{address: p.Address(), active: true, field: []byte{128}}
	}
	go func() { done <- sampleStream(context.Background(), incoming, check, 1) }()
	incoming <- endpoint(1)
	var earlyDeadline time.Time
	select {
	case earlyDeadline = <-started:
	case <-time.After(time.Second):
		t.Fatal("first check waited for discovery to finish")
	}
	// Discovery is still open after the first check has completed.
	time.Sleep(150 * time.Millisecond)
	incoming <- endpoint(2)
	close(incoming)
	select {
	case report := <-done:
		if lateDeadline := <-started; lateDeadline.Sub(earlyDeadline) < 100*time.Millisecond {
			t.Fatal("late peer inherited the early peer's deadline")
		}
		if report.Checked != 2 || report.Active != 2 || report.Complete != 2 || report.Covered != 1 {
			t.Fatal(report)
		}
	case <-time.After(time.Second):
		t.Fatal("late peer check did not complete")
	}
}

func TestStreamDeduplicatesFiltersAndCapsConnections(t *testing.T) {
	incoming := make(chan discovery.Peer, 20)
	incoming <- discovery.Peer{IP: "127.0.0.1", Port: 6881}
	incoming <- endpoint(1)
	for i := 1; i <= 16; i++ {
		incoming <- endpoint(i)
	}
	close(incoming)
	var count atomic.Int32
	report := sampleStream(context.Background(), incoming, func(context.Context, discovery.Peer) observation {
		count.Add(1)
		return observation{active: true}
	}, 1)
	if report.Checked != 8 || count.Load() != 8 || report.Active != 8 || report.Maps != 0 {
		t.Fatal(report, count.Load())
	}
}

func TestStreamCancellationJoinsActiveChecks(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	incoming := make(chan discovery.Peer, 1)
	incoming <- endpoint(1)
	started := make(chan struct{})
	exited := make(chan struct{})
	done := make(chan Report, 1)
	go func() {
		done <- sampleStream(ctx, incoming, func(ctx context.Context, _ discovery.Peer) observation {
			close(started)
			<-ctx.Done()
			close(exited)
			return observation{}
		}, 1)
	}()
	select {
	case <-started:
	case <-time.After(time.Second):
		t.Fatal("peer check did not start")
	}
	cancel()
	select {
	case report := <-done:
		if report.Checked != 1 || report.Active != 0 {
			t.Fatal(report)
		}
		select {
		case <-exited:
		default:
			t.Fatal("active check was left behind")
		}
	case <-time.After(time.Second):
		t.Fatal("cancellation left the scanner waiting on discovery")
	}
}

func TestStreamingOverlapTiming(t *testing.T) {
	const lookupDelay = 300 * time.Millisecond
	const checkDelay = 200 * time.Millisecond
	check := func(context.Context, discovery.Peer) observation {
		time.Sleep(checkDelay)
		return observation{active: true}
	}
	for _, streaming := range []bool{false, true} {
		start := time.Now()
		incoming := make(chan discovery.Peer, 1)
		incoming <- endpoint(1)
		done := make(chan Report, 1)
		if streaming {
			go func() { done <- sampleStream(context.Background(), incoming, check, 0) }()
		}
		time.Sleep(lookupDelay)
		close(incoming)
		if !streaming {
			done <- sampleStream(context.Background(), incoming, check, 0)
		}
		report := <-done
		if report.Checked != 1 || report.Active != 1 {
			t.Fatal(report)
		}
		t.Logf("streaming=%v elapsed=%s", streaming, time.Since(start))
	}
}
