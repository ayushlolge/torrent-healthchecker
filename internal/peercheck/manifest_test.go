package peercheck

import (
	"bytes"
	"crypto/sha1"
	"errors"
	"math"
	"testing"

	"github.com/anacrolix/torrent/bencode"
)

func TestManifestStructure(t *testing.T) {
	digest := sha1.Sum([]byte("data"))
	for _, name := range []string{"valid single", "valid multi", "negative", "empty path", "both", "neither", "overflow", "zero single"} {
		t.Run(name, func(t *testing.T) {
			info := map[string]any{"name": "fixture", "length": 4, "piece length": 4, "pieces": digest[:]}
			file := map[string]any{"length": 4, "path": []string{"file"}}
			switch name {
			case "valid multi", "negative", "empty path", "overflow":
				delete(info, "length")
				info["files"] = []any{file}
			case "both":
				info["files"] = []any{file}
			case "neither":
				delete(info, "length")
			case "zero single":
				info["length"] = 0
			}
			if name == "negative" {
				file["length"] = -4
				info["files"] = []any{file, map[string]any{"length": 8, "path": []string{"other"}}}
			}
			if name == "empty path" {
				file["path"] = []string{}
			}
			if name == "overflow" {
				file["length"] = int64(math.MaxInt64)
				info["files"] = []any{file, map[string]any{"length": 1, "path": []string{"other"}}}
			}
			raw, err := bencode.Marshal(info)
			if err != nil {
				t.Fatal(err)
			}
			_, err = PublicInfo(raw)
			valid := name == "valid single" || name == "valid multi"
			if (err == nil) != valid {
				t.Fatalf("valid=%v error=%v", valid, err)
			}
		})
	}
}

func TestManifestHardening(t *testing.T) {
	digest := sha1.Sum([]byte("data"))

	t.Run("private torrent returns ErrPrivateTorrent", func(t *testing.T) {
		raw, err := bencode.Marshal(map[string]any{
			"name":         "fixture",
			"length":       4,
			"piece length": 4,
			"pieces":       digest[:],
			"private":      1,
		})
		if err != nil {
			t.Fatal(err)
		}
		_, err = PublicInfo(raw)
		if !errors.Is(err, ErrPrivateTorrent) {
			t.Fatalf("PublicInfo() error = %v, want ErrPrivateTorrent", err)
		}
	})

	t.Run("duplicate private key rejected", func(t *testing.T) {
		raw := append([]byte("d6:lengthi4e4:name7:fixture12:piece lengthi4e6:pieces20:"), digest[:]...)
		raw = append(raw, []byte("7:privatei1e7:privatei0ee")...)
		if _, err := PublicInfo(raw); err == nil {
			t.Fatal("expected duplicate private key to be rejected")
		}
	})

	for _, privVal := range []string{"i2e", "i-1e", "1:1", "1:0", "le"} {
		t.Run("non-i0e private value "+privVal, func(t *testing.T) {
			raw := append([]byte("d6:lengthi4e4:name7:fixture12:piece lengthi4e6:pieces20:"), digest[:]...)
			raw = append(raw, []byte("7:private"+privVal+"e")...)
			if _, err := PublicInfo(raw); !errors.Is(err, ErrPrivateTorrent) {
				t.Fatalf("PublicInfo(private=%s) error = %v, want ErrPrivateTorrent", privVal, err)
			}
		})
	}

	t.Run("deeply nested info dict rejected", func(t *testing.T) {
		// Depth > 32: 40 nested lists inside an extra field in the info dict.
		nested := append(bytes.Repeat([]byte("l"), 40), bytes.Repeat([]byte("e"), 40)...)
		base, err := bencode.Marshal(map[string]any{
			"name":         "fixture",
			"length":       4,
			"piece length": 4,
			"pieces":       digest[:],
		})
		if err != nil {
			t.Fatal(err)
		}
		// Inject "5:extra" + nested before final 'e' of root dict.
		raw := make([]byte, 0, len(base)+len("5:extra")+len(nested))
		raw = append(raw, base[:len(base)-1]...)
		raw = append(raw, "5:extra"...)
		raw = append(raw, nested...)
		raw = append(raw, 'e')

		if _, err := PublicInfo(raw); err == nil {
			t.Fatal("expected deeply nested bencode payload to be rejected")
		}
	})

	badPaths := []struct {
		name     string
		path     []string
		pathUtf8 []string
	}{
		{"dotdot", []string{".."}, nil},
		{"nested dotdot", []string{"dir", "..", "file"}, nil},
		{"dot", []string{"."}, nil},
		{"empty segment", []string{""}, nil},
		{"forward slash", []string{"a/b"}, nil},
		{"backslash", []string{`a\b`}, nil},
		{"nul byte", []string{"a\x00b"}, nil},
		{"utf8 dotdot", []string{"safe.txt"}, []string{"..", "evil.txt"}},
	}

	for _, tc := range badPaths {
		t.Run("path "+tc.name, func(t *testing.T) {
			file := map[string]any{
				"length": 4,
				"path":   tc.path,
			}
			if tc.pathUtf8 != nil {
				file["path.utf-8"] = tc.pathUtf8
			}
			raw, err := bencode.Marshal(map[string]any{
				"name":         "fixture",
				"piece length": 4,
				"pieces":       digest[:],
				"files":        []any{file},
			})
			if err != nil {
				t.Fatal(err)
			}
			if _, err := PublicInfo(raw); err == nil {
				t.Fatalf("expected invalid path %#v (utf8 %#v) to be rejected", tc.path, tc.pathUtf8)
			}
		})
	}
}
