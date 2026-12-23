package main

import (
	"bytes"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/url"
	"strings"

	"github.com/anacrolix/torrent/bencode"
	"github.com/anacrolix/torrent/metainfo"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/magnet"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/peercheck"
)

// With metadata, merge outer sources while preserving raw info and primary tiers.
// Without metadata, emit one validated magnet carrying the combined sources.
func mergeMetadata(in io.Reader, out io.Writer) error {
	var request struct {
		Hash     string
		Torrents [][]byte
		Magnets  []string
	}
	data, err := io.ReadAll(io.LimitReader(in, (16<<20)+1))
	if err != nil || len(data) > 16<<20 {
		return fmt.Errorf("metadata merge input exceeds limit")
	}
	if err = json.Unmarshal(data, &request); err != nil {
		return err
	}
	hash, err := hex.DecodeString(request.Hash)
	if err != nil || len(hash) != 20 || len(request.Torrents)+len(request.Magnets) == 0 || len(request.Torrents) > 5 || len(request.Magnets) > 5 {
		return fmt.Errorf("expected a checked hash and at most five matching sources")
	}
	trackers, seeds := []string{}, []string{}
	tiers := [][]string{}
	displayName := ""
	add := func(dest *[]string, raw string, tracker bool) {
		u, err := url.Parse(raw)
		if err != nil || u.Hostname() == "" || u.User != nil || u.Fragment != "" ||
			strings.ContainsAny(raw, "\r\n") {
			return
		}
		if u.Scheme != "https" && u.Scheme != "http" && !(tracker && u.Scheme == "udp") {
			return
		}
		for _, prior := range *dest {
			if prior == raw {
				return
			}
		}
		*dest = append(*dest, raw)
	}
	addTier := func(urls []string) {
		start := len(trackers)
		for _, tracker := range urls {
			add(&trackers, tracker, true)
		}
		if len(trackers) > start {
			tiers = append(tiers, append([]string(nil), trackers[start:]...))
		}
	}
	var outer map[string]bencode.Bytes
	for i, raw := range request.Torrents {
		if len(raw) > 2<<20 {
			return fmt.Errorf("torrent metadata exceeds 2 MiB")
		}
		mi, err := metainfo.Load(bytes.NewReader(raw))
		if err != nil {
			return err
		}
		_, err = peercheck.PublicInfo(mi.InfoBytes)
		actual := mi.HashInfoBytes()
		if err != nil || !bytes.Equal(actual[:], hash) {
			return fmt.Errorf("source metadata does not match the checked public torrent")
		}
		if i == 0 {
			if err = bencode.Unmarshal(raw, &outer); err != nil {
				return err
			}
			legacy := []string{}
			add(&legacy, mi.Announce, true)
			if len(legacy) == 0 {
				delete(outer, "announce")
			}
		}
		// BEP 12 clients use announce-list when present. Keep the legacy
		// announce in the primary outer dictionary without promoting it.
		if mi.AnnounceList != nil {
			for _, tier := range mi.AnnounceList {
				addTier(tier)
			}
		} else {
			addTier([]string{mi.Announce})
		}
		for _, seed := range mi.UrlList {
			add(&seeds, seed, false)
		}
	}
	for _, raw := range request.Magnets {
		m, err := magnet.Parse(raw)
		if err != nil || !bytes.Equal(m.InfoHash[:], hash) {
			return fmt.Errorf("magnet does not match the checked torrent")
		}
		if displayName == "" {
			displayName = m.DisplayName
		}
		for _, tracker := range m.Trackers {
			addTier([]string{tracker})
		}
		for _, seed := range m.WebSeeds {
			add(&seeds, seed, false)
		}
	}
	if len(request.Torrents) == 0 {
		values := url.Values{"xt": {"urn:btih:" + strings.ToLower(request.Hash)}}
		if displayName != "" {
			values.Set("dn", displayName)
		}
		values["tr"], values["ws"] = trackers, seeds
		_, err = io.WriteString(out, "magnet:?"+values.Encode())
		return err
	}
	delete(outer, "url-list")
	if len(trackers) > 0 {
		if _, present := outer["announce"]; !present {
			outer["announce"], _ = bencode.Marshal(trackers[0])
		}
		outer["announce-list"], _ = bencode.Marshal(tiers)
	} else if _, present := outer["announce-list"]; present {
		outer["announce-list"], _ = bencode.Marshal([][]string{})
	}
	if len(seeds) > 0 {
		outer["url-list"], _ = bencode.Marshal(seeds)
	}
	return bencode.NewEncoder(out).Encode(outer)
}
