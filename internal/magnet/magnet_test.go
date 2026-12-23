package magnet

import (
	"encoding/base32"
	"encoding/hex"
	"errors"
	"strings"
	"testing"
)

func TestParseHexAndOptionalFields(t *testing.T) {
	want := strings.Repeat("01", 20)
	parsed, err := Parse("magnet:?xt=urn:btih:" + want + "&dn=Debian+test&tr=udp%3A%2F%2Ftracker.example%3A80&ws=https%3A%2F%2Fexample.test%2Ffile")
	if err != nil {
		t.Fatal(err)
	}
	if got := hex.EncodeToString(parsed.InfoHash[:]); got != want {
		t.Fatalf("info hash = %s, want %s", got, want)
	}
	if parsed.DisplayName != "Debian test" {
		t.Fatalf("display name = %q", parsed.DisplayName)
	}
	if len(parsed.Trackers) != 1 || parsed.Trackers[0] != "udp://tracker.example:80" {
		t.Fatalf("trackers = %#v", parsed.Trackers)
	}
	if len(parsed.WebSeeds) != 1 || parsed.WebSeeds[0] != "https://example.test/file" {
		t.Fatalf("web seeds = %#v", parsed.WebSeeds)
	}
}

func TestParseBase32CaseInsensitively(t *testing.T) {
	want := [20]byte{0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19}
	encoded := base32.StdEncoding.WithPadding(base32.NoPadding).EncodeToString(want[:])
	parsed, err := Parse("MAGNET:?xt=URN%3Abtih%3A" + strings.ToLower(encoded))
	if err != nil {
		t.Fatal(err)
	}
	if parsed.InfoHash != want {
		t.Fatalf("info hash = %x, want %x", parsed.InfoHash, want)
	}
}

func TestParseRejectsInvalidOrAmbiguousMagnet(t *testing.T) {
	tests := []struct {
		name string
		uri  string
		want error
	}{
		{"wrong scheme", "https://example.test/?xt=urn:btih:" + strings.Repeat("0", 40), ErrInvalidURI},
		{"missing hash", "magnet:?dn=missing-hash", ErrMissingInfoHash},
		{"bad length", "magnet:?xt=urn:btih:1234", ErrInvalidInfoHash},
		{"bad encoding", "magnet:?xt=urn:btih:" + strings.Repeat("z", 40), ErrInvalidInfoHash},
		{"conflicting hashes", "magnet:?xt=urn:btih:" + strings.Repeat("0", 40) + "&xt=urn:btih:" + strings.Repeat("1", 40), ErrConflictingHashes},
		{"non-empty host", "magnet://evil.example/?xt=urn:btih:" + strings.Repeat("01", 20), ErrInvalidURI},
		{"non-empty path", "magnet:/foo?xt=urn:btih:" + strings.Repeat("01", 20), ErrInvalidURI},
		{"non-empty fragment", "magnet:?xt=urn:btih:" + strings.Repeat("01", 20) + "#frag", ErrInvalidURI},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			_, err := Parse(tt.uri)
			if !errors.Is(err, tt.want) {
				t.Fatalf("Parse() error = %v, want %v", err, tt.want)
			}
		})
	}
}
