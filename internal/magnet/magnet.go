// Package magnet parses the BitTorrent v1 magnet-link fields needed for DHT lookup.
package magnet

import (
	"encoding/base32"
	"encoding/hex"
	"errors"
	"fmt"
	"net/url"
	"strings"
)

var (
	ErrInvalidURI        = errors.New("invalid magnet URI")
	ErrMissingInfoHash   = errors.New("magnet URI has no BitTorrent v1 info hash")
	ErrInvalidInfoHash   = errors.New("invalid BitTorrent v1 info hash")
	ErrConflictingHashes = errors.New("magnet URI contains conflicting BitTorrent v1 info hashes")
)

// Magnet holds the v1 info hash and a few descriptive magnet fields.
// The hash is the only field used by DHT discovery.
type Magnet struct {
	InfoHash    [20]byte
	DisplayName string
	Trackers    []string
	WebSeeds    []string
}

// Parse accepts BTIH info hashes encoded as 40 hexadecimal or 32 base32 characters.
// Other exact-topic namespaces, such as BitTorrent v2 BTMH, are ignored for now.
func Parse(raw string) (Magnet, error) {
	u, err := url.Parse(raw)
	if err != nil || !strings.EqualFold(u.Scheme, "magnet") || u.Opaque != "" || u.User != nil || u.Host != "" || u.Path != "" || u.Fragment != "" {
		return Magnet{}, ErrInvalidURI
	}
	values, err := url.ParseQuery(u.RawQuery)
	if err != nil {
		return Magnet{}, fmt.Errorf("%w: %v", ErrInvalidURI, err)
	}

	var parsedHash [20]byte
	hashFound := false
	for _, topic := range values["xt"] {
		prefix, hashText, found := strings.Cut(topic, ":")
		if !found || !strings.EqualFold(prefix, "urn") {
			continue
		}
		namespace, hashText, found := strings.Cut(hashText, ":")
		if !found || !strings.EqualFold(namespace, "btih") {
			continue
		}

		hash, err := decodeInfoHash(hashText)
		if err != nil {
			return Magnet{}, err
		}
		if hashFound && hash != parsedHash {
			return Magnet{}, ErrConflictingHashes
		}
		parsedHash = hash
		hashFound = true
	}
	if !hashFound {
		return Magnet{}, ErrMissingInfoHash
	}

	return Magnet{
		InfoHash:    parsedHash,
		DisplayName: values.Get("dn"),
		Trackers:    append([]string(nil), values["tr"]...),
		WebSeeds:    append([]string(nil), values["ws"]...),
	}, nil
}

func decodeInfoHash(value string) ([20]byte, error) {
	var hash [20]byte
	switch len(value) {
	case 40:
		decoded, err := hex.DecodeString(value)
		if err != nil {
			return hash, fmt.Errorf("%w: %v", ErrInvalidInfoHash, err)
		}
		copy(hash[:], decoded)
		return hash, nil
	case 32:
		decoded, err := base32.StdEncoding.WithPadding(base32.NoPadding).DecodeString(strings.ToUpper(value))
		if err != nil || len(decoded) != len(hash) {
			return hash, ErrInvalidInfoHash
		}
		copy(hash[:], decoded)
		return hash, nil
	default:
		return hash, ErrInvalidInfoHash
	}
}
