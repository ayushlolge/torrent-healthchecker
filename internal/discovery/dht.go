// Package discovery performs bounded, non-announcing BitTorrent DHT peer lookups.
package discovery

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/netip"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/anacrolix/dht/v2"
	"github.com/anacrolix/torrent/iplist"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/cacheutil"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/netutil"
)

const (
	defaultTimeout       = 8 * time.Second
	maxTimeout           = 30 * time.Second
	defaultMaxPeers      = 64
	maxPeers             = 256
	maxBootstrapHosts    = 8
	maxBootstrapAddrs    = 32
	maxCachedNodes       = 256
	maxStartingNodes     = 64
	maxCacheFileBytes    = 64 << 10
	cachedNodeTTL        = 7 * 24 * time.Hour
	cachedNodeFutureSkew = 24 * time.Hour
	saveNodeThreshold    = 16
)

type cachedNode struct {
	IP       string `json:"ip"`
	Port     int    `json:"port"`
	SeenUnix int64  `json:"seen_unix"`
}

// Options bounds one DHT lookup. Zero values use the documented defaults.
type Options struct {
	Timeout  time.Duration // Zero uses 8 seconds; values above 30 seconds are rejected.
	MaxPeers int           // Zero uses 64; values above 256 are rejected.
	// Optional host:port overrides, primarily useful for controlled networks. At most 8 are used.
	BootstrapNodes []string
	// OnPeer receives each unique endpoint during lookup, including the final one
	// at the peer limit. It must return promptly so traversal remains bounded.
	OnPeer func(Peer)
}

// Peer is a peer endpoint reported by a DHT node. It is an unverified claim.
type Peer struct {
	IP   string `json:"ip"`
	Port int    `json:"port"`
}

func (p Peer) Address() string { return net.JoinHostPort(p.IP, strconv.Itoa(p.Port)) }

// Result reports observations from one bounded lookup. An empty peer list is inconclusive.
type Result struct {
	Peers             []Peer `json:"peers"`
	NodesContacted    uint32 `json:"nodes_contacted"`
	DHTResponses      uint32 `json:"dht_responses"`
	TraversalComplete bool   `json:"traversal_complete"`
	TimedOut          bool   `json:"timed_out"`
	PeerLimitReached  bool   `json:"peer_limit_reached"`
}

// Discover queries the Mainline DHT without sending announce_peer messages.
// It does not connect to discovered peers or request torrent data.
func Discover(parent context.Context, infoHash [20]byte, options Options) (Result, error) {
	blockNonPublic := len(options.BootstrapNodes) == 0
	return discoverWithFactory(parent, infoHash, options, func(addrs []dht.Addr) (dhtNode, error) {
		return newLibraryNodeWithBlocklist(addrs, blockNonPublic)
	})
}

type publicIPBlocklist struct{}

func (publicIPBlocklist) Lookup(ip net.IP) (iplist.Range, bool) {
	addr, ok := netip.AddrFromSlice(ip)
	if !ok || !netutil.IsPublicUnicast(addr) {
		return iplist.Range{Description: "non-public IP"}, true
	}
	return iplist.Range{}, false
}

func (publicIPBlocklist) NumRanges() int { return 1 }

type lookupStream interface {
	Peers() <-chan dht.PeersValues
	NumContacted() uint32
	Close()
}

type dhtNode interface {
	Discover([20]byte) (lookupStream, error)
	Close()
}

type nodeExporter interface {
	Nodes() []dht.Peer
}

type nodeCounter interface {
	NumNodes() int
}

type nodeFactory func([]dht.Addr) (dhtNode, error)

type libraryNode struct{ server *dht.Server }

func newLibraryNode(bootstrapAddrs []dht.Addr) (dhtNode, error) {
	return newLibraryNodeWithBlocklist(bootstrapAddrs, true)
}

func newLibraryNodeWithBlocklist(bootstrapAddrs []dht.Addr, blockNonPublic bool) (dhtNode, error) {
	config := dht.NewDefaultServerConfig()
	config.Passive = true // Do not answer inbound DHT queries as a peer source.
	if blockNonPublic {
		config.IPBlocklist = publicIPBlocklist{}
	}
	config.StartingNodes = func() ([]dht.Addr, error) {
		return bootstrapAddrs, nil
	}
	server, err := dht.NewServer(config)
	if err != nil {
		return nil, fmt.Errorf("start DHT node: %w", err)
	}
	return &libraryNode{server: server}, nil
}

