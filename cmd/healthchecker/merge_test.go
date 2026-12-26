package main

import (
	"bytes"
	"crypto/sha1"
	"encoding/json"
	"fmt"
	"net/url"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/anacrolix/torrent/bencode"
	"github.com/anacrolix/torrent/metainfo"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/magnet"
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

func TestMergeDedup10kTrackersFast(t *testing.T) {
	raw := []byte("d4:name4:test6:lengthi4e6:pieces20:1234567890123456789012:piece lengthi4ee")
	hash := fmt.Sprintf("%x", sha1.Sum(raw))
	dups := make([]string, 10000)
	for i := range dups {
		if i%2 == 0 {
			dups[i] = "https://Example.INVALID/announce?k=1"
		} else {
			dups[i] = "https://example.invalid/announce?k=1"
		}
	}
	torrentBytes, err := bencode.Marshal(map[string]any{
		"info":          bencode.Bytes(raw),
		"announce-list": [][]string{dups},
	})
	if err != nil {
		t.Fatal(err)
	}
	req, _ := json.Marshal(map[string]any{"Hash": hash, "Torrents": [][]byte{torrentBytes}})
	start := time.Now()
	var out bytes.Buffer
	if err := mergeMetadata(bytes.NewReader(req), &out); err != nil {
		t.Fatal(err)
	}
	if elapsed := time.Since(start); elapsed > time.Second {
		t.Fatalf("dedup took too long: %v", elapsed)
	}
	mi, err := metainfo.Load(bytes.NewReader(out.Bytes()))
	if err != nil {
		t.Fatal(err)
	}
	count := 0
	for _, tier := range mi.AnnounceList {
		count += len(tier)
	}
	if count != 1 {
		t.Fatalf("expected 1 deduplicated tracker, got %d", count)
	}
}

func TestMergeRejectsMoreThanFiveCombinedSources(t *testing.T) {
	raw := []byte("d4:name4:test6:lengthi4e6:pieces20:1234567890123456789012:piece lengthi4ee")
	hash := fmt.Sprintf("%x", sha1.Sum(raw))
	torrentBytes, err := bencode.Marshal(map[string]any{"info": bencode.Bytes(raw)})
	if err != nil {
		t.Fatal(err)
	}
	mag := "magnet:?xt=urn:btih:" + hash
	req, _ := json.Marshal(map[string]any{
		"Hash":     hash,
		"Torrents": [][]byte{torrentBytes, torrentBytes, torrentBytes},
		"Magnets":  []string{mag, mag, mag},
	})
	var out bytes.Buffer
	if err := mergeMetadata(bytes.NewReader(req), &out); err == nil {
		t.Fatal("expected error for 3 torrents + 3 magnets = 6 sources")
	}
	if out.Len() != 0 {
		t.Fatal("expected empty output on error")
	}
}

func TestMergeRejectsPortlessUDPAndControlChars(t *testing.T) {
	hash := strings.Repeat("b", 40)
	trackers := []string{
		"udp://tracker.example/announce",
		"udp://tracker.example:0/announce",
		"udp://tracker.example:65536/announce",
		"https://a.invalid/x\x00y",
		"https://a.invalid/x\x1fy",
		"https://a.invalid/x\x7fy",
		"udp://tracker.example:6969/announce",
	}
	seeds := []string{
		"https://seed.invalid/a\x00b",
		"https://seed.invalid/a\x1fb",
		"https://seed.invalid/a\x7fb",
		"https://seed.invalid/ok",
	}
	v := url.Values{"xt": {"urn:btih:" + hash}, "tr": trackers, "ws": seeds}
	req, _ := json.Marshal(map[string]any{"Hash": hash, "Magnets": []string{"magnet:?" + v.Encode()}})
	var out bytes.Buffer
	if err := mergeMetadata(bytes.NewReader(req), &out); err != nil {
		t.Fatal(err)
	}
	m, err := magnet.Parse(out.String())
	if err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(m.Trackers, []string{"udp://tracker.example:6969/announce"}) {
		t.Fatalf("unexpected trackers: %#v", m.Trackers)
	}
	if !reflect.DeepEqual(m.WebSeeds, []string{"https://seed.invalid/ok"}) {
		t.Fatalf("unexpected seeds: %#v", m.WebSeeds)
	}
}

func TestMergeCapsTrackersAndSeeds(t *testing.T) {
	hash := strings.Repeat("c", 40)
	trackers := make([]string, 200)
	for i := range trackers {
		trackers[i] = fmt.Sprintf("https://t%d.invalid/announce", i)
	}
	seeds := make([]string, 50)
	for i := range seeds {
		seeds[i] = fmt.Sprintf("https://s%d.invalid/file", i)
	}
	v := url.Values{"xt": {"urn:btih:" + hash}, "tr": trackers, "ws": seeds}
	req, _ := json.Marshal(map[string]any{"Hash": hash, "Magnets": []string{"magnet:?" + v.Encode()}})
	var out bytes.Buffer
	if err := mergeMetadata(bytes.NewReader(req), &out); err != nil {
		t.Fatal(err)
	}
	m, err := magnet.Parse(out.String())
	if err != nil {
		t.Fatal(err)
	}
	if len(m.Trackers) != 128 {
		t.Fatalf("expected 128 trackers, got %d", len(m.Trackers))
	}
	if len(m.WebSeeds) != 32 {
		t.Fatalf("expected 32 seeds, got %d", len(m.WebSeeds))
	}
}

func TestMergeCapsTrackersAndSeedsInTorrent(t *testing.T) {
	raw := []byte("d4:name4:test6:lengthi4e6:pieces20:1234567890123456789012:piece lengthi4ee")
	hash := fmt.Sprintf("%x", sha1.Sum(raw))
	trackers := make([]string, 200)
	for i := range trackers {
		trackers[i] = fmt.Sprintf("https://t%d.invalid/announce", i)
	}
	seeds := make([]string, 50)
	for i := range seeds {
		seeds[i] = fmt.Sprintf("https://s%d.invalid/file", i)
	}
	torrentBytes, err := bencode.Marshal(map[string]any{
		"info":          bencode.Bytes(raw),
		"announce-list": [][]string{trackers},
		"url-list":      seeds,
	})
	if err != nil {
		t.Fatal(err)
	}
	req, _ := json.Marshal(map[string]any{"Hash": hash, "Torrents": [][]byte{torrentBytes}})
	var out bytes.Buffer
	if err := mergeMetadata(bytes.NewReader(req), &out); err != nil {
		t.Fatal(err)
	}
	mi, err := metainfo.Load(bytes.NewReader(out.Bytes()))
	if err != nil {
		t.Fatal(err)
	}
	count := 0
	for _, tier := range mi.AnnounceList {
		count += len(tier)
	}
	if count != 128 {
		t.Fatalf("expected 128 trackers, got %d", count)
	}
	if len(mi.UrlList) != 32 {
		t.Fatalf("expected 32 seeds, got %d", len(mi.UrlList))
	}
}

func TestMergeRejectsDeeplyNestedOuterTorrent(t *testing.T) {
	raw := []byte("d4:name4:test6:lengthi4e6:pieces20:1234567890123456789012:piece lengthi4ee")
	hash := fmt.Sprintf("%x", sha1.Sum(raw))
	nested := strings.Repeat("l", 40) + "i1e" + strings.Repeat("e", 40)
	torrentBytes := append([]byte("d4:info"), raw...)
	torrentBytes = append(torrentBytes, []byte("5:extra"+nested+"e")...)
	req, _ := json.Marshal(map[string]any{"Hash": hash, "Torrents": [][]byte{torrentBytes}})
	var out bytes.Buffer
	err := mergeMetadata(bytes.NewReader(req), &out)
	if err == nil || !strings.Contains(strings.ToLower(err.Error()), "depth") {
		t.Fatalf("expected bencode depth error for deeply nested outer torrent, got %v", err)
	}
	if out.Len() != 0 {
		t.Fatal("expected empty output on rejected torrent")
	}
}

func TestMergeAllowlistsOuterKeysAndFiltersBadURLs(t *testing.T) {
	raw := []byte("d4:name4:test6:lengthi4e6:pieces20:1234567890123456789012:piece lengthi4ee")
	hash := fmt.Sprintf("%x", sha1.Sum(raw))
	torrentBytes, err := bencode.Marshal(map[string]any{
		"info":          bencode.Bytes(raw),
		"announce":      "https://good.invalid/announce",
		"comment":       "kept",
		"created by":    "tester",
		"creation date": int64(1234567890),
		"encoding":      "UTF-8",
		"httpseeds":     []string{"https://evil.invalid/seed"},
		"nodes":         []any{[]any{"1.2.3.4", 6881}},
		"extra-key":     "drop-me",
		"announce-list": [][]string{
			{
				"https://good.invalid/announce#frag",
				"https://good.invalid:0/announce",
				"https://good.invalid:65536/announce",
				"https://127.0.0.1/announce",
				"https://10.0.0.1/announce",
				"https://169.254.169.254/announce",
				"https://[::1]/announce",
				"https://[3fff::1]/announce",
				"https://1.1.1.1/announce",
				"https://good.invalid:443/announce",
			},
		},
	})
	if err != nil {
		t.Fatal(err)
	}
	req, _ := json.Marshal(map[string]any{"Hash": hash, "Torrents": [][]byte{torrentBytes}})
	var out bytes.Buffer
	if err := mergeMetadata(bytes.NewReader(req), &out); err != nil {
		t.Fatal(err)
	}
	var outer map[string]bencode.Bytes
	if err := bencode.Unmarshal(out.Bytes(), &outer); err != nil {
		t.Fatal(err)
	}
	for _, disallowed := range []string{"httpseeds", "nodes", "extra-key"} {
		if _, present := outer[disallowed]; present {
			t.Fatalf("disallowed outer key %q survived merge", disallowed)
		}
	}
	for _, allowed := range []string{"info", "announce", "announce-list", "comment", "created by", "creation date", "encoding"} {
		if _, present := outer[allowed]; !present {
			t.Fatalf("allowed outer key %q missing after merge", allowed)
		}
	}
	mi, err := metainfo.Load(bytes.NewReader(out.Bytes()))
	if err != nil {
		t.Fatal(err)
	}
	want := [][]string{{"https://1.1.1.1/announce", "https://good.invalid:443/announce"}}
	if !reflect.DeepEqual([][]string(mi.AnnounceList), want) {
		t.Fatalf("AnnounceList = %#v, want %#v", [][]string(mi.AnnounceList), want)
	}
}
