// Package discovery performs bounded, non-announcing BitTorrent DHT peer lookups.
package discovery

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/netip"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/anacrolix/dht/v2"
)

const (
	defaultTimeout    = 8 * time.Second
	maxTimeout        = 30 * time.Second
	defaultMaxPeers   = 64
	maxPeers          = 256
	maxBootstrapHosts = 8
	maxBootstrapAddrs = 32
)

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
	return discoverWithFactory(parent, infoHash, options, newLibraryNode)
}

type lookupStream interface {
	Peers() <-chan dht.PeersValues
	NumContacted() uint32
	Close()
}

type dhtNode interface {
	Discover([20]byte) (lookupStream, error)
	Close()
}

type nodeFactory func([]dht.Addr) (dhtNode, error)

type libraryNode struct{ server *dht.Server }

func newLibraryNode(bootstrapAddrs []dht.Addr) (dhtNode, error) {
	config := dht.NewDefaultServerConfig()
	config.Passive = true // Do not answer inbound DHT queries as a peer source.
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

func (n *libraryNode) Close() { n.server.Close() }

type libraryStream struct{ traversal *dht.Announce }

func (s *libraryStream) Peers() <-chan dht.PeersValues { return s.traversal.Peers }
func (s *libraryStream) NumContacted() uint32          { return s.traversal.NumContacted() }
func (s *libraryStream) Close()                        { s.traversal.Close() }

func discoverWithFactory(parent context.Context, infoHash [20]byte, options Options, factory nodeFactory) (Result, error) {
	if parent == nil {
		return Result{}, errors.New("context must not be nil")
	}
	timeout := options.Timeout
	if timeout == 0 {
		timeout = defaultTimeout
	}
	if timeout < 0 || timeout > maxTimeout {
		return Result{}, fmt.Errorf("timeout must be between 1ns and %s", maxTimeout)
	}
	limit := options.MaxPeers
	if limit == 0 {
		limit = defaultMaxPeers
	}
	if limit < 1 || limit > maxPeers {
		return Result{}, fmt.Errorf("max peers must be between 1 and %d", maxPeers)
	}

	lookupCtx, cancel := context.WithTimeout(parent, timeout)
	defer cancel()
	result := Result{Peers: make([]Peer, 0)}
	bootstrapHosts := options.BootstrapNodes
	if len(bootstrapHosts) == 0 {
		bootstrapHosts = dht.DefaultGlobalBootstrapHostPorts
	}
	// Reserve most of the window for traversal if one bootstrap DNS lookup stalls.
	dnsCtx, stopDNS := context.WithTimeout(lookupCtx, max(time.Nanosecond, timeout/3))
	bootstrapAddrs, err := resolveBootstrapNodes(dnsCtx, bootstrapHosts)
	stopDNS()
	if err != nil {
		if parent.Err() != nil {
			return result, parent.Err()
		}
		if errors.Is(err, context.DeadlineExceeded) || errors.Is(lookupCtx.Err(), context.DeadlineExceeded) {
			result.TimedOut = true
			return result, nil
		}
		return result, err
	}

	node, err := factory(bootstrapAddrs)
	if err != nil {
		return result, err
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
				if !validPeer(peer) {
					continue
				}
				item := Peer{IP: peer.IP.String(), Port: peer.Port}
				key := item.Address()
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

func validPeer(peer dht.Peer) bool {
	return peer.Port > 0 && peer.Port <= 65535 && peer.IP != nil && !peer.IP.IsUnspecified() && !peer.IP.IsMulticast() && (peer.IP.To4() != nil || peer.IP.To16() != nil)
}

func resolveBootstrapNodes(ctx context.Context, hostPorts []string) ([]dht.Addr, error) {
	if len(hostPorts) == 0 || len(hostPorts) > maxBootstrapHosts {
		return nil, fmt.Errorf("bootstrap node count must be between 1 and %d", maxBootstrapHosts)
	}
	type lookupResult struct {
		addresses []dht.Addr
		err       error
	}
	results := make(chan lookupResult, len(hostPorts))
	var wg sync.WaitGroup
	for _, hostPort := range hostPorts {
		host, portText, err := net.SplitHostPort(hostPort)
		if err != nil {
			return nil, fmt.Errorf("invalid bootstrap address %q: %w", hostPort, err)
		}
		port, err := strconv.Atoi(portText)
		if err != nil || port < 1 || port > 65535 {
			return nil, fmt.Errorf("invalid bootstrap port in %q", hostPort)
		}
		wg.Add(1)
		go func(host string, port int) {
			defer wg.Done()
			ips, err := lookupBootstrapIP(ctx, host)
			resolved := make([]dht.Addr, 0, len(ips))
			for _, ip := range ips {
				resolved = append(resolved, dht.NewAddr(&net.UDPAddr{IP: net.IP(ip.AsSlice()), Port: port}))
			}
			results <- lookupResult{addresses: resolved, err: err}
		}(host, port)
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

// Session keeps one routing table alive across independent, bounded lookups.
// Each lookup still collects a fresh peer sample. Close after callers finish.
type Session struct {
	mu      sync.Mutex
	node    dhtNode
	closed  bool
	factory nodeFactory
}

func NewSession() *Session { return &Session{factory: newLibraryNode} }

func (s *Session) Discover(parent context.Context, hash [20]byte, options Options) (Result, error) {
	if parent == nil {
		return Result{}, errors.New("context must not be nil")
	}
	timeout := options.Timeout
	if timeout == 0 {
		timeout = defaultTimeout
	}
	limit := options.MaxPeers
	if limit == 0 {
		limit = defaultMaxPeers
	}
	if timeout < 0 || timeout > maxTimeout || limit < 1 || limit > maxPeers {
		return Result{}, errors.New("invalid discovery bounds")
	}
	ctx, cancel := context.WithTimeout(parent, timeout)
	defer cancel()
	s.mu.Lock()
	if s.closed || ctx.Err() != nil {
		s.mu.Unlock()
		return Result{}, errors.New("discovery session closed or lookup cancelled")
	}
	if s.node == nil {
		hosts := options.BootstrapNodes
		if len(hosts) == 0 {
			hosts = dht.DefaultGlobalBootstrapHostPorts
		}
		dnsCtx, stop := context.WithTimeout(ctx, max(time.Nanosecond, timeout/3))
		addrs, err := resolveBootstrapNodes(dnsCtx, hosts)
		stop()
		if err == nil {
			s.node, err = s.factory(addrs)
		}
		if err != nil {
			s.mu.Unlock()
			if parent.Err() != nil {
				return Result{}, parent.Err()
			}
			if errors.Is(err, context.DeadlineExceeded) {
				return Result{Peers: []Peer{}, TimedOut: true}, nil
			}
			return Result{}, err
		}
	}
	node := s.node
	s.mu.Unlock()
	return collectPeers(parent, ctx, hash, options, node, limit)
}

func (s *Session) Close() {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.closed = true
	if s.node != nil {
		s.node.Close()
		s.node = nil
	}
}

// NodeCount reports the current routing table size for comparison diagnostics.
func (s *Session) NodeCount() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	if node, ok := s.node.(*libraryNode); ok {
		return node.server.NumNodes()
	}
	return 0
}
