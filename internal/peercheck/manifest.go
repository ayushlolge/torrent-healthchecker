package peercheck

import (
	"errors"
	"fmt"
	"math"
	"strings"

	"github.com/anacrolix/torrent/bencode"
	"github.com/anacrolix/torrent/metainfo"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/bencodeguard"
)

// ErrPrivateTorrent indicates that a torrent info dictionary marks the torrent private.
var ErrPrivateTorrent = errors.New("private torrents are not supported")

// PublicInfo validates the original dictionary without rewriting its hashed bytes.
func PublicInfo(raw []byte) (metainfo.Info, error) {
	var info metainfo.Info
	if err := bencodeguard.Validate(raw, bencodeguard.DefaultOptions()); err != nil {
		return info, err
	}
	var fields map[string]bencode.Bytes
	if err := bencode.Unmarshal(raw, &fields); err != nil {
		return info, err
	}
	if rawPriv, present := fields["private"]; present && string(rawPriv) != "i0e" {
		return info, ErrPrivateTorrent
	}
	if err := bencode.Unmarshal(raw, &info); err != nil {
		return info, err
	}
	if info.Private != nil && *info.Private {
		return info, ErrPrivateTorrent
	}
	_, single := fields["length"]
	_, multi := fields["files"]
	if single == multi {
		return info, fmt.Errorf("expected exactly one public v1 file layout")
	}
	total := info.Length
	if multi {
		total = 0
		if len(info.Files) == 0 {
			return info, fmt.Errorf("empty file list")
		}
		var files []map[string]bencode.Bytes
		if err := bencode.Unmarshal(fields["files"], &files); err != nil {
			return info, err
		}
		for index, file := range info.Files {
			if _, present := files[index]["length"]; !present {
				return info, fmt.Errorf("missing file length")
			}
			if file.Length < 0 || file.Length > math.MaxInt64-total || len(file.Path) == 0 {
				return info, fmt.Errorf("invalid file length or empty path")
			}
			if !validPathSegments(file.Path) || !validPathSegments(file.PathUtf8) {
				return info, fmt.Errorf("invalid file path segment")
			}
			total += file.Length
		}
	}
	if !(Metadata{Total: total, PieceLength: info.PieceLength, Hashes: info.Pieces}).Valid() {
		return info, fmt.Errorf("invalid public v1 piece geometry")
	}
	return info, nil
}

func validPathSegments(segments []string) bool {
	for _, seg := range segments {
		if seg == "" || seg == "." || seg == ".." || strings.ContainsAny(seg, "/\\\x00") {
			return false
		}
	}
	return true
}