func (n *libraryNode) Discover(infoHash [20]byte) (lookupStream, error) {
	traversal, err := n.server.AnnounceTraversal(infoHash)
	if err != nil {
		return nil, fmt.Errorf("start DHT lookup: %w", err)
	}
	return &libraryStream{traversal: traversal}, nil
}

func (n *libraryNode) Nodes() []dht.Peer {
	infos := n.server.Nodes()
	peers := make([]dht.Peer, 0, len(infos))
	for _, info := range infos {
		peers = append(peers, dht.Peer{IP: info.Addr.IP, Port: info.Addr.Port})
	}
	return peers
}

func (n *libraryNode) NumNodes() int { return n.server.NumNodes() }

func (n *libraryNode) Close() { n.server.Close() }

type libraryStream struct{ traversal *dht.Announce }

func (s *libraryStream) Peers() <-chan dht.PeersValues { return s.traversal.Peers }
func (s *libraryStream) NumContacted() uint32          { return s.traversal.NumContacted() }
func (s *libraryStream) Close()                        { s.traversal.Close() }

func normalizeOptions(parent context.Context, options Options) (time.Duration, int, error) {
	if parent == nil {
		return 0, 0, errors.New("context must not be nil")
	}
	timeout := options.Timeout
	if timeout == 0 {
		timeout = defaultTimeout
	}
	if timeout < 0 || timeout > maxTimeout {
		return 0, 0, fmt.Errorf("timeout must be between 1ns and %s", maxTimeout)
	}
	limit := options.MaxPeers
	if limit == 0 {
		limit = defaultMaxPeers
	}
	if limit < 1 || limit > maxPeers {
		return 0, 0, fmt.Errorf("max peers must be between 1 and %d", maxPeers)
	}
	return timeout, limit, nil
}

func resolveAndStart(parent, lookupCtx context.Context, timeout time.Duration, options Options, cachePath string, factory nodeFactory) (dhtNode, bool, error) {
	var starting []dht.Addr
	if len(options.BootstrapNodes) > 0 {
		// Reserve most of the window for traversal if one bootstrap DNS lookup stalls.
		dnsCtx, stopDNS := context.WithTimeout(lookupCtx, max(time.Nanosecond, timeout/3))
		addrs, err := resolveBootstrapNodes(dnsCtx, options.BootstrapNodes)
		stopDNS()
		if err != nil {
			if parent.Err() != nil {
				return nil, false, parent.Err()
			}
			if errors.Is(err, context.DeadlineExceeded) || errors.Is(lookupCtx.Err(), context.DeadlineExceeded) {
				return nil, true, nil
			}
			return nil, false, err
		}
		starting = addrs
	} else {
		var cached []dht.Addr
		if cachePath != "" {
			if loaded, err := loadCachedNodes(cachePath, time.Now()); err == nil {
				cached = loaded
			}
		}
		dnsCtx, stopDNS := context.WithTimeout(lookupCtx, max(time.Nanosecond, timeout/3))
		resolved, err := resolveBootstrapNodes(dnsCtx, dht.DefaultGlobalBootstrapHostPorts)
		stopDNS()
		resolved = filterPublicDHTAddrs(resolved)
		if len(resolved) == 0 && len(cached) == 0 {
			if parent.Err() != nil {
				return nil, false, parent.Err()
			}
			if errors.Is(err, context.DeadlineExceeded) || errors.Is(lookupCtx.Err(), context.DeadlineExceeded) {
				return nil, true, nil
			}
			if err != nil {
				return nil, false, err
			}
			return nil, false, errors.New("resolve DHT bootstrap nodes: no public unicast addresses resolved")
		}
		starting = mergeStartingNodes(cached, resolved)
	}

	if parent.Err() != nil {
		return nil, false, parent.Err()
	}
	if errors.Is(lookupCtx.Err(), context.DeadlineExceeded) {
		return nil, true, nil
	}

	node, err := factory(starting)
	if err != nil {
		return nil, false, err
	}
	return node, false, nil
}

func discoverWithFactory(parent context.Context, infoHash [20]byte, options Options, factory nodeFactory) (Result, error) {
	timeout, limit, err := normalizeOptions(parent, options)
	if err != nil {
		return Result{}, err
	}
	lookupCtx, cancel := context.WithTimeout(parent, timeout)
	defer cancel()
	result := Result{Peers: make([]Peer, 0)}

	node, timedOut, err := resolveAndStart(parent, lookupCtx, timeout, options, "", factory)
	if err != nil {
		return result, err
	}
	if timedOut {
		result.TimedOut = true
		return result, nil
	}
	defer node.Close()

	return collectPeers(parent, lookupCtx, infoHash, options, node, limit)
}

