package peercheck

import (
	"crypto/sha1"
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
