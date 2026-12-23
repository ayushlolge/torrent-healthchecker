package peercheck

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/binary"
	"io"
	"math/bits"
	"net"
	"net/netip"
	"time"

	"github.com/torrent-healthchecker/torrent-healthchecker/internal/discovery"
)

type Report struct {
	Checked, Active, Maps, Complete, Covered int
	Singles                                  int
	sources                                  []source
	repeated                                 []byte
	pendingMaps                              []observation
}
type source struct {
	address string
	field   []byte
}

type observation struct {
	address string
	active  bool
	field   []byte
	kind    byte
}

// PendingPieceCount tells a session to retain bounded availability messages
// until a provider supplies the piece count. Zero requests a handshake only.
const PendingPieceCount = -1

// Sample checks up to eight distinct public TCP peers. Each connection has four
// seconds, bounded further by parent cancellation. pieceCount can be zero.
func Sample(parent context.Context, hash [20]byte, peers []discovery.Peer, pieceCount int) Report {
	incoming := make(chan discovery.Peer, len(peers))
	for _, p := range peers {
		incoming <- p
	}
	close(incoming)
	return SampleStream(parent, hash, incoming, pieceCount)
}

// SampleStream starts checks as endpoints arrive. The caller closes incoming
// after discovery ends. A late endpoint receives the same four seconds as an
// early endpoint, with at most eight concurrent connections per candidate.
func SampleStream(parent context.Context, hash [20]byte, incoming <-chan discovery.Peer, pieceCount int) Report {
	var id [20]byte
	rand.Read(id[:])
	return sampleStream(parent, incoming, func(ctx context.Context, p discovery.Peer) observation {
		c, err := (&net.Dialer{}).DialContext(ctx, "tcp", p.Address())
		if err != nil {
			return observation{}
		}
		defer c.Close()
		stop := context.AfterFunc(ctx, func() { c.Close() })
		defer stop()
		deadline, _ := ctx.Deadline()
		c.SetDeadline(deadline)
		state := exchangeState(c, hash, id, pieceCount)
		return observation{p.Address(), state.active, state.field, state.kind}
	}, pieceCount)
}

func sampleStream(ctx context.Context, incoming <-chan discovery.Peer, check func(context.Context, discovery.Peer) observation, pieceCount int) Report {
	var report Report
	replies := make(chan observation, 8)
	seen := make(map[string]bool, 8)
collect:
	for report.Checked < 8 {
		select {
		case <-ctx.Done():
			break collect
		case p, ok := <-incoming:
			if !ok {
				break collect
			}
			if !publicPeer(p) || seen[p.Address()] {
				continue
			}
			if ctx.Err() != nil {
				break collect
			}
			seen[p.Address()] = true
			report.Checked++
			go func() {
				peerCtx, cancel := context.WithTimeout(ctx, 4*time.Second)
				defer cancel()
				replies <- check(peerCtx, p)
			}()
		}
	}
	var union []byte
	for range report.Checked {
		r := <-replies
		if pieceCount == PendingPieceCount {
			if r.active {
				report.Active++
			}
			if r.kind != 0 {
				report.pendingMaps = append(report.pendingMaps, r)
			}
			continue
		}
		union = report.observe(union, r.active, source{r.address, r.field}, pieceCount)
	}
	for _, b := range union {
		report.Covered += bits.OnesCount8(b)
	}
	report.repeated = nil
	return report
}

type handshake struct {
	active   bool
	field    []byte
	unchoked bool
	kind     byte
}

// WithPieceCount validates maps retained during a metadata-less session.
// Until the checked metadata arrives these observations count only as handshakes.
func (r Report) WithPieceCount(pieces int) Report {
	if pieces <= 0 || pieces > 8<<20 || len(r.pendingMaps) == 0 {
		return r
	}
	var union []byte
	for _, obs := range r.pendingMaps {
		field := pieceField(obs.kind, obs.field, pieces)
		union = r.observe(union, false, source{obs.address, field}, pieces)
	}
	for _, b := range union {
		r.Covered += bits.OnesCount8(b)
	}
	r.repeated, r.pendingMaps = nil, nil
	return r
}

