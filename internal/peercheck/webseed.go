package peercheck

import (
	"bytes"
	"context"
	"crypto/sha1"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"strings"
	"time"

	"github.com/torrent-healthchecker/torrent-healthchecker/internal/netutil"
)

const maxWebSeeds = 3

// SingleFileSeeds resolves up to limit (default 3 when <= 0) unique valid
// single-file HTTP/HTTPS seed URLs using the name from verified metadata.
func SingleFileSeeds(seeds []string, name string, limit int) []string {
	if limit <= 0 {
		limit = maxWebSeeds
	}
	seen := make(map[string]struct{}, limit)
	out := make([]string, 0, min(limit, len(seeds)))
	for _, raw := range seeds {
		if hasControlChar(raw) {
			continue
		}
		u, err := url.Parse(raw)
		if err != nil || !allowedSeed(u) {
			continue
		}
		if strings.HasSuffix(u.Path, "/") || u.Path == "" {
			if name == "" || name == "." || name == ".." || strings.ContainsAny(name, "/\\") || hasControlChar(name) {
				continue
			}
			u.Path += name
			u.RawPath = ""
			if !allowedSeed(u) {
				continue
			}
		}
		key := canonicalSeedKey(u)
		if _, dup := seen[key]; dup {
			continue
		}
		seen[key] = struct{}{}
		out = append(out, u.String())
		if len(out) == limit {
			break
		}
	}
	return out
}

// SingleFileSeed resolves the first valid BEP 19 URL using the name from verified metadata.
func SingleFileSeed(seeds []string, name string) string {
	if list := SingleFileSeeds(seeds, name, 1); len(list) > 0 {
		return list[0]
	}
	return ""
}

func hasControlChar(s string) bool {
	for i := 0; i < len(s); i++ {
		if s[i] < 0x20 || s[i] == 0x7f {
			return true
		}
	}
	return false
}

func canonicalSeedKey(u *url.URL) string {
	return strings.ToLower(u.Scheme) + "://" + strings.ToLower(u.Host) + u.RequestURI()
}

func allowedSeed(u *url.URL) bool {
	if u == nil || hasControlChar(u.String()) || hasControlChar(u.Host) || hasControlChar(u.Path) || hasControlChar(u.RawPath) || hasControlChar(u.RawQuery) || hasControlChar(u.Opaque) {
		return false
	}
	return (u.Scheme == "https" || u.Scheme == "http") && u.Hostname() != "" && u.User == nil && u.Fragment == ""
}

func checkWebSeedRedirect(req *http.Request, via []*http.Request) error {
	if req.Method != http.MethodHead || len(via) > 4 || !allowedSeed(req.URL) {
		return http.ErrUseLastResponse
	}
	for _, prev := range via {
		if prev.URL != nil && strings.EqualFold(prev.URL.Scheme, "https") && !strings.EqualFold(req.URL.Scheme, "https") {
			return http.ErrUseLastResponse
		}
	}
	return nil
}

func (r Report) VerifyWithWebSeed(parent context.Context, hash [20]byte, m Metadata, seed string) Trial {
	if seed == "" {
		return r.VerifyWithWebSeeds(parent, hash, m, nil)
	}
	return r.VerifyWithWebSeeds(parent, hash, m, []string{seed})
}

func (r Report) VerifyWithWebSeeds(parent context.Context, hash [20]byte, m Metadata, seeds []string) Trial {
	transport := &http.Transport{
		DialContext:            netutil.DialPublic,
		DisableCompression:     true,
		DisableKeepAlives:      true,
		MaxResponseHeaderBytes: 32768,
		TLSHandshakeTimeout:    5 * time.Second,
		ResponseHeaderTimeout:  5 * time.Second,
		IdleConnTimeout:        10 * time.Second,
	}
	defer transport.CloseIdleConnections()
	client := &http.Client{Transport: transport, CheckRedirect: checkWebSeedRedirect}
	return r.verifyWithWebSeeds(parent, hash, m, seeds, client, dialPublicPeer)
}

