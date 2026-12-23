package peercheck

import (
	"bytes"
	"crypto/sha1"
	"fmt"
	"testing"
)

func FuzzMetadataWire(f *testing.F) {
	raw := []byte("d6:lengthi4e4:name7:fixture12:piece lengthi4e6:pieces20:")
	digest := sha1.Sum([]byte("data"))
	raw = append(raw, digest[:]...)
	raw = append(raw, 'e')
	hash := sha1.Sum(raw)
	var seed bytes.Buffer
	hello := make([]byte, 68)
	copy(hello, "\x13BitTorrent protocol")
	hello[25] = 16
	copy(hello[28:], hash[:])
	seed.Write(hello)
	sendFrame(&seed, append([]byte{20, 0}, []byte(fmt.Sprintf("d1:md11:ut_metadatai7ee13:metadata_sizei%dee", len(raw)))...))
	sendFrame(&seed, append([]byte{20, 1}, append([]byte(fmt.Sprintf("d8:msg_typei1e5:piecei0e10:total_sizei%dee", len(raw))), raw...)...))
	f.Add(seed.Bytes())
	f.Add([]byte{})
	f.Add(bytes.Repeat([]byte{255}, 80))
	f.Fuzz(func(t *testing.T, input []byte) {
		if len(input) > 64<<10 {
			t.Skip()
		}
		result := readInfo(&wire{Reader: bytes.NewReader(input)}, hash)
		_, validationErr := PublicInfo(result)
		if result != nil && (len(result) > 2<<20 || sha1.Sum(result) != hash || validationErr != nil) {
			t.Fatal("unvalidated metadata escaped hash or size checks")
		}
	})
}
