package peercheck

import (
	"bytes"
	"crypto/sha1"
	"encoding/binary"
	"fmt"
	"io"
	"net"
	"strings"
	"testing"
	"time"

	"github.com/anacrolix/torrent/bencode"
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

func TestMetadataRejectsSelfConnection(t *testing.T) {
	client, server := net.Pipe()
	defer client.Close()
	defer server.Close()
	client.SetDeadline(time.Now().Add(time.Second))
	server.SetDeadline(time.Now().Add(time.Second))
	hash := [20]byte{9}
	go func() {
		var hello [68]byte
		if _, err := io.ReadFull(server, hello[:]); err != nil {
			return
		}
		server.Write(hello[:]) // echo exact same peer ID
	}()
	res := readInfoResult(client, hash)
	if res.Bytes != nil || res.Err != nil {
		t.Fatalf("expected self-connection rejected, got %+v", res)
	}
}

func TestMetadataPipelinedOutOfOrderAndExtraHeaderFields(t *testing.T) {
	pieceHash := sha1.Sum([]byte("data"))
	raw, err := bencode.Marshal(map[string]any{
		"name":         strings.Repeat("a", blockSize*5+123),
		"length":       4,
		"piece length": 4,
		"pieces":       pieceHash[:],
	})
	if err != nil {
		t.Fatal(err)
	}
	hash := sha1.Sum(raw)
	numPieces := (len(raw) + blockSize - 1) / blockSize

	client, server := net.Pipe()
	defer client.Close()
	defer server.Close()
	client.SetDeadline(time.Now().Add(3 * time.Second))
	server.SetDeadline(time.Now().Add(3 * time.Second))

	var peakInFlight int
	errCh := make(chan error, 1)
	go func() {
		var hello [68]byte
		if _, err := io.ReadFull(server, hello[:]); err != nil {
			errCh <- err
			return
		}
		hello[48] ^= 1
		if _, err := server.Write(hello[:]); err != nil {
			errCh <- err
			return
		}
		if _, err := frame(server, maxExtHandshakeFrame); err != nil {
			errCh <- err
			return
		}
		ext := fmt.Sprintf("d1:md11:ut_metadatai7ee13:metadata_sizei%dee", len(raw))
		if err := sendFrame(server, append([]byte{20, 0}, []byte(ext)...)); err != nil {
			errCh <- err
			return
		}
		reqCh := make(chan int, numPieces)
		readErr := make(chan error, 1)
		go func() {
			for i := 0; i < numPieces; i++ {
				b, err := frame(server, 1024)
				if err != nil {
					readErr <- err
					return
				}
				var msg struct {
					MsgType int `bencode:"msg_type"`
					Piece   int `bencode:"piece"`
				}
				if err := bencode.Unmarshal(b[2:], &msg); err != nil || msg.MsgType != 0 {
					readErr <- fmt.Errorf("unexpected request: %v %+v", err, msg)
					return
				}
				reqCh <- msg.Piece
			}
			readErr <- nil
		}()

		// Collect the initial flight of 4 requests before replying out of order.
		reqs := make([]int, 0, numPieces)
		for len(reqs) < min(4, numPieces) {
			select {
			case p := <-reqCh:
				reqs = append(reqs, p)
			case err := <-readErr:
				errCh <- err
				return
			}
		}
		peakInFlight = len(reqs)
		// Reply in reverse order of the initial flight, then read remaining pipelined requests.
		for i := len(reqs) - 1; i >= 0; i-- {
			p := reqs[i]
			off := p * blockSize
			chunk := raw[off:min(off+blockSize, len(raw))]
			header := fmt.Sprintf("d5:extra2:ok8:msg_typei1e5:piecei%de10:total_sizei%dee", p, len(raw))
			body := append([]byte{20, 1}, []byte(header)...)
			body = append(body, chunk...)
			if err := sendFrame(server, body); err != nil {
				errCh <- err
				return
			}
		}
		rem := make([]int, 0, numPieces-len(reqs))
		for len(rem) < numPieces-len(reqs) {
			rem = append(rem, <-reqCh)
		}
		for i := len(rem) - 1; i >= 0; i-- {
			p := rem[i]
			off := p * blockSize
			chunk := raw[off:min(off+blockSize, len(raw))]
			header := fmt.Sprintf("d5:extra2:ok8:msg_typei1e5:piecei%de10:total_sizei%dee", p, len(raw))
			body := append([]byte{20, 1}, []byte(header)...)
			body = append(body, chunk...)
			if err := sendFrame(server, body); err != nil {
				errCh <- err
				return
			}
		}
		errCh <- <-readErr
	}()
	res := readInfoResult(client, hash)
	if err := <-errCh; err != nil {
		t.Fatal(err)
	}
	if peakInFlight != 4 {
		t.Fatalf("expected 4 pipelined metadata requests, got %d", peakInFlight)
	}
	if !bytes.Equal(res.Bytes, raw) || res.Err != nil {
		t.Fatalf("out-of-order metadata reassembly failed: err=%v len=%d want=%d", res.Err, len(res.Bytes), len(raw))
	}
}

func TestMetadataRejectMessageAndHaveBurst(t *testing.T) {
	pieceHash := sha1.Sum([]byte("data"))
	raw, err := bencode.Marshal(map[string]any{"name": "fixture", "length": 4, "piece length": 4, "pieces": pieceHash[:]})
	if err != nil {
		t.Fatal(err)
	}
	hash := sha1.Sum(raw)
	hello := make([]byte, 68)
	copy(hello, "\x13BitTorrent protocol")
	hello[25], hello[28], hello[48] = 16, 0, 1
	copy(hello[28:], hash[:])

	// msg_type: 2 reject closes cleanly.
	var rej bytes.Buffer
	rej.Write(hello)
	sendFrame(&rej, append([]byte{20, 0}, []byte(fmt.Sprintf("d1:md11:ut_metadatai7ee13:metadata_sizei%dee", len(raw)))...))
	sendFrame(&rej, append([]byte{20, 1}, []byte("d8:msg_typei2e5:piecei0ee")...))
	if res := readInfoResult(&wire{Reader: bytes.NewReader(rej.Bytes())}, hash); res.Bytes != nil || res.Err != nil {
		t.Fatalf("expected reject to return empty InfoResult, got %+v", res)
	}

	// 700 Have frames do not abort metadata fetch.
	var burst bytes.Buffer
	burst.Write(hello)
	for i := 0; i < 700; i++ {
		h := make([]byte, 5)
		h[0] = 4
		binary.BigEndian.PutUint32(h[1:], uint32(i))
		sendFrame(&burst, h)
	}
	sendFrame(&burst, append([]byte{20, 0}, []byte(fmt.Sprintf("d1:md11:ut_metadatai7ee13:metadata_sizei%dee", len(raw)))...))
	header := fmt.Sprintf("d8:msg_typei1e5:piecei0e10:total_sizei%dee", len(raw))
	sendFrame(&burst, append([]byte{20, 1}, append([]byte(header), raw...)...))
	if res := readInfoResult(&wire{Reader: bytes.NewReader(burst.Bytes())}, hash); !bytes.Equal(res.Bytes, raw) || res.Err != nil {
		t.Fatalf("expected metadata fetch to survive 700 Have frames, got err=%v len=%d", res.Err, len(res.Bytes))
	}
}

func TestMetadataFrameCapsAndDeepNesting(t *testing.T) {
	// Oversized extended handshake (> 64 KiB).
	hello := make([]byte, 68)
	copy(hello, "\x13BitTorrent protocol")
	hello[25], hello[48] = 16, 1
	var bigExt bytes.Buffer
	bigExt.Write(hello)
	sendFrame(&bigExt, append([]byte{20, 0}, bytes.Repeat([]byte("a"), maxExtHandshakeFrame)...))
	if res := readInfoResult(&wire{Reader: bytes.NewReader(bigExt.Bytes())}, [20]byte{}); res.Bytes != nil || res.Err != nil {
		t.Fatalf("expected oversized extended handshake rejected, got %+v", res)
	}

	// Oversized ut_metadata data frame (> blockSize + 4096).
	var bigData bytes.Buffer
	bigData.Write(hello)
	sendFrame(&bigData, append([]byte{20, 0}, []byte("d1:md11:ut_metadatai7ee13:metadata_sizei100ee")...))
	sendFrame(&bigData, append([]byte{20, 1}, bytes.Repeat([]byte("b"), maxMetadataDataFrame)...))
	if res := readInfoResult(&wire{Reader: bytes.NewReader(bigData.Bytes())}, [20]byte{}); res.Bytes != nil || res.Err != nil {
		t.Fatalf("expected oversized ut_metadata frame rejected, got %+v", res)
	}

	// Deeply nested hash-matching metadata rejected by bencodeguard.
	nested := []byte(strings.Repeat("l", 33) + strings.Repeat("e", 33))
	hash := sha1.Sum(nested)
	copy(hello[28:], hash[:])
	var deep bytes.Buffer
	deep.Write(hello)
	sendFrame(&deep, append([]byte{20, 0}, []byte(fmt.Sprintf("d1:md11:ut_metadatai7ee13:metadata_sizei%dee", len(nested)))...))
	header := fmt.Sprintf("d8:msg_typei1e5:piecei0e10:total_sizei%dee", len(nested))
	sendFrame(&deep, append([]byte{20, 1}, append([]byte(header), nested...)...))
	if res := readInfoResult(&wire{Reader: bytes.NewReader(deep.Bytes())}, hash); res.Bytes != nil || res.Err == nil {
		t.Fatalf("expected deeply nested metadata rejected with error, got %+v", res)
	}

	// Deeply nested / duplicate-key / oversized case 1 ut_metadata headers rejected by ValidatePrefix.
	validInfo := []byte("d6:lengthi4e4:name7:fixture12:piece lengthi4e6:pieces20:")
	validInfo = append(validInfo, bytes.Repeat([]byte("z"), 20)...)
	validInfo = append(validInfo, 'e')
	validHash := sha1.Sum(validInfo)
	copy(hello[28:], validHash[:])
	badHeaders := []struct {
		name   string
		header string
	}{
		{"deeply nested", fmt.Sprintf("d5:extral%s%se8:msg_typei1e5:piecei0e10:total_sizei%dee", strings.Repeat("l", 5), strings.Repeat("e", 5), len(validInfo))},
		{"duplicate key", fmt.Sprintf("d8:msg_typei1e8:msg_typei1e5:piecei0e10:total_sizei%dee", len(validInfo))},
		{"oversized header", fmt.Sprintf("d3:pad%d:%s8:msg_typei1e5:piecei0e10:total_sizei%dee", 1100, strings.Repeat("x", 1100), len(validInfo))},
	}
	for _, tc := range badHeaders {
		t.Run("ut_metadata header "+tc.name, func(t *testing.T) {
			var buf bytes.Buffer
			buf.Write(hello)
			sendFrame(&buf, append([]byte{20, 0}, []byte(fmt.Sprintf("d1:md11:ut_metadatai7ee13:metadata_sizei%dee", len(validInfo)))...))
			sendFrame(&buf, append([]byte{20, 1}, append([]byte(tc.header), validInfo...)...))
			if res := readInfoResult(&wire{Reader: bytes.NewReader(buf.Bytes())}, validHash); res.Bytes != nil || res.Err != nil {
				t.Fatalf("expected bad ut_metadata header %s rejected with empty InfoResult, got %+v", tc.name, res)
			}
		})
	}
}
