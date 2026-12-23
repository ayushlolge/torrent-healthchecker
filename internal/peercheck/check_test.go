package peercheck

import (
	"bytes"
	"crypto/sha1"
	"testing"
)

func TestNegotiatedHaveAllAndEarlyUnchoke(t *testing.T) {
	for _, test := range []struct {
		name  string
		fast  bool
		kind  byte
		known bool
		field []byte
	}{
		{"have all", true, 14, true, []byte{255, 128}},
		{"have none", true, 15, true, []byte{0, 0}},
		{"unnegotiated have all", false, 14, false, nil},
	} {
		t.Run(test.name, func(t *testing.T) {
			hello := make([]byte, 68)
			copy(hello, "\x13BitTorrent protocol")
			hello[28] = 7
			hello[48] = 1
			if test.fast {
				hello[27] = 4
			}
			var input bytes.Buffer
			input.Write(hello)
			sendFrame(&input, []byte{1})
			sendFrame(&input, []byte{test.kind})
			w := &wire{Reader: bytes.NewReader(input.Bytes())}
			state := exchangeState(w, [20]byte{7}, [20]byte{}, 9)
			if !state.active || !state.unchoked || (state.field != nil) != test.known || !bytes.Equal(state.field, test.field) {
				t.Fatal(state)
			}
			if test.fast {
				if w.sent.Len() != 73 || !bytes.Equal(w.sent.Bytes()[68:], packet([]byte{15})) {
					t.Fatal("negotiated peer was not told we have no pieces")
				}
			} else if w.sent.Len() != 68 {
				t.Fatal("sent Fast Extension message without negotiation")
			}
		})
	}
	// A peer can unchoke before its bitfield and then wait for requests.
	hello := make([]byte, 68)
	copy(hello, "\x13BitTorrent protocol")
	hello[28] = 7
	hello[48] = 1
	var input bytes.Buffer
	input.Write(hello)
	sendFrame(&input, []byte{1})
	sendFrame(&input, []byte{5, 128})
	block := append(make([]byte, 9), []byte("data")...)
	block[0] = 7
	sendFrame(&input, block)
	w := &wire{Reader: bytes.NewReader(input.Bytes())}
	state := exchangeState(w, [20]byte{7}, [20]byte{}, 1)
	digest := sha1.Sum([]byte("data"))
	requested := 0
	received, err := receivePiece(w, 0, 4, digest[:], &requested, 4, state.unchoked)
	if err != nil || requested != 4 || received != 4 {
		t.Fatal(err, requested, received)
	}
}

type wire struct {
	*bytes.Reader
	sent bytes.Buffer
}

func (w *wire) Write(p []byte) (int, error) { return w.sent.Write(p) }

func TestExchange(t *testing.T) {
	hash := [20]byte{7}
	for _, tc := range []struct {
		name               string
		returnedHash, tail byte
		active, known      bool
	}{
		{"complete", 7, 0x80, true, true}, {"invalid padding", 7, 0x81, true, false}, {"different torrent", 8, 0x80, false, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			response := make([]byte, 68)
			copy(response, "\x13BitTorrent protocol")
			response[28] = tc.returnedHash
			response[48] = 1
			response = append(response, 0, 0, 0, 3, 5, 0xff, tc.tail)
			w := &wire{Reader: bytes.NewReader(response)}
			active, field := exchange(w, hash, [20]byte{}, 9)
			if active != tc.active || (field != nil) != tc.known || w.sent.Len() != 68 {
				t.Fatalf("active=%v field=%x sent=%d", active, field, w.sent.Len())
			}
		})
	}
}

func TestCollectiveCoverage(t *testing.T) {
	var report Report
	union := report.observe(nil, true, source{"first", []byte{0xa0}}, 4)
	union = report.observe(union, true, source{"second", []byte{0x50}}, 4)
	union = report.observe(union, true, source{"unknown", nil}, 4)
	if report.Complete != 0 || report.Maps != 2 || report.Active != 3 || !bytes.Equal(union, []byte{0xf0}) {
		t.Fatal(report, union)
	}
}

func TestLateMetadataValidatesSavedWireMapsWithoutRedial(t *testing.T) {
	r := Report{Checked: 6, Active: 6}
	for _, body := range [][]byte{{5, 255, 128}, {5, 1}, {5, 255, 129}, {14}, {15}, {5}} {
		var input bytes.Buffer
		hello := make([]byte, 68)
		copy(hello, "\x13BitTorrent protocol")
		hello[27], hello[48] = 4, 1
		input.Write(hello)
		sendFrame(&input, body)
		state := exchangeState(&wire{Reader: bytes.NewReader(input.Bytes())}, [20]byte{}, [20]byte{}, -1)
		if state.kind != 0 {
			r.pendingMaps = append(r.pendingMaps, observation{field: state.field, kind: state.kind})
		}
	}
	if r.Maps != 0 || r.Covered != 0 {
		t.Fatal("unvalidated maps counted", r)
	}
	r = r.WithPieceCount(9)
	if r.Checked != 6 || r.Active != 6 || r.Maps != 3 || r.Complete != 2 || r.Covered != 9 || r.Singles != 0 {
		t.Fatal(r)
	}
}

func TestSinglyAdvertisedPieces(t *testing.T) {
	var report Report
	union := report.observe(nil, true, source{"first", []byte{0xf0}}, 4)
	if report.Singles != 4 {
		t.Fatal(report)
	}
	union = report.observe(union, true, source{"second", []byte{0xc0}}, 4)
	if report.Singles != 2 {
		t.Fatal(report)
	}
	union = report.observe(union, true, source{"third", []byte{0xc0}}, 4)
	if report.Singles != 2 {
		t.Fatal("third copy reduced unrelated singleton count", report)
	}
	union = report.observe(union, true, source{"fourth", []byte{0x30}}, 4)
	if report.Singles != 0 || !bytes.Equal(union, []byte{0xf0}) {
		t.Fatal(report)
	}
}
