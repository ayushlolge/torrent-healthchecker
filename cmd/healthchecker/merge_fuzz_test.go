package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"testing"

	"github.com/anacrolix/torrent/metainfo"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/magnet"
)

func FuzzCheckedSources(f *testing.F) {
	f.Add([]byte(`{"Hash":"0123456789012345678901234567890123456789","Magnets":["magnet:?xt=urn:btih:0123456789012345678901234567890123456789"]}`))
	f.Add([]byte(`{}`))
	f.Add([]byte(`null`))
	f.Fuzz(func(t *testing.T, raw []byte) {
		if len(raw) > 64<<10 {
			t.Skip()
		}
		var out bytes.Buffer
		err := mergeMetadata(bytes.NewReader(raw), &out)
		if err != nil {
			if out.Len() != 0 {
				t.Fatal("rejected request emitted partial metadata")
			}
			return
		}
		var req struct{ Hash string }
		if json.Unmarshal(raw, &req) != nil {
			t.Fatal("accepted invalid JSON")
		}
		var actual string
		if bytes.HasPrefix(out.Bytes(), []byte("magnet:")) {
			m, err := magnet.Parse(out.String())
			if err != nil {
				t.Fatal(err)
			}
			actual = fmt.Sprintf("%x", m.InfoHash)
		} else {
			mi, err := metainfo.Load(bytes.NewReader(out.Bytes()))
			if err != nil {
				t.Fatal(err)
			}
			actual = mi.HashInfoBytes().HexString()
		}
		if !bytes.EqualFold([]byte(actual), []byte(req.Hash)) {
			t.Fatal("output changed the checked identity")
		}
	})
}
