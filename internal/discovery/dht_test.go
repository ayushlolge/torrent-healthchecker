package discovery

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"net"
	"os"
	"path/filepath"
	"runtime"
	"testing"
	"time"

	"github.com/anacrolix/dht/v2"
)

func TestDiscoverCollectsReportedPeers(t *testing.T) {
	stream := &fakeStream{peers: make(chan dht.PeersValues, 1), contacted: 3}
	stream.peers <- dht.PeersValues{Peers: []dht.Peer{
		{IP: net.IPv4(1, 1, 1, 10), Port: 6881},
		{IP: net.IPv4(1, 1, 1, 10), Port: 6881}, // duplicate
		{IP: net.IPv4(0, 0, 0, 0), Port: 6881},  // malformed endpoint
		{IP: net.IPv4(1, 1, 1, 11), Port: 0},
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
	if len(result.Peers) != 1 || result.Peers[0].Address() != "1.1.1.10:6881" {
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
		{IP: net.IPv4(1, 1, 1, 10), Port: 6881},
		{IP: net.IPv4(1, 1, 1, 11), Port: 6881},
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

func TestCollectPeersFiltersNonPublicAndDedupsMappedIPv4(t *testing.T) {
	blocked := []dht.Peer{
		{IP: net.ParseIP("127.0.0.1"), Port: 6881},
		{IP: net.ParseIP("10.0.0.1"), Port: 6881},
		{IP: net.ParseIP("100.64.0.1"), Port: 6881},
		{IP: net.ParseIP("64:ff9b::1.1.1.1"), Port: 6881},
		{IP: net.ParseIP("192.0.2.10"), Port: 6881},
	}
	for _, p := range blocked {
		if validPeer(p) {
			t.Errorf("validPeer(%s:%d) = true, want false", p.IP, p.Port)
		}
	}

	stream := &fakeStream{peers: make(chan dht.PeersValues, 1)}
	stream.peers <- dht.PeersValues{Peers: append(blocked,
		dht.Peer{IP: net.ParseIP("::ffff:1.1.1.10"), Port: 6881},
		dht.Peer{IP: net.IPv4(1, 1, 1, 10), Port: 6881},
		dht.Peer{IP: net.IPv4(1, 1, 1, 11), Port: 6881},
	)}
	close(stream.peers)

	node := &fakeNode{stream: stream}
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	result, err := collectPeers(context.Background(), ctx, [20]byte{7}, Options{}, node, 2)
	if err != nil {
		t.Fatal(err)
	}
	if len(result.Peers) != 2 {
		t.Fatalf("got %d peers (%+v), want 2", len(result.Peers), result.Peers)
	}
	if result.Peers[0].Address() != "1.1.1.10:6881" || result.Peers[1].Address() != "1.1.1.11:6881" {
		t.Fatalf("unexpected canonical peers: %+v", result.Peers)
	}
	if !result.PeerLimitReached {
		t.Fatalf("expected PeerLimitReached=true, got %+v", result)
	}
}

func TestResolveBootstrapNodesValidatesAllBeforeSpawning(t *testing.T) {
	before := runtime.NumGoroutine()
	started := time.Now()
	_, err := resolveBootstrapNodes(context.Background(), []string{"valid.example:6881", "bad-address"})
	if err == nil {
		t.Fatal("expected invalid bootstrap address error")
	}
	if elapsed := time.Since(started); elapsed > 100*time.Millisecond {
		t.Fatalf("validation took too long (%s); likely spawned DNS lookup", elapsed)
	}
	if after := runtime.NumGoroutine(); after > before {
		t.Fatalf("goroutine count grew from %d to %d after validation error", before, after)
	}
}

func TestPersistentDHTCacheRoundTripAndCaps(t *testing.T) {
	dir := t.TempDir()
	cachePath := filepath.Join(dir, "nodes.json")
	now := time.Now().Truncate(time.Second)

	input := []dht.Peer{
		{IP: net.ParseIP("127.0.0.1"), Port: 6881},
		{IP: net.ParseIP("10.0.0.1"), Port: 6881},
		{IP: net.ParseIP("100.64.0.1"), Port: 6881},
		{IP: net.ParseIP("192.0.2.10"), Port: 6881},
		{IP: net.ParseIP("::ffff:1.1.1.10"), Port: 6881},
		{IP: net.IPv4(1, 1, 1, 10), Port: 6881},
	}
	for i := range 300 {
		// Use public 1.1.x.y addresses (avoid 192.0.2.x, 10.x, etc.).
		input = append(input, dht.Peer{IP: net.IPv4(1, 1, byte(i/250+2), byte(i%250+1)), Port: 6881})
	}
	if err := saveCachedNodes(cachePath, input, now); err != nil {
		t.Fatalf("saveCachedNodes failed: %v", err)
	}

	raw, err := os.ReadFile(cachePath)
	if err != nil {
		t.Fatal(err)
	}
	var saved []cachedNode
	if err := json.Unmarshal(raw, &saved); err != nil {
		t.Fatal(err)
	}
	if len(saved) != maxCachedNodes {
		t.Fatalf("saved %d nodes, want %d", len(saved), maxCachedNodes)
	}
	if saved[0].IP != "1.1.1.10" || saved[0].Port != 6881 || saved[0].SeenUnix != now.Unix() {
		t.Fatalf("unexpected first saved node: %+v", saved[0])
	}

	loaded, err := loadCachedNodes(cachePath, now)
	if err != nil {
		t.Fatalf("loadCachedNodes failed: %v", err)
	}
	if len(loaded) != maxCachedNodes {
		t.Fatalf("loaded %d nodes, want %d", len(loaded), maxCachedNodes)
	}

	// Verify TTL expiration (>7 days dropped), seen_unix <= 0 dropped, and non-public IPs dropped.
	ttlPath := filepath.Join(dir, "ttl.json")
	ttlEntries := []cachedNode{
		{IP: "1.1.1.10", Port: 6881, SeenUnix: now.Add(-7*24*time.Hour - time.Second).Unix()},
		{IP: "1.1.1.11", Port: 6881, SeenUnix: 0},
		{IP: "10.0.0.1", Port: 6881, SeenUnix: now.Unix()},
		{IP: "1.1.1.12", Port: 6881, SeenUnix: now.Add(-24 * time.Hour).Unix()},
		{IP: "::ffff:1.1.1.12", Port: 6881, SeenUnix: now.Unix()},
		{IP: "1.1.1.13", Port: 6881, SeenUnix: now.Unix()},
		{IP: "1.1.1.14", Port: 6881, SeenUnix: now.Add(48 * time.Hour).Unix()},
	}
	ttlData, err := json.Marshal(ttlEntries)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(ttlPath, ttlData, 0o600); err != nil {
		t.Fatal(err)
	}
	ttlLoaded, err := loadCachedNodes(ttlPath, now)
	if err != nil {
		t.Fatalf("loadCachedNodes(ttl) failed: %v", err)
	}
	if len(ttlLoaded) != 2 || ttlLoaded[0].String() != "1.1.1.12:6881" || ttlLoaded[1].String() != "1.1.1.13:6881" {
		t.Fatalf("unexpected TTL-filtered nodes: %+v", ttlLoaded)
	}

	// Verify >64 KiB file is rejected.
	bigPath := filepath.Join(dir, "big.json")
	if err := os.WriteFile(bigPath, bytes.Repeat([]byte(" "), maxCacheFileBytes+1), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := loadCachedNodes(bigPath, now); err == nil {
		t.Fatal("expected oversized cache file to be rejected")
	}

	// Verify cached nodes are prepended ahead of bootstrap nodes and capped at 64.
	var bootstrap []dht.Addr
	for i := range 65 {
		bootstrap = append(bootstrap, dht.NewAddr(&net.UDPAddr{IP: net.IPv4(8, 8, 8, byte(i+1)), Port: 6881}))
	}
	merged := mergeStartingNodes(ttlLoaded, bootstrap)
	if len(merged) != maxStartingNodes {
		t.Fatalf("merged length = %d, want %d", len(merged), maxStartingNodes)
	}
	if merged[0].String() != "1.1.1.12:6881" || merged[1].String() != "1.1.1.13:6881" || merged[2].String() != "8.8.8.1:6881" {
		t.Fatalf("unexpected merge order: %s, %s, %s", merged[0], merged[1], merged[2])
	}

	// Verify NewSessionWithCache loads cached nodes first into StartingNodes when BootstrapNodes is empty.
	// Also test cache persistence on Close via nodeExporter fake.
	var seenStarting []dht.Addr
	exportNode := &exportingFakeNode{
		fakeNode: fakeNode{stream: &fakeStream{peers: make(chan dht.PeersValues)}},
		exported: []dht.Peer{
			{IP: net.ParseIP("127.0.0.1"), Port: 6881},
			{IP: net.ParseIP("1.1.1.20"), Port: 6881},
		},
	}
	close(exportNode.stream.(*fakeStream).peers)
	session := NewSessionWithCache(ttlPath)
	session.factory = func(addrs []dht.Addr) (dhtNode, error) {
		seenStarting = append([]dht.Addr(nil), addrs...)
		return exportNode, nil
	}
	if _, err := session.Discover(context.Background(), [20]byte{1}, Options{Timeout: time.Second}); err != nil {
		t.Fatalf("session.Discover with cache failed: %v", err)
	}
	if len(seenStarting) < 2 || seenStarting[0].String() != "1.1.1.12:6881" || seenStarting[1].String() != "1.1.1.13:6881" {
		t.Fatalf("expected cached nodes first in StartingNodes, got %+v", seenStarting)
	}
	if len(seenStarting) > maxStartingNodes {
		t.Fatalf("StartingNodes exceeded cap: %d", len(seenStarting))
	}
	session.Close()
	afterClose, err := loadCachedNodes(ttlPath, time.Now())
	if err != nil {
		t.Fatalf("reload cache after Close failed: %v", err)
	}
	if len(afterClose) != 2 || afterClose[0].String() != "1.1.1.12:6881" || afterClose[1].String() != "1.1.1.13:6881" {
		t.Fatalf("expected warm cache preserved when nodeCount < %d, got %+v", saveNodeThreshold, afterClose)
	}
}

func TestPublicIPBlocklist(t *testing.T) {
	bl := publicIPBlocklist{}
	if bl.NumRanges() <= 0 {
		t.Fatalf("NumRanges() = %d, want > 0", bl.NumRanges())
	}
	for _, blocked := range []net.IP{
		nil,
		net.IP{1, 2, 3},
		net.ParseIP("127.0.0.1"),
		net.ParseIP("10.0.0.1"),
		net.ParseIP("169.254.169.254"),
		net.ParseIP("::1"),
		net.ParseIP("3fff::1"),
	} {
		if _, ok := bl.Lookup(blocked); !ok {
			t.Fatalf("expected publicIPBlocklist to block %v", blocked)
		}
	}
	for _, allowed := range []net.IP{
		net.IPv4(1, 1, 1, 1).To4(),
		net.ParseIP("1.1.1.1"),
		net.ParseIP("2606:4700:4700::1111"),
	} {
		if r, ok := bl.Lookup(allowed); ok {
			t.Fatalf("expected publicIPBlocklist to allow %v, got blocked range %v", allowed, r)
		}
	}
}

func TestSessionCloseCacheThreshold(t *testing.T) {
	dir := t.TempDir()
	cachePath := filepath.Join(dir, "nodes.json")
	now := time.Now().Truncate(time.Second)

	warm := make([]dht.Peer, 0, 20)
	for i := range 20 {
		warm = append(warm, dht.Peer{IP: net.IPv4(1, 1, 2, byte(i+1)), Port: 6881})
	}
	if err := saveCachedNodes(cachePath, warm, now); err != nil {
		t.Fatal(err)
	}

	makePeers := func(count int, third byte) []dht.Peer {
		out := make([]dht.Peer, 0, count)
		for i := range count {
			out = append(out, dht.Peer{IP: net.IPv4(1, 1, third, byte(i+1)), Port: 6881})
		}
		return out
	}

	// < 16 nodes must NOT overwrite the warm cache.
	smallStream := make(chan dht.PeersValues)
	close(smallStream)
	smallNode := &exportingFakeNode{
		fakeNode: fakeNode{stream: &fakeStream{peers: smallStream}},
		exported: makePeers(saveNodeThreshold-1, 3),
	}
	s1 := NewSessionWithCache(cachePath)
	s1.factory = func([]dht.Addr) (dhtNode, error) { return smallNode, nil }
	if _, err := s1.Discover(context.Background(), [20]byte{1}, Options{Timeout: time.Second}); err != nil {
		t.Fatal(err)
	}
	s1.Close()
	afterSmall, err := loadCachedNodes(cachePath, now)
	if err != nil {
		t.Fatal(err)
	}
	if len(afterSmall) != 20 || afterSmall[0].String() != "1.1.2.1:6881" {
		t.Fatalf("expected warm cache preserved for %d nodes, got len=%d first=%v", saveNodeThreshold-1, len(afterSmall), afterSmall)
	}

	// >= 16 nodes DOES update the cache on Close.
	fullStream := make(chan dht.PeersValues)
	close(fullStream)
	fullNode := &exportingFakeNode{
		fakeNode: fakeNode{stream: &fakeStream{peers: fullStream}},
		exported: makePeers(saveNodeThreshold, 4),
	}
	s2 := NewSessionWithCache(cachePath)
	s2.factory = func([]dht.Addr) (dhtNode, error) { return fullNode, nil }
	if _, err := s2.Discover(context.Background(), [20]byte{2}, Options{Timeout: time.Second}); err != nil {
		t.Fatal(err)
	}
	s2.Close()
	afterFull, err := loadCachedNodes(cachePath, now)
	if err != nil {
		t.Fatal(err)
	}
	if len(afterFull) != saveNodeThreshold || afterFull[0].String() != "1.1.4.1:6881" {
		t.Fatalf("expected cache updated for %d nodes, got len=%d first=%v", saveNodeThreshold, len(afterFull), afterFull)
	}
}

func TestSessionConcurrentDiscoverAndCloseDoNotDeadlock(t *testing.T) {
	entered := make(chan struct{})
	release := make(chan struct{})
	node := &fakeNode{stream: &fakeStream{peers: make(chan dht.PeersValues)}}
	session := NewSession()
	session.factory = func([]dht.Addr) (dhtNode, error) {
		close(entered)
		<-release
		return node, nil
	}

	opts := Options{Timeout: time.Second, BootstrapNodes: []string{"127.0.0.1:6881"}}
	firstErr := make(chan error, 1)
	go func() {
		_, err := session.Discover(context.Background(), [20]byte{1}, opts)
		firstErr <- err
	}()

	select {
	case <-entered:
	case <-time.After(time.Second):
		t.Fatal("factory was not entered")
	}

	// Second caller waiting on initialization must cancel cleanly on its own deadline.
	secondDone := make(chan struct{})
	go func() {
		defer close(secondDone)
		ctx, cancel := context.WithTimeout(context.Background(), 50*time.Millisecond)
		defer cancel()
		r, err := session.Discover(ctx, [20]byte{2}, opts)
		if !errors.Is(err, context.DeadlineExceeded) && !r.TimedOut {
			t.Errorf("second caller unexpected result: %+v %v", r, err)
		}
	}()
	select {
	case <-secondDone:
	case <-time.After(500 * time.Millisecond):
		close(release)
		t.Fatal("second caller did not respect its own context deadline")
	}

	closeDone := make(chan struct{})
	go func() {
		session.Close()
		close(closeDone)
	}()
	select {
	case <-closeDone:
	case <-time.After(500 * time.Millisecond):
		close(release)
		t.Fatal("Session.Close deadlocked while factory was blocked")
	}

	close(release)
	select {
	case err := <-firstErr:
		if err == nil {
			t.Fatal("expected error when session closed during initialization")
		}
	case <-time.After(time.Second):
		t.Fatal("first Discover did not return after factory released")
	}
	if !node.closed {
		t.Fatal("late-initialized node was not closed after concurrent Session.Close")
	}
}

type exportingFakeNode struct {
	fakeNode
	exported []dht.Peer
}

func (n *exportingFakeNode) Nodes() []dht.Peer { return n.exported }
func (n *exportingFakeNode) NumNodes() int     { return len(n.exported) }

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
