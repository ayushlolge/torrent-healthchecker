package peercheck

import (
	"bytes"
	"context"
	"crypto/sha1"
	"fmt"
	"io"
	"net"
	"testing"
	"time"

	"github.com/anacrolix/torrent/bencode"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/discovery"
)

func metadataReply(t *testing.T, raw []byte, wanted [20]byte) InfoResult {
	t.Helper()
	var response bytes.Buffer
	hello := make([]byte, 68)
	copy(hello, "\x13BitTorrent protocol")
	hello[25] = 16
	copy(hello[28:], wanted[:])
	response.Write(hello)
	sendFrame(&response, append([]byte{20, 0}, []byte(fmt.Sprintf("d1:md11:ut_metadatai7ee13:metadata_sizei%dee", len(raw)))...))
	header := []byte(fmt.Sprintf("d8:msg_typei1e5:piecei0e10:total_sizei%dee", len(raw)))
	sendFrame(&response, append([]byte{20, 1}, append(header, raw...)...))
	client, server := net.Pipe()
	client.SetDeadline(time.Now().Add(2 * time.Second))
	server.SetDeadline(time.Now().Add(2 * time.Second))
	done := make(chan struct{})
	go func() {
		defer close(done)
		defer server.Close()
		var request [68]byte
		if _, err := io.ReadFull(server, request[:]); err != nil {
			return
		}
		drained := make(chan struct{})
		go func() { io.Copy(io.Discard, server); close(drained) }()
		server.Write(response.Bytes())
		server.Close()
		<-drained
	}()
	result := readInfoResult(client, wanted)
	client.Close()
	<-done
	return result
}

func TestMatchingMetadataRejectionAndWrongHashRecovery(t *testing.T) {
	digest := sha1.Sum([]byte("data"))
	for _, mode := range []string{"private", "invalid", "wrong hash", "valid"} {
		t.Run(mode, func(t *testing.T) {
			info := map[string]any{"name": "fixture", "length": 4, "piece length": 4, "pieces": digest[:]}
			if mode == "private" {
				info["private"] = 1
			}
			if mode == "invalid" {
				info["length"] = -1
			}
			raw, err := bencode.Marshal(info)
			if err != nil {
				t.Fatal(err)
			}
			wanted := sha1.Sum(raw)
			wireRaw := append([]byte(nil), raw...)
			if mode == "wrong hash" {
				wireRaw[len(wireRaw)-2] ^= 1
			}
			decoded := metadataReply(t, wireRaw, wanted)
			if mode == "valid" {
				if !bytes.Equal(decoded.Bytes, raw) || decoded.Err != nil {
					t.Fatal(decoded)
				}
			} else if mode == "wrong hash" {
				if decoded.Bytes != nil || decoded.Err != nil {
					t.Fatal(decoded)
				}
			} else if decoded.Err == nil || decoded.Bytes != nil {
				t.Fatal(decoded)
			}
			incoming := make(chan discovery.Peer, 2)
			incoming <- discovery.Peer{IP: "8.8.8.8", Port: 1}
			incoming <- discovery.Peer{IP: "8.8.4.4", Port: 2}
			close(incoming)
			result := fetchInfoResultStream(context.Background(), incoming, func(ctx context.Context, p discovery.Peer) InfoResult {
				if p.Port == 1 {
					return decoded
				}
				if mode == "wrong hash" {
					return metadataReply(t, raw, wanted)
				}
				<-ctx.Done()
				return InfoResult{}
			})
			if mode == "wrong hash" && !bytes.Equal(result.Bytes, raw) {
				t.Fatal(result)
			}
			if (mode == "private" || mode == "invalid") && result.Err == nil {
				t.Fatal(result)
			}
		})
	}
}
