package magnet

import (
	"fmt"
	"testing"
)

func FuzzMagnetIdentity(f *testing.F) {
	for _, raw := range []string{"", "magnet:?xt=urn:btih:0123456789012345678901234567890123456789", "MAGNET:?xt=urn:btih:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", "magnet:?xt=%FF", "magnet:?xt=urn:btih:0000000000000000000000000000000000000000&xt=urn:btih:1111111111111111111111111111111111111111"} {
		f.Add(raw)
	}
	f.Fuzz(func(t *testing.T, raw string) {
		if len(raw) > 64<<10 {
			t.Skip()
		}
		m, err := Parse(raw)
		if err != nil {
			return
		}
		roundtrip, err := Parse(fmt.Sprintf("magnet:?xt=urn:btih:%x", m.InfoHash))
		if err != nil || roundtrip.InfoHash != m.InfoHash {
			t.Fatal("accepted identity failed canonical round trip")
		}
	})
}