func (r Report) verifyWithWebSeeds(parent context.Context, hash [20]byte, m Metadata, seeds []string, client *http.Client, dial func(context.Context, string) (net.Conn, error)) Trial {
	start := time.Now()
	ctx, cancel := context.WithTimeout(parent, 30*time.Second)
	defer cancel()
	trial := r.verify(ctx, hash, m, dial)
	if trial.Status == "piece verified" {
		trial.Source = "peer"
		return trial
	}
	if trial.Status != "inconclusive" || trial.Requested != 0 || ctx.Err() != nil {
		return trial
	}
	candidates := filterWebSeeds(seeds, maxWebSeeds)
	if len(candidates) == 0 {
		return trial
	}
	previousReceived := trial.Received
	var last Trial
	for _, seed := range candidates {
		if ctx.Err() != nil {
			break
		}
		last = webPiece(ctx, client, seed, m)
		if last.Status == "piece verified" || last.Requested != 0 || last.Received != 0 {
			break
		}
	}
	if last.Status == "" {
		return trial
	}
	last.Received += previousReceived
	last.Milliseconds = time.Since(start).Milliseconds()
	return last
}

func filterWebSeeds(seeds []string, limit int) []string {
	seen := make(map[string]struct{}, limit)
	out := make([]string, 0, min(limit, len(seeds)))
	for _, raw := range seeds {
		if raw == "" || hasControlChar(raw) {
			continue
		}
		u, err := url.Parse(raw)
		if err != nil || !allowedSeed(u) {
			continue
		}
		key := canonicalSeedKey(u)
		if _, dup := seen[key]; dup {
			continue
		}
		seen[key] = struct{}{}
		out = append(out, u.String())
		if len(out) == limit {
			break
		}
	}
	return out
}

func webPiece(ctx context.Context, client *http.Client, seed string, m Metadata) Trial {
	t := Trial{Status: "trial unavailable", Source: "web seed"}
	if !m.Valid() {
		return t
	}
	index := 0
	if m.PieceLength > maxPiece {
		index = len(m.Hashes)/20 - 1
	}
	start := int64(index) * m.PieceLength
	size := min(m.PieceLength, m.Total-start)
	if size > maxPiece {
		return t
	}
	t.Status = "inconclusive"
	if hasControlChar(seed) {
		t.Detail = "Invalid web seed URL"
		return t
	}
	parsedSeed, err := url.Parse(seed)
	if err != nil || !allowedSeed(parsedSeed) {
		t.Detail = "Invalid web seed URL"
		return t
	}
	head, err := http.NewRequestWithContext(ctx, http.MethodHead, parsedSeed.String(), nil)
	if err != nil {
		t.Detail = "Invalid web seed URL"
		return t
	}
	res, err := client.Do(head)
	if err != nil {
		t.Detail = "Web seed connection failed"
		return t
	}
	res.Body.Close()
	if res.StatusCode < 200 || res.StatusCode >= 300 {
		t.Detail = fmt.Sprintf("Web seed HEAD failed (HTTP %d)", res.StatusCode)
		return t
	}
	if !allowedSeed(res.Request.URL) {
		t.Detail = "Invalid web seed destination"
		return t
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, res.Request.URL.String(), nil)
	if err != nil {
		t.Detail = "Invalid web seed destination"
		return t
	}
	interval := fmt.Sprintf("%d-%d", start, start+size-1)
	req.Header.Set("Range", "bytes="+interval)
	req.Header.Set("Accept-Encoding", "identity")
	res, err = client.Do(req)
	if err != nil {
		t.Detail = "Web seed range request failed"
		return t
	}
	defer res.Body.Close()
	if res.StatusCode != http.StatusOK && res.StatusCode != http.StatusPartialContent {
		t.Detail = fmt.Sprintf("Expected a matching byte range (HTTP %d)", res.StatusCode)
		return t
	}
	if enc := strings.TrimSpace(res.Header.Get("Content-Encoding")); enc != "" && !strings.EqualFold(enc, "identity") {
		t.Detail = "unsupported content encoding"
		return t
	}
	t.Requested += int(size)
	if res.StatusCode != http.StatusPartialContent || res.Header.Get("Content-Range") != "bytes "+interval+fmt.Sprintf("/%d", m.Total) || res.ContentLength >= 0 && res.ContentLength != size {
		t.Detail = fmt.Sprintf("Expected a matching byte range (HTTP %d)", res.StatusCode)
		return t
	}
	h := sha1.New()
	n, err := io.CopyN(h, res.Body, size)
	t.Received = int(n)
	if err != nil {
		t.Detail = "Incomplete web seed piece"
		return t
	}
	if !bytes.Equal(h.Sum(nil), m.Hashes[index*20:index*20+20]) {
		t.Detail = "Web seed piece hash mismatch"
		return t
	}
	t.Status = "piece verified"
	return t
}
