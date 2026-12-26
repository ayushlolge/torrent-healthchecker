package main

import (
	"bytes"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/netip"
	"net/url"
	"strconv"
	"strings"

	"github.com/anacrolix/torrent/bencode"
	"github.com/anacrolix/torrent/metainfo"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/bencodeguard"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/magnet"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/netutil"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/peercheck"
)

const (
	maxMergedTrackers = 128
	maxMergedWebSeeds = 32
)

var allowedOuterTorrentKeys = map[string]struct{}{
	"info":          {},
	"announce":      {},
	"announce-list": {},
	"url-list":      {},
	"comment":       {},
	"created by":    {},
	"creation date": {},
	"encoding":      {},
}

func validPort(s string) bool {
	if s == "" {
		return false
	}
	for i := 0; i < len(s); i++ {
		if s[i] < '0' || s[i] > '9' {
			return false
		}
	}
	port, err := strconv.Atoi(s)
	return err == nil && port >= 1 && port <= 65535
}

func hasControlChar(s string) bool {
	for i := 0; i < len(s); i++ {
		if s[i] < 0x20 || s[i] == 0x7f {
			return true
		}
	}
	return false
}

func normalizedURLKey(u *url.URL) string {
	return strings.ToLower(u.Scheme) + "://" + strings.ToLower(u.Host) + u.RequestURI()
}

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
	if err != nil || len(hash) != 20 || len(request.Torrents)+len(request.Magnets) == 0 || len(request.Torrents)+len(request.Magnets) > 5 {
		return fmt.Errorf("expected a checked hash and at most five matching sources")
	}
	trackers, seeds := []string{}, []string{}
	seenTrackers := make(map[string]struct{}, maxMergedTrackers)
	seenSeeds := make(map[string]struct{}, maxMergedWebSeeds)
	tiers := [][]string{}
	displayName := ""
	add := func(dest *[]string, seen map[string]struct{}, limit int, raw string, tracker bool) {
		if len(*dest) >= limit || hasControlChar(raw) || strings.Contains(raw, "#") {
			return
		}
		u, err := url.Parse(raw)
		if err != nil || u.Hostname() == "" || u.User != nil || u.Fragment != "" {
			return
		}
		if u.Scheme != "https" && u.Scheme != "http" && !(tracker && u.Scheme == "udp") {
			return
		}
		if tracker && u.Scheme == "udp" {
			if !validPort(u.Port()) {
				return
			}
		} else if u.Port() != "" && !validPort(u.Port()) {
			return
		}
		if addr, err := netip.ParseAddr(u.Hostname()); err == nil && !netutil.IsPublicUnicast(addr) {
			return
		}
		key := normalizedURLKey(u)
		if _, dup := seen[key]; dup {
			return
		}
		seen[key] = struct{}{}
		*dest = append(*dest, raw)
	}
	addTier := func(urls []string) {
		start := len(trackers)
		for _, tracker := range urls {
			add(&trackers, seenTrackers, maxMergedTrackers, tracker, true)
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
		if err := bencodeguard.Validate(raw, bencodeguard.DefaultOptions()); err != nil {
			return fmt.Errorf("invalid torrent metadata bencode: %w", err)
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
			for key := range outer {
				if _, ok := allowedOuterTorrentKeys[key]; !ok {
					delete(outer, key)
				}
			}
			legacy := []string{}
			add(&legacy, make(map[string]struct{}, 1), 1, mi.Announce, true)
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
			add(&seeds, seenSeeds, maxMergedWebSeeds, seed, false)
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
			add(&seeds, seenSeeds, maxMergedWebSeeds, seed, false)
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
			encoded, err := bencode.Marshal(trackers[0])
			if err != nil {
				return err
			}
			outer["announce"] = encoded
		}
		encoded, err := bencode.Marshal(tiers)
		if err != nil {
			return err
		}
		outer["announce-list"] = encoded
	} else if _, present := outer["announce-list"]; present {
		encoded, err := bencode.Marshal([][]string{})
		if err != nil {
			return err
		}
		outer["announce-list"] = encoded
	}
	if len(seeds) > 0 {
		encoded, err := bencode.Marshal(seeds)
		if err != nil {
			return err
		}
		outer["url-list"] = encoded
	}
	return bencode.NewEncoder(out).Encode(outer)
}