func collectPeers(parent, lookupCtx context.Context, infoHash [20]byte, options Options, node dhtNode, limit int) (Result, error) {
	result := Result{Peers: make([]Peer, 0)}
	traversal, err := node.Discover(infoHash)
	if err != nil {
		return result, err
	}
	defer traversal.Close()

	seen := make(map[string]struct{}, limit)
	for {
		select {
		case values, ok := <-traversal.Peers():
			if !ok {
				result.TraversalComplete = true
				result.NodesContacted = traversal.NumContacted()
				return result, nil
			}
			result.DHTResponses++
			for _, peer := range values.Peers {
				item, key, ok := canonicalPeer(peer)
				if !ok {
					continue
				}
				if _, exists := seen[key]; exists {
					continue
				}
				seen[key] = struct{}{}
				result.Peers = append(result.Peers, item)
				if options.OnPeer != nil {
					options.OnPeer(item)
				}
				if len(result.Peers) == limit {
					result.PeerLimitReached = true
					result.NodesContacted = traversal.NumContacted()
					return result, nil
				}
			}
		case <-lookupCtx.Done():
			result.NodesContacted = traversal.NumContacted()
			if parent.Err() != nil {
				return result, parent.Err()
			}
			result.TimedOut = errors.Is(lookupCtx.Err(), context.DeadlineExceeded)
			return result, nil
		}
	}
}

func canonicalPeer(peer dht.Peer) (Peer, string, bool) {
	if peer.IP == nil {
		return Peer{}, "", false
	}
	key, ok := netutil.ParseCanonicalPeer(peer.IP.String(), peer.Port)
	if !ok {
		return Peer{}, "", false
	}
	ap, err := netip.ParseAddrPort(key)
	if err != nil {
		return Peer{}, "", false
	}
	return Peer{IP: ap.Addr().String(), Port: int(ap.Port())}, key, true
}

func validPeer(peer dht.Peer) bool {
	_, _, ok := canonicalPeer(peer)
	return ok
}

func resolveBootstrapNodes(ctx context.Context, hostPorts []string) ([]dht.Addr, error) {
	if len(hostPorts) == 0 || len(hostPorts) > maxBootstrapHosts {
		return nil, fmt.Errorf("bootstrap node count must be between 1 and %d", maxBootstrapHosts)
	}
	type bootstrapTarget struct {
		host string
		port int
	}
	targets := make([]bootstrapTarget, len(hostPorts))
	for i, hostPort := range hostPorts {
		host, portText, err := net.SplitHostPort(hostPort)
		if err != nil {
			return nil, fmt.Errorf("invalid bootstrap address %q: %w", hostPort, err)
		}
		port, err := strconv.Atoi(portText)
		if err != nil || port < 1 || port > 65535 {
			return nil, fmt.Errorf("invalid bootstrap port in %q", hostPort)
		}
		targets[i] = bootstrapTarget{host: host, port: port}
	}

	type lookupResult struct {
		addresses []dht.Addr
		err       error
	}
	results := make(chan lookupResult, len(targets))
	var wg sync.WaitGroup
	for _, target := range targets {
		wg.Add(1)
		go func(host string, port int) {
			defer wg.Done()
			ips, err := lookupBootstrapIP(ctx, host)
			resolved := make([]dht.Addr, 0, len(ips))
			for _, ip := range ips {
				resolved = append(resolved, dht.NewAddr(&net.UDPAddr{IP: net.IP(ip.AsSlice()), Port: port}))
			}
			results <- lookupResult{addresses: resolved, err: err}
		}(target.host, target.port)
	}
	go func() {
		wg.Wait()
		close(results)
	}()

	seen := make(map[string]struct{})
	addresses := make([]dht.Addr, 0, maxBootstrapAddrs)
	var lookupErrors []error
	for result := range results {
		if result.err != nil {
			lookupErrors = append(lookupErrors, result.err)
		}
		for _, address := range result.addresses {
			if len(addresses) >= maxBootstrapAddrs {
				break
			}
			if _, exists := seen[address.String()]; exists {
				continue
			}
			seen[address.String()] = struct{}{}
			addresses = append(addresses, address)
		}
	}
	if len(addresses) == 0 {
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		if joined := errors.Join(lookupErrors...); joined != nil {
			return nil, fmt.Errorf("resolve DHT bootstrap nodes: %w", joined)
		}
		return nil, errors.New("resolve DHT bootstrap nodes: no addresses resolved")
	}
	return addresses, nil
}

