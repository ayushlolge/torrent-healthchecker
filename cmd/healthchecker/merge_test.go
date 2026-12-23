package main

import (
	"bytes"
	"crypto/sha1"
	"encoding/json"
	"fmt"
	"reflect"
	"testing"

	"github.com/anacrolix/torrent/bencode"
	"github.com/anacrolix/torrent/metainfo"
)

func TestMergePreservesPrimaryAndSecondaryTiers(t *testing.T) {
	raw := []byte("d4:name4:test6:lengthi4e6:pieces20:1234567890123456789012:piece lengthi4ee")
	hash := sha1.Sum(raw)
	primary, _ := bencode.Marshal(map[string]any{"info": bencode.Bytes(raw),
		"announce": "https://legacy.invalid/a", "announce-list": [][]string{
			{"https://a.invalid/a", "https://b.invalid/a"}, {"https://c.invalid/a"}}})
	secondary, _ := bencode.Marshal(map[string]any{"info": bencode.Bytes(raw),
		"announce": "https://ignored.invalid/a", "announce-list": [][]string{
			{"https://b.invalid/a", "https://d.invalid/a", "https://e.invalid/a"}}})
	request, _ := json.Marshal(map[string]any{"Hash": fmt.Sprintf("%x", hash), "Torrents": [][]byte{primary, secondary}})
	var output bytes.Buffer
	if err := mergeMetadata(bytes.NewReader(request), &output); err != nil {
		t.Fatal(err)
	}
	mi, err := metainfo.Load(bytes.NewReader(output.Bytes()))
	want := [][]string{{"https://a.invalid/a", "https://b.invalid/a"}, {"https://c.invalid/a"}, {"https://d.invalid/a", "https://e.invalid/a"}}
	if err != nil || !reflect.DeepEqual([][]string(mi.AnnounceList), want) || mi.Announce != "https://legacy.invalid/a" || !bytes.Equal(mi.InfoBytes, raw) {
		t.Fatal(err, mi)
	}
}

func TestMergePreservesRawInfoAndCombinesValidatedSources(t *testing.T) {
	raw := []byte("d4:name4:test6:lengthi4e6:pieces20:1234567890123456789012:piece lengthi4ee")
	hash := sha1.Sum(raw)
	key := fmt.Sprintf("%x", hash)
	makeTorrent := func(tracker string) []byte {
		out, err := bencode.Marshal(map[string]any{"info": bencode.Bytes(raw),
			"announce": tracker, "comment": "keep this"})
		if err != nil {
			t.Fatal(err)
		}
		return out
	}
	for _, test := range []struct {
		name, hash, magnet string
		valid              bool
	}{
		{"valid", key, "magnet:?xt=urn:btih:" + key + "&tr=udp://tracker.invalid:80/announce&ws=https://seed.invalid/test&ws=file:///bad", true},
		{"wrong torrent", fmt.Sprintf("%040d", 1), "", false},
		{"wrong magnet", key, "magnet:?xt=urn:btih:0000000000000000000000000000000000000001", false},
	} {
		t.Run(test.name, func(t *testing.T) {
			magnets := []string{}
			if test.magnet != "" {
				magnets = append(magnets, test.magnet)
			}
			request, _ := json.Marshal(map[string]any{"Hash": test.hash,
				"Torrents": [][]byte{makeTorrent("https://first.invalid/announce"), makeTorrent("https://second.invalid/announce")},
				"Magnets":  magnets})
			var output bytes.Buffer
			err := mergeMetadata(bytes.NewReader(request), &output)
			if (err == nil) != test.valid {
				t.Fatal(err)
			}
			if !test.valid {
				if output.Len() != 0 {
					t.Fatal("partial output on failed validation")
				}
				return
			}
			mi, err := metainfo.Load(bytes.NewReader(output.Bytes()))
			if err != nil || !bytes.Equal(mi.InfoBytes, raw) || mi.HashInfoBytes() != hash || mi.Comment != "keep this" {
				t.Fatal(err, mi)
			}
			if len(mi.AnnounceList) != 3 || len(mi.UrlList) != 1 || mi.UrlList[0] != "https://seed.invalid/test" {
				t.Fatal(mi)
			}
		})
	}
}
