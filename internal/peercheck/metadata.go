package peercheck

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha1"
	"fmt"
	"io"
	"time"

	"github.com/anacrolix/torrent/bencode"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/bencodeguard"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/discovery"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/netutil"
)

const (
	maxMetadataPeers      = 24
	maxMetadataConcurrent = 8
	metadataPeerTimeout   = 4 * time.Second
	maxExtHandshakeFrame  = 64 << 10
	maxMetadataDataFrame  = blockSize + 4096
	metadataWindow        = 4
	maxMetadataFrames     = 2048
	maxMetadataControl    = 32
)

// FetchInfo retrieves only the raw info dictionary from up to 24 public peers.
func FetchInfo(parent context.Context, hash [20]byte, peers []discovery.Peer) []byte {
	incoming := make(chan discovery.Peer, len(peers))
	for _, peer := range peers {
		incoming <- peer
	}
	close(incoming)
	return FetchInfoStream(parent, hash, incoming)
}

// FetchInfoStream starts metadata requests as DHT endpoints arrive. Each of at
// most 24 distinct canonical public endpoints receives four seconds from its
// arrival, with at most eight concurrent dials. A validated response cancels
// and joins other requests before returning.
func FetchInfoStream(parent context.Context, hash [20]byte, incoming <-chan discovery.Peer) []byte {
	return FetchInfoStreamChecked(parent, hash, incoming).Bytes
}

// InfoResult distinguishes unavailable metadata from a matching rejected dictionary.
type InfoResult struct {
	Bytes []byte
	Err   error
}

// FetchInfoStreamChecked stops on valid metadata or a hash-matching rejection,
// cancelling and joining other requests before returning either outcome.
func FetchInfoStreamChecked(parent context.Context, hash [20]byte, incoming <-chan discovery.Peer) InfoResult {
	return fetchInfoResultStream(parent, incoming, func(ctx context.Context, p discovery.Peer) InfoResult {
		canonical, ok := netutil.ParseCanonicalPeer(p.IP, p.Port)
		if !ok {
			return InfoResult{}
		}
		c, err := dialPublicPeer(ctx, canonical)
		if err != nil {
			return InfoResult{}
		}
		defer c.Close()
		stop := context.AfterFunc(ctx, func() { c.Close() })
		defer stop()
		deadline, _ := ctx.Deadline()
		c.SetDeadline(deadline)
		return readInfoResult(c, hash)
	})
}

func fetchInfoStream(parent context.Context, incoming <-chan discovery.Peer, check func(context.Context, discovery.Peer) []byte) []byte {
	return fetchInfoResultStream(parent, incoming, func(ctx context.Context, p discovery.Peer) InfoResult {
		return InfoResult{Bytes: check(ctx, p)}
	}).Bytes
}

func fetchInfoResultStream(parent context.Context, incoming <-chan discovery.Peer, check func(context.Context, discovery.Peer) InfoResult) InfoResult {
	ctx, cancel := context.WithCancel(parent)
	defer cancel()
	results := make(chan InfoResult, maxMetadataConcurrent)
	seen := make(map[string]bool, maxMetadataPeers)
	queue := make([]discovery.Peer, 0, maxMetadataPeers)
	pending := 0
	var info InfoResult
	completed := false
	cancelled := ctx.Done()

	start := func(p discovery.Peer) {
		pending++
		go func() {
			peerCtx, stop := context.WithTimeout(ctx, metadataPeerTimeout)
			defer stop()
			results <- check(peerCtx, p)
		}()
	}

	for incoming != nil || pending > 0 || (len(queue) > 0 && ctx.Err() == nil) {
		for pending < maxMetadataConcurrent && len(queue) > 0 && ctx.Err() == nil {
			p := queue[0]
			queue = queue[1:]
			start(p)
		}
		if ctx.Err() != nil {
			incoming, cancelled, queue = nil, nil, nil
		}
		if incoming == nil && pending == 0 {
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
			if len(seen) == maxMetadataPeers {
				incoming = nil
			}
			if pending < maxMetadataConcurrent {
				start(p)
			} else {
				queue = append(queue, p)
			}
		case result := <-results:
			pending--
			if !completed && (result.Bytes != nil || result.Err != nil) && parent.Err() == nil {
				completed = true
				info = result
				cancel()
				incoming, cancelled, queue = nil, nil, nil
			}
		}
	}
	return info
}

func readInfo(c io.ReadWriter, hash [20]byte) []byte {
	return readInfoResult(c, hash).Bytes
}

