package discovery

import (
	"context"
	"sync"
	"testing"
	"time"

	"github.com/anacrolix/dht/v2"
)

type reusableNode struct {
	mu              sync.Mutex
	lookups, closes int
}

func (n *reusableNode) Discover([20]byte) (lookupStream, error) {
	n.mu.Lock()
	n.lookups++
	n.mu.Unlock()
	ch := make(chan dht.PeersValues, 1)
	ch <- dht.PeersValues{Peers: []dht.Peer{{IP: []byte{192, 0, 2, 1}, Port: 6881}}}
	close(ch)
	return &fakeStream{peers: ch}, nil
}
func (n *reusableNode) Close() { n.mu.Lock(); defer n.mu.Unlock(); n.closes++ }

func TestSessionRetainsNodeAcrossConcurrentAndLaterLookups(t *testing.T) {
	node := &reusableNode{}
	creates := 0
	session := &Session{factory: func([]dht.Addr) (dhtNode, error) { creates++; return node, nil }}
	options := Options{Timeout: time.Second, BootstrapNodes: []string{"127.0.0.1:6881"}}
	var workers sync.WaitGroup
	for range 3 {
		workers.Add(1)
		go func() {
			defer workers.Done()
			r, err := session.Discover(context.Background(), [20]byte{}, options)
			if err != nil || len(r.Peers) != 1 {
				t.Errorf("%+v %v", r, err)
			}
		}()
	}
	workers.Wait()
	r, err := session.Discover(context.Background(), [20]byte{1}, options)
	if err != nil || len(r.Peers) != 1 || creates != 1 || node.lookups != 4 || node.closes != 0 {
		t.Fatal(r, err, creates, node)
	}
	session.Close()
	session.Close()
	if node.closes != 1 {
		t.Fatal("node not closed once")
	}
	if _, err = session.Discover(context.Background(), [20]byte{}, options); err == nil {
		t.Fatal("closed session accepted lookup")
	}
}
