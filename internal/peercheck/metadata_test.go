package peercheck

import (
	"bytes"
	"crypto/sha1"
	"encoding/binary"
	"fmt"
	"github.com/anacrolix/torrent/bencode"
	"testing"
)

func TestPeerMetadata(t *testing.T) {
	piece := sha1.Sum([]byte("data"))
	data, err := bencode.Marshal(map[string]any{"name": string(bytes.Repeat([]byte("x"), 18000)), "length": 4, "piece length": 4, "pieces": piece[:]})
	if err != nil {
		t.Fatal(err)
	}
	hash := sha1.Sum(data)
	for _, valid := range []bool{true, false} {
		hello := make([]byte, 68)
		copy(hello, "\x13BitTorrent protocol")
		hello[25] = 16
		copy(hello[28:], hash[:])
		var response bytes.Buffer
		response.Write(hello)
		sendFrame(&response, append([]byte{20, 0}, []byte(fmt.Sprintf("d1:md11:ut_metadatai7ee13:metadata_sizei%dee", len(data)))...))
		for off := 0; off < len(data); off += blockSize {
			header := fmt.Sprintf("d8:msg_typei1e5:piecei%de10:total_sizei%dee", off/blockSize, len(data))
			body := append([]byte{20, 1}, []byte(header)...)
			body = append(body, data[off:min(off+blockSize, len(data))]...)
			if !valid {
				body[len(body)-1] ^= 1
			}
			sendFrame(&response, body)
		}
		w := &wire{Reader: bytes.NewReader(response.Bytes())}
		got := readInfo(w, hash)
		if valid && !bytes.Equal(got, data) || !valid && got != nil {
			t.Fatalf("metadata validation valid=%v", valid)
		}
	}
}

func TestPieceAtLimit(t *testing.T) {
	var response bytes.Buffer
	sendFrame(&response, []byte{1})
	data := make([]byte, maxPiece)
	sum := sha1.Sum(data)
	for off := 0; off < maxPiece; off += blockSize {
		b := make([]byte, blockSize+9)
		b[0] = 7
		binary.BigEndian.PutUint32(b[5:], uint32(off))
		sendFrame(&response, b)
	}
	w := &wire{Reader: bytes.NewReader(response.Bytes())}
	requested := 0
	if received, err := receivePiece(w, 0, maxPiece, sum[:], &requested, 4, false); err != nil || requested != maxPiece || received != maxPiece {
		t.Fatalf("%v, %d requested", err, requested)
	}
}