func lookupBootstrapIP(ctx context.Context, host string) ([]netip.Addr, error) {
	if ip, err := netip.ParseAddr(strings.Trim(host, "[]")); err == nil {
		return []netip.Addr{ip}, nil
	}
	return net.DefaultResolver.LookupNetIP(ctx, "ip", host)
}

func loadCachedNodes(path string, now time.Time) ([]dht.Addr, error) {
	if path == "" {
		return nil, nil
	}
	data, err := cacheutil.ReadBoundedFile(path, maxCacheFileBytes)
	if err != nil {
		return nil, err
	}
	var entries []cachedNode
	if err := json.Unmarshal(data, &entries); err != nil {
		return nil, err
	}

	nowUnix := now.Unix()
	maxAgeSec := int64(cachedNodeTTL / time.Second)
	maxFutureSec := int64(cachedNodeFutureSkew / time.Second)
	seen := make(map[string]struct{}, maxCachedNodes)
	addrs := make([]dht.Addr, 0, min(len(entries), maxCachedNodes))
	for _, entry := range entries {
		if entry.SeenUnix <= 0 || nowUnix-entry.SeenUnix > maxAgeSec || entry.SeenUnix-nowUnix > maxFutureSec {
			continue
		}
		key, ok := netutil.ParseCanonicalPeer(entry.IP, entry.Port)
		if !ok {
			continue
		}
		if _, exists := seen[key]; exists {
			continue
		}
		ap, err := netip.ParseAddrPort(key)
		if err != nil {
			continue
		}
		seen[key] = struct{}{}
		addrs = append(addrs, dht.NewAddr(&net.UDPAddr{IP: net.IP(ap.Addr().AsSlice()), Port: int(ap.Port())}))
		if len(addrs) >= maxCachedNodes {
			break
		}
	}
	return addrs, nil
}

func saveCachedNodes(path string, peers []dht.Peer, now time.Time) error {
	if path == "" {
		return nil
	}
	nowUnix := now.Unix()
	seen := make(map[string]struct{}, maxCachedNodes)
	entries := make([]cachedNode, 0, min(len(peers), maxCachedNodes))
	for _, peer := range peers {
		item, key, ok := canonicalPeer(peer)
		if !ok {
			continue
		}
		if _, exists := seen[key]; exists {
			continue
		}
		seen[key] = struct{}{}
		entries = append(entries, cachedNode{IP: item.IP, Port: item.Port, SeenUnix: nowUnix})
		if len(entries) >= maxCachedNodes {
			break
		}
	}
	if len(entries) == 0 {
		return nil
	}
	data, err := json.Marshal(entries)
	if err != nil {
		return err
	}
	if len(data) > maxCacheFileBytes {
		return fmt.Errorf("cached DHT nodes exceed %d bytes", maxCacheFileBytes)
	}
	return cacheutil.WriteAtomic(path, data)
}

func mergeStartingNodes(cached, bootstrap []dht.Addr) []dht.Addr {
	merged := make([]dht.Addr, 0, min(len(cached)+len(bootstrap), maxStartingNodes))
	seen := make(map[string]struct{}, maxStartingNodes)
	for _, list := range [][]dht.Addr{cached, bootstrap} {
		for _, addr := range list {
			if len(merged) >= maxStartingNodes {
				return merged
			}
			key := addr.String()
			if _, exists := seen[key]; exists {
				continue
			}
			seen[key] = struct{}{}
			merged = append(merged, addr)
		}
	}
	return merged
}

func exportNodes(node dhtNode) []dht.Peer {
	exporter, ok := node.(nodeExporter)
	if !ok {
		return nil
	}
	return exporter.Nodes()
}

func filterPublicDHTAddrs(addrs []dht.Addr) []dht.Addr {
	if len(addrs) == 0 {
		return nil
	}
	filtered := make([]dht.Addr, 0, len(addrs))
	for _, addr := range addrs {
		ip := addr.IP()
		if ip == nil {
			continue
		}
		if netAddr, ok := netip.AddrFromSlice(ip); ok && netutil.IsPublicUnicast(netAddr) {
			filtered = append(filtered, addr)
		}
	}
	return filtered
}

func nodeCount(node dhtNode) int {
	if counter, ok := node.(nodeCounter); ok {
		return counter.NumNodes()
	}
	return 0
}