func readInfoResult(c io.ReadWriter, hash [20]byte) InfoResult {
	var hello, reply [68]byte
	copy(hello[:], "\x13BitTorrent protocol")
	hello[25] = 16
	copy(hello[28:], hash[:])
	rand.Read(hello[48:])
	if _, err := c.Write(hello[:]); err != nil {
		return InfoResult{}
	}
	if _, err := io.ReadFull(c, reply[:]); err != nil || !bytes.Equal(hello[:20], reply[:20]) || reply[25]&16 == 0 || !bytes.Equal(reply[28:48], hash[:]) || bytes.Equal(reply[48:], hello[48:]) {
		return InfoResult{}
	}
	if sendFrame(c, append([]byte{20, 0}, []byte("d1:md11:ut_metadatai1eee")...)) != nil {
		return InfoResult{}
	}
	var info []byte
	var remote byte
	var got []bool
	var inFlight map[int]bool
	total, numPieces, gotCount, nextPiece := 0, 0, 0, 0
	for frames, control := 0, 0; frames < maxMetadataFrames; frames++ {
		limit := uint32(maxExtHandshakeFrame)
		if total > 0 {
			limit = uint32(maxMetadataDataFrame)
		}
		b, err := frame(c, limit)
		if err != nil {
			return InfoResult{}
		}
		if len(b) == 0 {
			control++
			if control > maxMetadataControl {
				return InfoResult{}
			}
			continue
		}
		if b[0] == 4 {
			if len(b) != 5 {
				return InfoResult{}
			}
			continue
		}
		if len(b) < 2 || b[0] != 20 {
			control++
			if control > maxMetadataControl {
				return InfoResult{}
			}
			continue
		}
		switch b[1] {
		case 0:
			if total != 0 {
				return InfoResult{}
			}
			if bencodeguard.Validate(b[2:], bencodeguard.Options{
				MaxBytes:     maxExtHandshakeFrame,
				MaxDepth:     16,
				MaxStringLen: maxExtHandshakeFrame,
				MaxItems:     1024,
			}) != nil {
				return InfoResult{}
			}
			var ext struct {
				M    map[string]int `bencode:"m"`
				Size int            `bencode:"metadata_size"`
			}
			if bencode.Unmarshal(b[2:], &ext) != nil || ext.Size < 1 || ext.Size > 2<<20 || ext.M["ut_metadata"] < 1 || ext.M["ut_metadata"] > 255 {
				return InfoResult{}
			}
			total = ext.Size
			remote = byte(ext.M["ut_metadata"])
			numPieces = (total + blockSize - 1) / blockSize
			info = make([]byte, total)
			got = make([]bool, numPieces)
			inFlight = make(map[int]bool, metadataWindow)
		case 1:
			if total == 0 {
				return InfoResult{}
			}
			consumed, err := bencodeguard.ValidatePrefix(b[2:], bencodeguard.Options{
				MaxBytes:     1024,
				MaxDepth:     4,
				MaxStringLen: 256,
				MaxItems:     32,
			})
			if err != nil {
				return InfoResult{}
			}
			var msg struct {
				MsgType   *int `bencode:"msg_type"`
				Piece     *int `bencode:"piece"`
				TotalSize *int `bencode:"total_size"`
			}
			if bencode.NewDecoder(bytes.NewReader(b[2:2+consumed])).Decode(&msg) != nil || msg.MsgType == nil {
				return InfoResult{}
			}
			if *msg.MsgType == 2 {
				return InfoResult{}
			}
			if *msg.MsgType != 1 || msg.Piece == nil || msg.TotalSize == nil || *msg.TotalSize != total {
				return InfoResult{}
			}
			piece := *msg.Piece
			if piece < 0 || piece >= numPieces || got[piece] || !inFlight[piece] {
				return InfoResult{}
			}
			offset := piece * blockSize
			wantLen := min(blockSize, total-offset)
			payload := b[2+consumed:]
			if len(payload) != wantLen {
				return InfoResult{}
			}
			copy(info[offset:offset+wantLen], payload)
			delete(inFlight, piece)
			got[piece] = true
			gotCount++
			if gotCount == numPieces {
				if sha1.Sum(info) != hash {
					return InfoResult{}
				}
				if err := bencodeguard.Validate(info, bencodeguard.DefaultOptions()); err != nil {
					return InfoResult{Err: fmt.Errorf("rejected matching torrent metadata: %w", err)}
				}
				if _, err := PublicInfo(info); err != nil {
					return InfoResult{Err: fmt.Errorf("rejected matching torrent metadata: %w", err)}
				}
				return InfoResult{Bytes: info}
			}
		default:
			control++
			if control > maxMetadataControl {
				return InfoResult{}
			}
			continue
		}
		for len(inFlight) < metadataWindow && nextPiece < numPieces {
			req := fmt.Sprintf("d8:msg_typei0e5:piecei%dee", nextPiece)
			if sendFrame(c, append([]byte{20, remote}, []byte(req)...)) != nil {
				return InfoResult{}
			}
			inFlight[nextPiece] = true
			nextPiece++
		}
	}
	return InfoResult{}
}
