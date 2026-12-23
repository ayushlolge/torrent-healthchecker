package peercheck

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/binary"
	"io"
	"math/bits"
	"time"

	"github.com/torrent-healthchecker/torrent-healthchecker/internal/discovery"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/netutil"
)

const (
	maxSamplePeers      = 24
	maxSampleConcurrent = 8
	samplePeerTimeout   = 3 * time.Second
	maxExchangeFrames   = 2048
	maxExchangeControl  = 32
	maxLazyHaveFrames   = 32
	lazyHaveWindow      = 256 * time.Millisecond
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
	haves   []uint32
}

// PendingPieceCount tells a session to retain bounded availability messages
// until a provider supplies the piece count. Zero requests a handshake only.
const PendingPieceCount = -1

// Sample checks up to 24 distinct canonical public TCP peers with at most 8
// concurrent connections. Each connection has three seconds, bounded further by
// parent cancellation. pieceCount can be zero.
func Sample(parent context.Context, hash [20]byte, peers []discovery.Peer, pieceCount int) Report {
	incoming := make(chan discovery.Peer, len(peers))
	for _, p := range peers {
		incoming <- p
	}
	close(incoming)
	return SampleStream(parent, hash, incoming, pieceCount)
}

// SampleStream starts checks as endpoints arrive. The caller closes incoming
// after discovery ends. A late endpoint receives the same three seconds as an
// early endpoint, with at most eight concurrent connections and 24 peers total.
func SampleStream(parent context.Context, hash [20]byte, incoming <-chan discovery.Peer, pieceCount int) Report {
	var id [20]byte
	rand.Read(id[:])
	return sampleStream(parent, incoming, func(ctx context.Context, p discovery.Peer) observation {
		canonical, ok := netutil.ParseCanonicalPeer(p.IP, p.Port)
		if !ok {
			return observation{}
		}
		c, err := dialPublicPeer(ctx, canonical)
		if err != nil {
			return observation{}
		}
		defer c.Close()
		stop := context.AfterFunc(ctx, func() { c.Close() })
		defer stop()
		deadline, _ := ctx.Deadline()
		c.SetDeadline(deadline)
		state := exchangeStateWithDeadline(c, hash, id, pieceCount, deadline)
		return observation{canonical, state.active, state.field, state.kind, state.haves}
	}, pieceCount)
}

