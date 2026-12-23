package peercheck

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha1"
	"fmt"
	"io"
	"net"
	"time"

	"github.com/anacrolix/torrent/bencode"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/discovery"
)

// FetchInfo retrieves only the raw info dictionary from up to eight peers.
func FetchInfo(parent context.Context, hash [20]byte, peers []discovery.Peer) []byte {
	incoming := make(chan discovery.Peer, len(peers))
	for _, peer := range peers {
		incoming <- peer
	}
	close(incoming)
	return FetchInfoStream(parent, hash, incoming)
}

// FetchInfoStream starts metadata requests as DHT endpoints arrive. Each of at
// most eight distinct public endpoints receives four seconds from its arrival.
// A validated response cancels and joins other requests before returning.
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
		c, err := (&net.Dialer{}).DialContext(ctx, "tcp", p.Address())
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
	results := make(chan InfoResult, 8)
	seen := make(map[string]bool, 8)
	pending := 0
	var info InfoResult
	completed := false
	cancelled := ctx.Done()
	for incoming != nil || pending > 0 {
		select {
		case <-cancelled:
			incoming, cancelled = nil, nil
		case p, ok := <-incoming:
			if !ok {
				incoming = nil
				continue
			}
			if ctx.Err() != nil || !publicPeer(p) || seen[p.Address()] {
				continue
			}
			seen[p.Address()] = true
			pending++
			go func() {
				peerCtx, stop := context.WithTimeout(ctx, 4*time.Second)
				defer stop()
				results <- check(peerCtx, p)
			}()
			if len(seen) == 8 {
				incoming = nil
			}
		case result := <-results:
			pending--
			if !completed && (result.Bytes != nil || result.Err != nil) && parent.Err() == nil {
				completed = true
				info = result
				cancel()
				incoming = nil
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
	if _, err := io.ReadFull(c, reply[:]); err != nil || !bytes.Equal(hello[:20], reply[:20]) || reply[25]&16 == 0 || !bytes.Equal(reply[28:48], hash[:]) {
		return InfoResult{}
	}
	if sendFrame(c, append([]byte{20, 0}, []byte("d1:md11:ut_metadatai1eee")...)) != nil {
		return InfoResult{}
	}
	var info []byte
	var remote byte
	total := 0
	for range 512 {
		b, err := frame(c, 2<<20)
		if err != nil {
			return InfoResult{}
		}
		if len(b) < 2 || b[0] != 20 {
			continue
		}
		switch b[1] {
		case 0:
			if total != 0 {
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
		case 1:
			if total == 0 {
				return InfoResult{}
			}
			r := bytes.NewReader(b[2:])
			var msg map[string]int
			if bencode.NewDecoder(r).Decode(&msg) != nil || msg["msg_type"] != 1 || msg["total_size"] != total {
				return InfoResult{}
			}
			piece, ok := msg["piece"]
			if !ok || piece != len(info)/blockSize || r.Len() != min(blockSize, total-len(info)) {
				return InfoResult{}
			}
			info = append(info, b[len(b)-r.Len():]...)
			if len(info) == total {
				if sha1.Sum(info) != hash {
					return InfoResult{}
				}
				if _, err := PublicInfo(info); err != nil {
					return InfoResult{Err: fmt.Errorf("rejected matching torrent metadata: %w", err)}
				}
				return InfoResult{Bytes: info}
			}
		default:
			continue
		}
		if sendFrame(c, append([]byte{20, remote}, []byte(fmt.Sprintf("d8:msg_typei0e5:piecei%dee", len(info)/blockSize))...)) != nil {
			return InfoResult{}
		}
	}
	return InfoResult{}
}
