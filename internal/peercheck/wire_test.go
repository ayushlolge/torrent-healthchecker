package peercheck

import (
	"context"
	"net"
	"testing"
	"time"
)

func TestDialPublicPeerRejectsNonPublicAndInvalid(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen loopback: %v", err)
	}
	defer ln.Close()

	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()

	for _, addr := range []string{
		ln.Addr().String(),
		"127.0.0.1:6881",
		"[::1]:6881",
		"[::ffff:127.0.0.1]:6881",
		"10.0.0.1:6881",
		"100.64.0.1:6881",
		"169.254.169.254:6881",
		"localhost:6881",
		"1.1.1.1:0",
		"1.1.1.1:65536",
		"invalid-address",
	} {
		conn, err := dialPublicPeer(ctx, addr)
		if err == nil {
			conn.Close()
			t.Fatalf("dialPublicPeer(%q) succeeded unexpectedly", addr)
		}
	}
}