// Session keeps one routing table alive across independent, bounded lookups.
// Each lookup still collects a fresh peer sample. Close after callers finish.
type Session struct {
	mu           sync.Mutex
	node         dhtNode
	closed       bool
	initializing bool
	initDone     chan struct{}
	cachePath    string
	factory      nodeFactory
}

// NewSession creates a DHT session without persistent node caching.
func NewSession() *Session { return NewSessionWithCache("") }

// NewSessionWithCache creates a DHT session that loads and persists public
// routing-table nodes at cachePath when non-empty.
func NewSessionWithCache(cachePath string) *Session {
	return &Session{cachePath: cachePath}
}

func (s *Session) acquireNode(parent, lookupCtx context.Context, timeout time.Duration, options Options) (dhtNode, bool, error) {
	for {
		s.mu.Lock()
		if s.closed {
			s.mu.Unlock()
			return nil, false, errors.New("discovery session closed")
		}
		if lookupCtx.Err() != nil {
			s.mu.Unlock()
			if parent.Err() != nil {
				return nil, false, parent.Err()
			}
			if errors.Is(lookupCtx.Err(), context.DeadlineExceeded) {
				return nil, true, nil
			}
			return nil, false, lookupCtx.Err()
		}
		if s.node != nil {
			node := s.node
			s.mu.Unlock()
			return node, false, nil
		}
		if s.initializing {
			wait := s.initDone
			s.mu.Unlock()
			select {
			case <-wait:
				continue
			case <-lookupCtx.Done():
				if parent.Err() != nil {
					return nil, false, parent.Err()
				}
				if errors.Is(lookupCtx.Err(), context.DeadlineExceeded) {
					return nil, true, nil
				}
				return nil, false, lookupCtx.Err()
			}
		}
		s.initializing = true
		done := make(chan struct{})
		s.initDone = done
		cachePath := s.cachePath
		factory := s.factory
		if factory == nil {
			blockNonPublic := len(options.BootstrapNodes) == 0
			factory = func(addrs []dht.Addr) (dhtNode, error) {
				return newLibraryNodeWithBlocklist(addrs, blockNonPublic)
			}
		}
		s.mu.Unlock()

		node, timedOut, err := resolveAndStart(parent, lookupCtx, timeout, options, cachePath, factory)

		s.mu.Lock()
		s.initializing = false
		s.initDone = nil
		close(done)
		if err != nil || timedOut {
			s.mu.Unlock()
			return nil, timedOut, err
		}
		if s.closed {
			s.mu.Unlock()
			node.Close()
			return nil, false, errors.New("discovery session closed")
		}
		s.node = node
		s.mu.Unlock()
		return node, false, nil
	}
}

func (s *Session) Discover(parent context.Context, hash [20]byte, options Options) (Result, error) {
	timeout, limit, err := normalizeOptions(parent, options)
	if err != nil {
		return Result{}, err
	}
	ctx, cancel := context.WithTimeout(parent, timeout)
	defer cancel()

	node, timedOut, err := s.acquireNode(parent, ctx, timeout, options)
	if err != nil {
		return Result{Peers: make([]Peer, 0)}, err
	}
	if timedOut {
		return Result{Peers: make([]Peer, 0), TimedOut: true}, nil
	}
	result, err := collectPeers(parent, ctx, hash, options, node, limit)
	if s.cachePath != "" {
		s.mu.Lock()
		var snapshot []dht.Peer
		if !s.closed && s.node == node && nodeCount(node) >= saveNodeThreshold {
			snapshot = exportNodes(node)
		}
		s.mu.Unlock()
		if len(snapshot) > 0 {
			_ = saveCachedNodes(s.cachePath, snapshot, time.Now())
		}
	}
	return result, err
}

func (s *Session) Close() {
	s.mu.Lock()
	if s.closed {
		s.mu.Unlock()
		return
	}
	s.closed = true
	node := s.node
	s.node = nil
	cachePath := s.cachePath
	var snapshot []dht.Peer
	if cachePath != "" && node != nil && nodeCount(node) >= saveNodeThreshold {
		snapshot = exportNodes(node)
	}
	s.mu.Unlock()
	if node != nil {
		node.Close()
	}
	if len(snapshot) > 0 {
		_ = saveCachedNodes(cachePath, snapshot, time.Now())
	}
}

// NodeCount reports the current routing table size for comparison diagnostics.
func (s *Session) NodeCount() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return nodeCount(s.node)
}
