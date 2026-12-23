package peercheck

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha1"
	"encoding/binary"
	"errors"
	"io"
	"net"
	"time"
)

const maxPiece = 4 << 20
const blockSize = 16 << 10

type Trial struct {
	Peer         string `json:",omitempty"`
	Source       string `json:",omitempty"`
	Status       string
	Detail       string
	Requested    int
	Received     int
	Milliseconds int64
}
type Metadata struct {
	Total, PieceLength int64
	Hashes             []byte
}

func (m Metadata) Valid() bool {
	return m.Total > 0 && m.PieceLength > 0 && len(m.Hashes)%20 == 0 && int64(len(m.Hashes)/20) == 1+(m.Total-1)/m.PieceLength && len(m.Hashes)/20 <= 8<<20
}

// EligiblePieces counts pieces fitting the trial byte cap. The caller checks
// Valid separately to distinguish missing metadata from an oversized piece.
func (m Metadata) EligiblePieces() int {
	if !m.Valid() {
		return 0
	}
	count := len(m.Hashes) / 20
	if m.PieceLength <= maxPiece {
		return count
	}
	if m.Total-int64(count-1)*m.PieceLength <= maxPiece {
		return 1
	}
	return 0
}
func has(field []byte, i int) bool { return i/8 < len(field) && field[i/8]&(128>>uint(i%8)) != 0 }

func (r Report) Verify(parent context.Context, hash [20]byte, m Metadata) (result Trial) {
	start := time.Now()
	ctx, cancel := context.WithTimeout(parent, 30*time.Second)
	defer cancel()
	defer func() { result.Milliseconds = time.Since(start).Milliseconds() }()
	result.Status = "trial unavailable"
	if !m.Valid() {
		result.Detail = "Missing valid piece hashes"
		return
	}
	if m.EligiblePieces() == 0 {
		result.Detail = "Every piece exceeds 4 MiB"
		return
	}
	result.Status = "inconclusive"
	var previous string
	for attempt := 0; attempt < 2; attempt++ {
		index, address := r.pickPiece(ctx, m, previous)
		if ctx.Err() != nil {
			result.Detail = ctx.Err().Error()
			return
		}
		if index < 0 {
			if attempt == 0 {
				result.Detail = "No sampled peer advertised an eligible piece"
			}
			return
		}
		previous = address
		length := int(min(m.PieceLength, m.Total-int64(index)*m.PieceLength))
		result.Peer = address
		received, err := transfer(ctx, address, hash, m, index, length, &result.Requested)
		result.Received += received
		if err == nil {
			result.Status, result.Detail = "piece verified", ""
			return
		}
		result.Detail = err.Error()
		if result.Requested != 0 || result.Received != 0 {
			return
		}
	}
	return
}

func (r Report) pickPiece(ctx context.Context, m Metadata, skip string) (int, string) {
	best, index, address := len(r.sources)+1, -1, ""
	for i := 0; i < len(m.Hashes)/20 && ctx.Err() == nil; i++ {
		if min(m.PieceLength, m.Total-int64(i)*m.PieceLength) > maxPiece {
			continue
		}
		count, peer := 0, ""
		for _, source := range r.sources {
			if has(source.field, i) {
				count++
				if source.address != skip && peer == "" {
					peer = source.address
				}
			}
		}
		if peer != "" && count < best {
			best, index, address = count, i, peer
			if count == 1 {
				break
			}
		}
	}
	return index, address
}

func transfer(ctx context.Context, address string, hash [20]byte, m Metadata, index, length int, requested *int) (int, error) {
	c, err := (&net.Dialer{}).DialContext(ctx, "tcp", address)
	if err != nil {
		return 0, err
	}
	defer c.Close()
	stop := context.AfterFunc(ctx, func() { c.Close() })
	defer stop()
	deadline, _ := ctx.Deadline()
	c.SetDeadline(deadline)
	var id [20]byte
	rand.Read(id[:])
	state := exchangeState(c, hash, id, len(m.Hashes)/20)
	if !has(state.field, index) {
		return 0, errors.New("peer did not confirm the selected piece")
	}
	return receivePiece(c, index, length, m.Hashes[index*20:index*20+20], requested, 4, state.unchoked)
}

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

// receivePiece permits a bounded number of requests for one piece at a time.
// Pending offsets identify replies, including replies delivered out of order.
func receivePiece(c io.ReadWriter, index, size int, want []byte, requested *int, window int, unchoked bool) (received int, err error) {
	if index < 0 || size < 1 || size > maxPiece || len(want) != sha1.Size || window < 1 || window > 4 || *requested < 0 || size > maxPiece-*requested {
		return received, errors.New("invalid piece transfer bounds")
	}
	if err := sendFrame(c, []byte{2}); err != nil {
		return received, err
	}
	data := make([]byte, size)
	pending := make(map[int]int, window)
	next := 0
	for messages := 0; messages < 1024; messages++ {
		for unchoked && len(pending) < window && next < size {
			length := min(blockSize, size-next)
			req := make([]byte, 13)
			req[0] = 6
			binary.BigEndian.PutUint32(req[1:], uint32(index))
			binary.BigEndian.PutUint32(req[5:], uint32(next))
			binary.BigEndian.PutUint32(req[9:], uint32(length))
			*requested += length
			if err := sendFrame(c, req); err != nil {
				return received, err
			}
			pending[next] = length
			next += length
		}
		b, err := frame(c, blockSize+9)
		if len(b) >= 9 && b[0] == 7 {
			received += len(b) - 9
		}
		if err != nil {
			return received, err
		}
		if len(b) == 0 {
			continue
		}
		switch b[0] {
		case 0:
			if len(b) != 1 {
				return received, errors.New("invalid choke")
			}
			if len(pending) > 0 {
				return received, errors.New("peer choked during transfer")
			}
			unchoked = false
		case 1:
			if len(b) != 1 {
				return received, errors.New("invalid unchoke")
			}
			unchoked = true
		case 7:
			if len(b) < 9 || binary.BigEndian.Uint32(b[1:]) != uint32(index) {
				return received, errors.New("unexpected piece block")
			}
			offset := int(binary.BigEndian.Uint32(b[5:]))
			length := pending[offset]
			if length == 0 || len(b) != length+9 {
				return received, errors.New("unexpected piece block")
			}
			copy(data[offset:offset+length], b[9:])
			delete(pending, offset)
			if received == size {
				digest := sha1.Sum(data)
				if !bytes.Equal(digest[:], want) {
					return received, errors.New("piece hash mismatch")
				}
				return received, nil
			}
		case 16:
			if len(b) != 13 || binary.BigEndian.Uint32(b[1:]) != uint32(index) {
				return received, errors.New("invalid request rejection")
			}
			offset := int(binary.BigEndian.Uint32(b[5:]))
			if pending[offset] == 0 || binary.BigEndian.Uint32(b[9:]) != uint32(pending[offset]) {
				return received, errors.New("unexpected request rejection")
			}
			return received, errors.New("peer rejected selected piece block")
		}
	}
	return received, errors.New("peer message limit reached")
}