func pieceField(kind byte, raw []byte, pieces int) []byte {
	size := (pieces + 7) / 8
	spare := size*8 - pieces
	if kind == 5 {
		if len(raw) != size || raw[size-1]&byte((1<<spare)-1) != 0 {
			return nil
		}
		return raw
	}
	field := make([]byte, size)
	if kind == 14 {
		for i := range field {
			field[i] = 255
		}
		field[size-1] &= byte(255 << uint(spare))
	}
	return field
}

func exchange(c io.ReadWriter, hash, id [20]byte, pieces int) (bool, []byte) {
	state := exchangeState(c, hash, id, pieces)
	return state.active, state.field
}

func exchangeState(c io.ReadWriter, hash, id [20]byte, pieces int) handshake {
	var state handshake
	var hello, reply [68]byte
	copy(hello[:], "\x13BitTorrent protocol")
	hello[27] = 4 // BEP 6 Fast Extension, negotiated by both peers.
	copy(hello[28:], hash[:])
	copy(hello[48:], id[:])
	if n, err := c.Write(hello[:]); err != nil || n != len(hello) {
		return state
	}
	if _, err := io.ReadFull(c, reply[:]); err != nil || !bytes.Equal(reply[:20], hello[:20]) || !bytes.Equal(reply[28:48], hash[:]) || bytes.Equal(reply[48:], id[:]) {
		return state
	}
	state.active = true
	fast := reply[27]&4 != 0
	if fast {
		// BEP 6 requires an availability message immediately after negotiation.
		// The checker retains no payload and therefore always has no pieces.
		if err := sendFrame(c, []byte{15}); err != nil {
			return state
		}
	}
	if pieces < PendingPieceCount || pieces == 0 || pieces > 8<<20 {
		return state
	}
	size := (pieces + 7) / 8
	for range 16 {
		var header [4]byte
		if _, err := io.ReadFull(c, header[:]); err != nil {
			return state
		}
		length := binary.BigEndian.Uint32(header[:])
		if length == 0 {
			continue
		}
		var kind [1]byte
		if _, err := io.ReadFull(c, kind[:]); err != nil {
			return state
		}
		switch kind[0] {
		case 0, 1, 2, 3:
			if length != 1 {
				return state
			}
			if kind[0] == 0 {
				state.unchoked = false
			}
			if kind[0] == 1 {
				state.unchoked = true
			}
		case 4:
			if length != 5 {
				return state
			}
			var index [4]byte
			if _, err := io.ReadFull(c, index[:]); err != nil || (pieces > 0 && binary.BigEndian.Uint32(index[:]) >= uint32(pieces)) {
				return state
			}
			// An individual Have does not describe the remaining pieces.
		case 5:
			if length <= 1 || length > 1+(1<<20) || (pieces > 0 && length != uint32(size+1)) {
				return state
			}
			field := make([]byte, length-1)
			if _, err := io.ReadFull(c, field); err != nil {
				return state
			}
			if pieces > 0 {
				field = pieceField(5, field, pieces)
			}
			state.field = field
			state.kind = 5
			return state
		case 14, 15:
			if !fast || length != 1 {
				return state
			}
			state.kind = kind[0]
			if pieces > 0 {
				state.field = pieceField(kind[0], nil, pieces)
			}
			return state
		default:
			return state
		}
	}
	return state
}

func publicPeer(p discovery.Peer) bool {
	addr, err := netip.ParseAddr(p.IP)
	if err != nil {
		return false
	}
	addr = addr.Unmap()
	return addr.IsGlobalUnicast() && !addr.IsPrivate() && !netip.MustParsePrefix("100.64.0.0/10").Contains(addr) && p.Port > 0 && p.Port <= 65535
}

func (r *Report) observe(union []byte, active bool, s source, pieces int) []byte {
	if active {
		r.Active++
	}
	if s.field == nil {
		return union
	}
	r.sources = append(r.sources, s)
	r.Maps++
	if union == nil {
		union = make([]byte, len(s.field))
		r.repeated = make([]byte, len(s.field))
	}
	count := 0
	for i, b := range s.field {
		overlap := union[i] & b
		r.Singles += bits.OnesCount8(b&^union[i]) - bits.OnesCount8(overlap&^r.repeated[i])
		r.repeated[i] |= overlap
		union[i] |= b
		count += bits.OnesCount8(b)
	}
	if count == pieces {
		r.Complete++
	}
	return union
}
