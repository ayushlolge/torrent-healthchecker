package peercheck

import (
	"bytes"
	"crypto/sha1"
	"encoding/binary"
	"fmt"
	"io"
	"testing"
	"time"
)

// pipelinePeer releases a flight of responses after a simulated round trip.
// Replies can arrive in reverse order, independent of the request offsets.
type pipelinePeer struct {
	data               []byte
	mode               string
	delay              time.Duration
	queued, ready      [][]byte
	current            *bytes.Reader
	isBlock            bool
	outstanding, peak  int
	flights, requested int
	seen               map[int]bool
}

func packet(body []byte) []byte {
	var out bytes.Buffer
	sendFrame(&out, body)
	return out.Bytes()
}

func (p *pipelinePeer) Write(wire []byte) (int, error) {
	if len(wire) < 5 || int(binary.BigEndian.Uint32(wire)) != len(wire)-4 {
		return 0, fmt.Errorf("invalid outgoing frame")
	}
	if wire[4] == 2 {
		p.ready = append(p.ready, packet([]byte{1}))
		return len(wire), nil
	}
	if len(wire) != 17 || wire[4] != 6 || binary.BigEndian.Uint32(wire[5:]) != 0 {
		return 0, fmt.Errorf("invalid block request")
	}
	offset, size := int(binary.BigEndian.Uint32(wire[9:])), int(binary.BigEndian.Uint32(wire[13:]))
	if p.seen == nil {
		p.seen = make(map[int]bool)
	}
	if offset < 0 || offset >= len(p.data) || size != min(blockSize, len(p.data)-offset) || p.seen[offset] {
		return 0, fmt.Errorf("duplicate or invalid requested range")
	}
	p.seen[offset] = true
	p.requested += size
	p.outstanding++
	p.peak = max(p.peak, p.outstanding)
	body := make([]byte, 9+size)
	body[0] = 7
	copy(body[1:9], wire[5:13])
	copy(body[9:], p.data[offset:offset+size])
	switch p.mode {
	case "corrupt":
		body[9] ^= 1
	case "wrong index":
		binary.BigEndian.PutUint32(body[1:], 1)
	case "unexpected offset":
		binary.BigEndian.PutUint32(body[5:], uint32(len(p.data)))
	case "wrong length":
		body = body[:len(body)-1]
	}
	p.queued = append(p.queued, packet(body))
	return len(wire), nil
}

func (p *pipelinePeer) Read(out []byte) (int, error) {
	if p.current == nil {
		if len(p.ready) == 0 && len(p.queued) > 0 {
			p.flights++
			time.Sleep(p.delay)
			for i := len(p.queued) - 1; i >= 0; i-- {
				p.ready = append(p.ready, p.queued[i])
			}
			p.queued = nil
			if p.mode == "duplicate" && p.flights == 1 {
				p.ready = append([][]byte{p.ready[0]}, p.ready...)
			}
			if p.mode == "choke" {
				p.ready = [][]byte{packet([]byte{0})}
			}
			if p.mode == "reject" {
				request := p.ready[0]
				body := append([]byte{16}, request[5:13]...)
				length := make([]byte, 4)
				binary.BigEndian.PutUint32(length, uint32(len(request)-13))
				body = append(body, length...)
				p.ready = [][]byte{packet(body)}
			}
		}
		if len(p.ready) == 0 {
			return 0, io.EOF
		}
		wire := p.ready[0]
		p.ready = p.ready[1:]
		p.isBlock = wire[4] == 7
		p.current = bytes.NewReader(wire)
	}
	n, err := p.current.Read(out)
	if p.current.Len() == 0 {
		p.current = nil
		if p.isBlock {
			p.outstanding--
		}
	}
	return n, err
}

func TestPipelinedBlocks(t *testing.T) {
	// Distinct block contents ensure reordering cannot accidentally pass the hash.
	data := make([]byte, blockSize*9+137)
	for i := range data {
		data[i] = byte(i / blockSize)
	}
	want := sha1.Sum(data)
	for _, mode := range []string{"valid", "corrupt", "duplicate", "wrong index", "unexpected offset", "wrong length", "choke", "reject"} {
		t.Run(mode, func(t *testing.T) {
			peer := &pipelinePeer{data: data, mode: mode}
			requested := 0
			received, err := receivePiece(peer, 0, len(data), want[:], &requested, 4, false)
			if (err == nil) != (mode == "valid") {
				t.Fatalf("mode=%s error=%v", mode, err)
			}
			if peer.peak != 4 || requested > len(data) || requested != peer.requested {
				t.Fatalf("peak=%d requested=%d sent=%d", peer.peak, requested, peer.requested)
			}
			if mode == "valid" && (requested != len(data) || received != len(data) || peer.outstanding != 0) {
				t.Fatal("piece was not fully delivered")
			}
		})
	}
}

func TestPipelineTiming(t *testing.T) {
	data := make([]byte, blockSize*16)
	want := sha1.Sum(data)
	for _, window := range []int{1, 4} {
		peer := &pipelinePeer{data: data, delay: 20 * time.Millisecond}
		requested := 0
		started := time.Now()
		if received, err := receivePiece(peer, 0, len(data), want[:], &requested, window, false); err != nil || received != len(data) {
			t.Fatal(err)
		}
		if peer.flights != 16/window || requested != len(data) || peer.peak != window {
			t.Fatal("unexpected transfer scheduling", peer.flights, requested, peer.peak)
		}
		t.Logf("window=%d flights=%d requested=%d elapsed=%s", window, peer.flights, requested, time.Since(started))
	}
}

func TestPipelineRejectsInvalidBounds(t *testing.T) {
	for _, size := range []int{0, maxPiece + 1} {
		requested := 0
		peer := &pipelinePeer{}
		if received, err := receivePiece(peer, 0, size, make([]byte, 20), &requested, 4, false); err == nil || requested != 0 || received != 0 {
			t.Fatal("invalid bounds requested payload")
		}
	}
}

func TestTruncatedPeerPayloadIsCounted(t *testing.T) {
	want := sha1.Sum([]byte("data"))
	response := packet([]byte{1})
	body := append(make([]byte, 9), []byte("data")...)
	body[0] = 7
	block := packet(body)
	response = append(response, block[:len(block)-2]...)
	peer := &wire{Reader: bytes.NewReader(response)}
	requested := 0
	received, err := receivePiece(peer, 0, 4, want[:], &requested, 4, false)
	if err != io.ErrUnexpectedEOF || requested != 4 || received != 2 {
		t.Fatal(err, requested, received)
	}
}
