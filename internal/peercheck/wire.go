package peercheck

import (
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"net"
	"strconv"

	"github.com/torrent-healthchecker/torrent-healthchecker/internal/netutil"
)

const maxPiece = 4 << 20
const blockSize = 16 << 10

func frame(c io.Reader, maxLen uint32) ([]byte, error) {
	var head [4]byte
	if _, err := io.ReadFull(c, head[:]); err != nil {
		return nil, err
	}
	n := binary.BigEndian.Uint32(head[:])
	if n > maxLen {
		return nil, errors.New("peer frame exceeds limit")
	}
	b := make([]byte, n)
	read, err := io.ReadFull(c, b)
	return b[:read], err
}

func sendFrame(c io.Writer, b []byte) error {
	p := make([]byte, 4+len(b))
	binary.BigEndian.PutUint32(p, uint32(len(b)))
	copy(p[4:], b)
	n, err := c.Write(p)
	if err == nil && n != len(p) {
		return io.ErrShortWrite
	}
	return err
}

// dialPublicPeer validates that address is a canonical public unicast IP:port
// before opening a TCP connection.
func dialPublicPeer(ctx context.Context, address string) (net.Conn, error) {
	host, portStr, err := net.SplitHostPort(address)
	if err != nil {
		return nil, fmt.Errorf("invalid peer address %q: %w", address, err)
	}
	port, err := strconv.Atoi(portStr)
	if err != nil {
		return nil, fmt.Errorf("invalid peer port %q: %w", portStr, err)
	}
	canonical, ok := netutil.ParseCanonicalPeer(host, port)
	if !ok {
		return nil, fmt.Errorf("non-public or invalid peer address %q", address)
	}
	return (&net.Dialer{}).DialContext(ctx, "tcp", canonical)
}
