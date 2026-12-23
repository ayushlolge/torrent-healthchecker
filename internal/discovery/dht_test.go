package discovery

import (
	"context"
	"net"
	"testing"
	"time"

	"github.com/anacrolix/dht/v2"
)

func TestDiscoverCollectsReportedPeers(t *testing.T) {
	stream := &fakeStream{peers: make(chan dht.PeersValues, 1), contacted: 3}
	stream.peers <- dht.PeersValues{Peers: []dht.Peer{
		{IP: net.IPv4(192, 0, 2, 10), Port: 6881},
		{IP: net.IPv4(192, 0, 2, 10), Port: 6881}, // duplicate
		{IP: net.IPv4(0, 0, 0, 0), Port: 6881},    // malformed endpoint
		{IP: net.IPv4(192, 0, 2, 11), Port: 0},
	}}
	close(stream.peers)
	node := &fakeNode{stream: stream}
	var arrived []Peer
	result, err := discoverWithFactory(context.Background(), [20]byte{1, 2, 3}, Options{
		Timeout:        time.Second,
		BootstrapNodes: []string{"127.0.0.1:6881"},
		OnPeer: func(p Peer) {
			if node.closed || stream.closed {
				t.Error("endpoint was delivered after traversal closed")
			}
			arrived = append(arrived, p)
		},
	}, func(addresses []dht.Addr) (dhtNode, error) {
		if len(addresses) != 1 || addresses[0].String() != "127.0.0.1:6881" {
			t.Fatalf("bootstrap addresses = %#v", addresses)
		}
		return node, nil
	})
	if err != nil {
		t.Fatal(err)
	}
	if !result.TraversalComplete || result.TimedOut {
		t.Fatalf("unexpected completion state: %+v", result)
	}
	if result.NodesContacted != 3 {
		t.Fatalf("nodes contacted = %d, want 3", result.NodesContacted)
	}
	if result.DHTResponses != 1 {
		t.Fatalf("DHT responses = %d, want 1", result.DHTResponses)
	}
	if len(result.Peers) != 1 || result.Peers[0].Address() != "192.0.2.10:6881" {
		t.Fatalf("peers = %#v", result.Peers)
	}
	if len(arrived) != 1 || arrived[0] != result.Peers[0] {
		t.Fatalf("unexpected endpoint notifications: %v", arrived)
	}
	if !stream.closed || !node.closed {
		t.Fatal("lookup resources were not closed")
	}
}

func TestDiscoverStopsAtConfiguredTimeout(t *testing.T) {
	stream := &fakeStream{peers: make(chan dht.PeersValues), contacted: 1}
	node := &fakeNode{stream: stream}
	started := time.Now()
	result, err := discoverWithFactory(context.Background(), [20]byte{9}, Options{
		Timeout:        100 * time.Millisecond,
		MaxPeers:       1,
		BootstrapNodes: []string{"127.0.0.1:9"},
	}, func([]dht.Addr) (dhtNode, error) {
		return node, nil
	})
	if err != nil {
		t.Fatal(err)
	}
	if !result.TimedOut || result.TraversalComplete {
		t.Fatalf("expected an incomplete timeout result, got %+v", result)
	}
	if elapsed := time.Since(started); elapsed > time.Second {
		t.Fatalf("lookup exceeded timeout bound: %s", elapsed)
	}
	if !stream.closed || !node.closed {
		t.Fatal("timed-out lookup resources were not closed")
	}
}

func TestDiscoverStopsAtPeerLimit(t *testing.T) {
	delivered := 0
	stream := &fakeStream{peers: make(chan dht.PeersValues, 1), contacted: 2}
	stream.peers <- dht.PeersValues{Peers: []dht.Peer{
		{IP: net.IPv4(192, 0, 2, 10), Port: 6881},
		{IP: net.IPv4(192, 0, 2, 11), Port: 6881},
	}}
	node := &fakeNode{stream: stream}
	result, err := discoverWithFactory(context.Background(), [20]byte{4}, Options{
		Timeout:        time.Second,
		MaxPeers:       1,
		BootstrapNodes: []string{"127.0.0.1:9"},
		OnPeer:         func(Peer) { delivered++ },
	}, func([]dht.Addr) (dhtNode, error) {
		return node, nil
	})
	if err != nil {
		t.Fatal(err)
	}
	if !result.PeerLimitReached || len(result.Peers) != 1 {
		t.Fatalf("expected the configured peer limit, got %+v", result)
	}
	if delivered != 1 {
		t.Fatalf("last endpoint at the peer limit was not delivered once: %d", delivered)
	}
}

func TestDiscoverRejectsUnboundedOptions(t *testing.T) {
	_, err := discoverWithFactory(context.Background(), [20]byte{}, Options{Timeout: maxTimeout + time.Nanosecond}, nil)
	if err == nil {
		t.Fatal("expected timeout validation error")
	}
	_, err = discoverWithFactory(context.Background(), [20]byte{}, Options{MaxPeers: maxPeers + 1}, nil)
	if err == nil {
		t.Fatal("expected peer-limit validation error")
	}
	_, err = resolveBootstrapNodes(context.Background(), make([]string, maxBootstrapHosts+1))
	if err == nil {
		t.Fatal("expected bootstrap-host limit error")
	}
}

type fakeNode struct {
	stream lookupStream
	closed bool
}

func (n *fakeNode) Discover([20]byte) (lookupStream, error) { return n.stream, nil }
func (n *fakeNode) Close()                                  { n.closed = true }

type fakeStream struct {
	peers     chan dht.PeersValues
	contacted uint32
	closed    bool
}

func (s *fakeStream) Peers() <-chan dht.PeersValues { return s.peers }
func (s *fakeStream) NumContacted() uint32          { return s.contacted }
func (s *fakeStream) Close()                        { s.closed = true }
