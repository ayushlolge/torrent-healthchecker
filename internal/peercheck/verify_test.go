package peercheck

import (
	"bytes"
	"context"
	"crypto/sha1"
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"net"
	"os"
	"strings"
	"testing"
	"time"
)

// A full-copy bitfield is identical for every fixture. Only the bytes differ.
func TestControlledTransfers(t *testing.T) {
	evidence := map[string]Trial{}
	for _, mode := range []string{"valid", "retry", "corrupt", "silent", "cancel", "cancel pending"} {
		t.Run(mode, func(t *testing.T) {
			evidence[mode] = fixtureTrial(t, mode)
		})
	}
	// Optional bridge for Python workflow tests to consume actual peer trials.
	if path := os.Getenv("HEALTHCHECK_TRIAL_EVIDENCE"); path != "" && !t.Failed() {
		data, err := json.Marshal(evidence)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, data, 0600); err != nil {
			t.Fatal(err)
		}
	}
}

func fixtureTrial(t *testing.T, mode string) Trial {
	t.Helper()
	data := bytes.Repeat([]byte("x"), blockSize*5+137)
	sum := sha1.Sum(data)
	meta := Metadata{int64(len(data)), int64(len(data)), sum[:]}
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	done := make(chan struct{})
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	go func() {
		defer close(done)
		c, err := listener.Accept()
		if err != nil {
			return
		}
		defer c.Close()
		c.SetDeadline(time.Now().Add(4 * time.Second))
		var h [68]byte
		if _, err = io.ReadFull(c, h[:]); err != nil {
			return
		}
		h[48] ^= 1
		c.Write(h[:])
		sendFrame(c, []byte{5, 128})
		b, err := frame(c, 1)
		if err != nil || !bytes.Equal(b, []byte{15}) {
			t.Error("negotiated checker did not send Have None")
			return
		}
		b, err = frame(c, 1)
		if err != nil || !bytes.Equal(b, []byte{2}) {
			return
		}
		if mode == "cancel" {
			cancel()
		}
		if mode == "cancel" || mode == "silent" {
			var end [1]byte
			_, err = c.Read(end[:])
			if err != io.EOF {
				t.Errorf("expected clean disconnect, got %v", err)
			}
			return
		}
		sendFrame(c, []byte{1})
		if mode == "cancel pending" {
			for i := 0; i < 4; i++ {
				req, err := frame(c, 13)
				if err != nil || len(req) != 13 || req[0] != 6 {
					t.Error("missing pipelined request before cancellation")
					return
				}
			}
			cancel()
			var end [1]byte
			if _, err := c.Read(end[:]); err != io.EOF {
				t.Errorf("pending requests did not disconnect on cancellation: %v", err)
			}
			return
		}
		for offset := 0; offset < len(data); {
			req, err := frame(c, 13)
			if err != nil || len(req) != 13 || req[0] != 6 {
				t.Error("missing block request")
				return
			}
			length := int(binary.BigEndian.Uint32(req[9:]))
			if int(binary.BigEndian.Uint32(req[5:])) != offset || length != min(blockSize, len(data)-offset) {
				t.Error("unexpected block range")
				return
			}
			body := append([]byte{7}, req[1:9]...)
			body = append(body, data[offset:offset+length]...)
			if mode == "corrupt" {
				body[9] ^= 1
			}
			if err = sendFrame(c, body); err != nil {
				return
			}
			offset += length
		}
	}()
	r := Report{sources: []source{{listener.Addr().String(), []byte{128}}}}
	if mode == "retry" {
		first, err := net.Listen("tcp", "127.0.0.1:0")
		if err != nil {
			t.Fatal(err)
		}
		defer first.Close()
		contacted := make(chan bool, 1)
		go func() {
			c, err := first.Accept()
			if err == nil {
				c.Close()
			}
			contacted <- err == nil
		}()
		r.sources = append([]source{{first.Addr().String(), []byte{128}}}, r.sources...)
		defer func() {
			select {
			case <-contacted:
			case <-time.After(time.Second):
				t.Error("expected first peer to be tried")
			}
		}()
	}
	result := r.verify(ctx, [20]byte{4}, meta, localTestDial)
	size := len(data)
	want, count := "inconclusive", 0
	if mode == "valid" || mode == "retry" {
		want = "piece verified"
	}
	if mode == "valid" || mode == "retry" || mode == "corrupt" {
		count = size
	}
	if mode == "cancel pending" {
		count = 4 * blockSize
	}
	if result.Status != want || result.Requested != count || mode == "corrupt" && result.Detail != "piece hash mismatch" {
		t.Errorf("%+v", result)
	}
	if (mode == "valid" || mode == "retry" || mode == "corrupt") && result.Received != size || (mode == "silent" || mode == "cancel" || mode == "cancel pending") && result.Received != 0 {
		t.Errorf("incorrect observed payload count: %+v", result)
	}
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("peer connection leaked")
	}
	return result
}
func TestOversizePiece(t *testing.T) {
	result := (Report{}).Verify(context.Background(), [20]byte{}, Metadata{maxPiece + 1, maxPiece + 1, make([]byte, 20)})
	if result.Status != "trial unavailable" || result.Requested != 0 {
		t.Fatal(result)
	}
}