func sampleStream(ctx context.Context, incoming <-chan discovery.Peer, check func(context.Context, discovery.Peer) observation, pieceCount int) Report {
	var report Report
	replies := make(chan observation, maxSampleConcurrent)
	seen := make(map[string]bool, maxSamplePeers)
	queue := make([]discovery.Peer, 0, maxSamplePeers)
	active := 0
	cancelled := ctx.Done()

	start := func(p discovery.Peer) {
		active++
		report.Checked++
		go func() {
			peerCtx, cancel := context.WithTimeout(ctx, samplePeerTimeout)
			defer cancel()
			replies <- check(peerCtx, p)
		}()
	}

	var union []byte
	for incoming != nil || active > 0 || (len(queue) > 0 && ctx.Err() == nil) {
		for active < maxSampleConcurrent && len(queue) > 0 && ctx.Err() == nil {
			p := queue[0]
			queue = queue[1:]
			start(p)
		}
		if ctx.Err() != nil {
			incoming, cancelled, queue = nil, nil, nil
		}
		if incoming == nil && active == 0 {
			break
		}
		select {
		case <-cancelled:
			incoming, cancelled, queue = nil, nil, nil
		case p, ok := <-incoming:
			if !ok {
				incoming = nil
				continue
			}
			if ctx.Err() != nil {
				incoming, cancelled, queue = nil, nil, nil
				continue
			}
			canonical, valid := netutil.ParseCanonicalPeer(p.IP, p.Port)
			if !valid || seen[canonical] {
				continue
			}
			seen[canonical] = true
			if len(seen) == maxSamplePeers {
				incoming = nil
			}
			if active < maxSampleConcurrent {
				start(p)
			} else {
				queue = append(queue, p)
			}
		case r := <-replies:
			active--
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
	haves    []uint32
}

// WithPieceCount validates maps retained during a metadata-less session.
// Until the checked metadata arrives these observations count only as handshakes.
func (r Report) WithPieceCount(pieces int) Report {
	if pieces <= 0 || pieces > 8<<20 || len(r.pendingMaps) == 0 {
		return r
	}
	var union []byte
	for _, obs := range r.pendingMaps {
		var field []byte
		if obs.kind == 5 && len(obs.haves) > 0 {
			field = havesField(obs.haves, pieces)
		} else {
			field = pieceField(obs.kind, obs.field, pieces)
		}
		union = r.observe(union, false, source{obs.address, field}, pieces)
	}
	for _, b := range union {
		r.Covered += bits.OnesCount8(b)
	}
	r.repeated, r.pendingMaps = nil, nil
	return r
}

func havesField(haves []uint32, pieces int) []byte {
	if pieces <= 0 || pieces > 8<<20 || len(haves) == 0 {
		return nil
	}
	size := (pieces + 7) / 8
	field := make([]byte, size)
	for _, idx := range haves {
		if idx >= uint32(pieces) {
			return nil
		}
		field[idx/8] |= 128 >> uint(idx%8)
	}
	return field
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
	return exchangeStateWithDeadline(c, hash, id, pieces, time.Time{})
}

func exchangeStateWithDeadline(c io.ReadWriter, hash, id [20]byte, pieces int, prevDeadline time.Time) handshake {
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
	var skip [12]byte
	for total, control := 0, 0; total < maxExchangeFrames && control < maxExchangeControl; total++ {
		var header [4]byte
		if _, err := io.ReadFull(c, header[:]); err != nil {
			return state
		}
		length := binary.BigEndian.Uint32(header[:])
		if length == 0 {
			control++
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
			control++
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
			if _, err := io.ReadFull(c, index[:]); err != nil {
				return state
			}
			idx := binary.BigEndian.Uint32(index[:])
			if (pieces > 0 && idx >= uint32(pieces)) || (pieces == PendingPieceCount && idx >= 8<<20) {
				return state
			}
			// An individual Have before Bitfield does not describe the remaining pieces.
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
		case 13, 17:
			if !fast || length != 5 {
				return state
			}
			control++
			if _, err := io.ReadFull(c, skip[:4]); err != nil {
				return state
			}
		case 16:
			if !fast || length != 13 {
				return state
			}
			control++
			if _, err := io.ReadFull(c, skip[:12]); err != nil {
				return state
			}
		case 14:
			if !fast || length != 1 {
				return state
			}
			state.kind = 14
			if pieces > 0 {
				state.field = pieceField(14, nil, pieces)
			}
			return state
		case 15:
			if !fast || length != 1 {
				return state
			}
			state.kind = 15
			collectLazyHaves(c, &state, pieces, prevDeadline, total+1, control+1)
			return state
		default:
			return state
		}
	}
	return state
}

func collectLazyHaves(c io.ReadWriter, state *handshake, pieces int, prevDeadline time.Time, total, control int) {
	if dl, ok := c.(interface{ SetReadDeadline(time.Time) error }); ok {
		window := time.Now().Add(lazyHaveWindow)
		if !prevDeadline.IsZero() && prevDeadline.Before(window) {
			window = prevDeadline
		}
		dl.SetReadDeadline(window)
		defer dl.SetReadDeadline(prevDeadline)
	}
	var haves []uint32
	var skip [12]byte
loop:
	for ; total < maxExchangeFrames && control < maxExchangeControl && len(haves) < maxLazyHaveFrames; total++ {
		var header [4]byte
		if _, err := io.ReadFull(c, header[:]); err != nil {
			break
		}
		length := binary.BigEndian.Uint32(header[:])
		if length == 0 {
			control++
			continue
		}
		var kind [1]byte
		if _, err := io.ReadFull(c, kind[:]); err != nil {
			break
		}
		switch kind[0] {
		case 0, 1, 2, 3:
			if length != 1 {
				break loop
			}
			control++
			if kind[0] == 0 {
				state.unchoked = false
			}
			if kind[0] == 1 {
				state.unchoked = true
			}
		case 4:
			if length != 5 {
				break loop
			}
			var index [4]byte
			if _, err := io.ReadFull(c, index[:]); err != nil {
				break loop
			}
			idx := binary.BigEndian.Uint32(index[:])
			if (pieces > 0 && idx >= uint32(pieces)) || (pieces == PendingPieceCount && idx >= 8<<20) {
				break loop
			}
			haves = append(haves, idx)
		case 13, 17:
			if length != 5 {
				break loop
			}
			control++
			if _, err := io.ReadFull(c, skip[:4]); err != nil {
				break loop
			}
		case 16:
			if length != 13 {
				break loop
			}
			control++
			if _, err := io.ReadFull(c, skip[:12]); err != nil {
				break loop
			}
		default:
			break loop
		}
	}
	if len(haves) > 0 {
		state.kind = 5
		state.haves = haves
		if pieces > 0 {
			state.field = havesField(haves, pieces)
		}
		return
	}
	if pieces > 0 {
		state.field = pieceField(15, nil, pieces)
	}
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
