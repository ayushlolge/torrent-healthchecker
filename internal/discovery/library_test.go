package discovery

import (
	"context"
	"net"
	"sync/atomic"
	"testing"
	"time"

	"github.com/anacrolix/dht/v2/krpc"
	"github.com/anacrolix/torrent/bencode"
)

// Exercise the actual pinned DHT library and wire codec, rather than a fake
// traversal. A token is offered deliberately so an accidental announce is visible.
func TestLibraryUDPDiscoveryDoesNotAnnounce(t *testing.T) {
	server, err := net.ListenPacket("udp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	var requests, announces atomic.Int32
	done := make(chan struct{})
	go func() {
		defer close(done)
		buffer := make([]byte, 4096)
		for {
			n, address, err := server.ReadFrom(buffer)
			if err != nil {
				return
			}
			var query krpc.Msg
			if err := bencode.Unmarshal(buffer[:n], &query); err != nil {
				t.Errorf("invalid library query: %v", err)
				continue
			}
			if query.Q == "announce_peer" {
				announces.Add(1)
			}
			if query.Q == "get_peers" {
				requests.Add(1)
				if query.A == nil || query.A.InfoHash != (krpc.ID{9}) || !query.ReadOnly {
					t.Error("incorrect info hash or missing read-only flag")
				}
			}
			token := "test-token"
			body, err := bencode.Marshal(krpc.Msg{T: query.T, Y: krpc.YResponse,
				R: &krpc.Return{ID: krpc.ID{7}, Token: &token,
					Values: []krpc.NodeAddr{{IP: net.IPv4(192, 0, 2, 10), Port: 6881}}}})
			if err != nil {
				t.Error(err)
				return
			}
			if _, err := server.WriteTo(body, address); err != nil {
				return
			}
		}
	}()
	defer func() { server.Close(); <-done }()
	result, err := Discover(context.Background(), [20]byte{9}, Options{
		Timeout: 2 * time.Second, MaxPeers: 2, BootstrapNodes: []string{server.LocalAddr().String()},
	})
	if err != nil || len(result.Peers) != 1 || result.Peers[0].Address() != "192.0.2.10:6881" || result.DHTResponses != 1 || !result.TraversalComplete {
		t.Fatalf("real UDP traversal failed: %+v, %v", result, err)
	}
	if requests.Load() == 0 || announces.Load() != 0 {
		t.Fatal("missing get_peers or unexpected announce_peer", requests.Load(), announces.Load())
	}
}