func TestEligiblePiecesIncludesShortLastPiece(t *testing.T) {
	for _, test := range []struct {
		total, piece     int64
		hashes, eligible int
	}{
		{10, 4, 3, 3},
		{maxPiece + 1, maxPiece + 1, 1, 0},
		{maxPiece + 100, maxPiece + 1, 2, 1},
		{2 * (maxPiece + 1), maxPiece + 1, 2, 0},
	} {
		m := Metadata{Total: test.total, PieceLength: test.piece, Hashes: make([]byte, test.hashes*20)}
		if !m.Valid() || m.EligiblePieces() != test.eligible {
			t.Fatal(test, m.EligiblePieces())
		}
	}
}

// In each pair the first listing has the higher synthetic seed estimate.
// Every fixture is exactly one piece. A verified piece completes that fixture.
func TestDecisionBenchmark(t *testing.T) {
	for _, pair := range [][2]string{{"corrupt", "valid"}, {"valid", "corrupt"}, {"silent", "silent"}} {
		t.Run(pair[0]+"-"+pair[1], func(t *testing.T) {
			for _, method := range []string{"listed-seeds", "verify-best"} {
				started := time.Now()
				chosen := 0
				extra, inconclusive := 0, 0
				firstVerified := "none"
				if method == "verify-best" {
					for i, mode := range pair {
						trial := fixtureTrial(t, mode)
						extra += trial.Requested
						if trial.Status == "piece verified" {
							chosen = i
							firstVerified = time.Since(started).String()
							break
						}
						inconclusive++
					}
				}
				outcome := fixtureTrial(t, pair[chosen])
				if firstVerified == "none" && outcome.Status == "piece verified" {
					firstVerified = time.Since(started).String()
				}
				complete := outcome.Status == "piece verified"
				t.Logf("%s choice=%d first_verified=%s fixture_completed=%v extra_requested=%d inconclusive_checks=%d", method, chosen+1, firstVerified, complete, extra, inconclusive)
			}
		})
	}
}

func TestPickPiecePrefersCompletePeerAndMaxRedundancy(t *testing.T) {
	meta := Metadata{Total: 12, PieceLength: 4, Hashes: make([]byte, 3*20)}
	ctx := context.Background()

	// Complete peer (0xe0) must be preferred over count==1 partial peer (0x80).
	withComplete := Report{
		sources: []source{
			{"1.1.1.1:6881", []byte{0x80}}, // piece 0 only (partial)
			{"1.1.1.2:6881", []byte{0xc0}}, // pieces 0,1 (partial)
			{"1.1.1.3:6881", []byte{0xe0}}, // pieces 0,1,2 (complete)
		},
	}
	idx, addr := withComplete.pickPiece(ctx, meta, "")
	if idx != 0 || addr != "1.1.1.3:6881" {
		t.Fatalf("expected complete peer for piece 0, got idx=%d addr=%s", idx, addr)
	}
	// Skipping the complete peer falls back to highest redundancy (piece 0 or 1 count==2).
	idx, addr = withComplete.pickPiece(ctx, meta, "1.1.1.3:6881")
	if idx != 0 || addr != "1.1.1.1:6881" {
		t.Fatalf("expected fallback to highest-redundancy piece 0, got idx=%d addr=%s", idx, addr)
	}

	// Without complete peers, pick highest redundancy (piece 2 count==3, NOT piece 0 count==1).
	partialsOnly := Report{
		sources: []source{
			{"1.1.1.1:6881", []byte{0xa0}}, // pieces 0,2
			{"1.1.1.2:6881", []byte{0x60}}, // pieces 1,2
			{"1.1.1.3:6881", []byte{0x20}}, // piece 2
		},
	}
	idx, addr = partialsOnly.pickPiece(ctx, meta, "")
	if idx != 2 || addr != "1.1.1.1:6881" {
		t.Fatalf("expected highest-redundancy piece 2, got idx=%d addr=%s", idx, addr)
	}
}

func TestReceivePieceSurvivesHaveBurst(t *testing.T) {
	var response bytes.Buffer
	sendFrame(&response, []byte{1})
	for i := 0; i < 1200; i++ {
		h := make([]byte, 5)
		h[0] = 4
		binary.BigEndian.PutUint32(h[1:], uint32(i))
		sendFrame(&response, h)
	}
	data := []byte("data")
	want := sha1.Sum(data)
	body := append(make([]byte, 9), data...)
	body[0] = 7
	sendFrame(&response, body)
	requested := 0
	received, err := receivePiece(&wire{Reader: bytes.NewReader(response.Bytes())}, 0, len(data), want[:], &requested, 4, false)
	if err != nil || requested != len(data) || received != len(data) {
		t.Fatalf("expected piece transfer to survive 1200 Have frames: err=%v req=%d rec=%d", err, requested, received)
	}
}

func TestVerifyRejectsLoopbackAddress(t *testing.T) {
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	sum := sha1.Sum([]byte("data"))
	r := Report{sources: []source{{listener.Addr().String(), []byte{128}}}}
	trial := r.Verify(context.Background(), [20]byte{1}, Metadata{4, 4, sum[:]})
	if trial.Status == "piece verified" || trial.Requested != 0 || trial.Received != 0 {
		t.Fatalf("expected Verify to reject loopback address, got %+v", trial)
	}
}

type timeoutErr struct{}

func (timeoutErr) Error() string   { return "i/o timeout" }
func (timeoutErr) Timeout() bool   { return true }
func (timeoutErr) Temporary() bool { return true }

func TestSanitizeTrialDetailAndOmitPeerFromJSON(t *testing.T) {
	opRefused := &net.OpError{
		Op:     "dial",
		Net:    "tcp",
		Source: &net.TCPAddr{IP: net.ParseIP("192.168.1.50"), Port: 54321},
		Addr:   &net.TCPAddr{IP: net.ParseIP("1.2.3.4"), Port: 6881},
		Err:    errors.New("connection refused"),
	}
	if got := sanitizeTrialDetail(opRefused); got != "connection refused" || strings.Contains(got, "192.168.1.50") || strings.Contains(got, "1.2.3.4") {
		t.Fatalf("sanitizeTrialDetail(opRefused) = %q", got)
	}

	opTimeout := &net.OpError{
		Op:     "read",
		Net:    "tcp",
		Source: &net.TCPAddr{IP: net.ParseIP("10.0.0.2"), Port: 40000},
		Addr:   &net.TCPAddr{IP: net.ParseIP("8.8.8.8"), Port: 6881},
		Err:    timeoutErr{},
	}
	if got := sanitizeTrialDetail(opTimeout); got != "i/o timeout" {
		t.Fatalf("sanitizeTrialDetail(opTimeout) = %q, want %q", got, "i/o timeout")
	}

	if got := sanitizeTrialDetail(io.EOF); got != "EOF" {
		t.Fatalf("sanitizeTrialDetail(io.EOF) = %q, want %q", got, "EOF")
	}
	if got := sanitizeTrialDetail(&net.AddrError{Err: "missing port", Addr: "10.0.0.1:6881"}); strings.Contains(got, "10.0.0.1") {
		t.Fatalf("sanitizeTrialDetail(AddrError) leaked address: %q", got)
	}
	if got := sanitizeTrialDetail(&net.DNSError{Err: "no such host", Name: "secret.internal"}); strings.Contains(got, "secret.internal") {
		t.Fatalf("sanitizeTrialDetail(DNSError) leaked name: %q", got)
	}

	encoded, err := json.Marshal(Trial{
		Peer:   "1.2.3.4:6881",
		Source: "peer",
		Status: "inconclusive",
		Detail: sanitizeTrialDetail(opRefused),
	})
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(encoded), "Peer") || strings.Contains(string(encoded), "1.2.3.4") || strings.Contains(string(encoded), "192.168.1.50") {
		t.Fatalf("Trial JSON leaked peer or IP: %s", encoded)
	}
}

func TestReceivePieceRejectsMalformedHave(t *testing.T) {
	var response bytes.Buffer
	sendFrame(&response, []byte{4, 0, 1}) // invalid Have length (must be 5)
	requested := 0
	_, err := receivePiece(&wire{Reader: bytes.NewReader(response.Bytes())}, 0, 4, make([]byte, 20), &requested, 4, true)
	if err == nil || !strings.Contains(err.Error(), "have") {
		t.Fatalf("expected invalid have message error, got %v", err)
	}
}
