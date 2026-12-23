package peercheck

import (
	"bytes"
	"context"
	"crypto/sha1"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"strings"
	"time"
)

// SingleFileSeed resolves a BEP 19 directory URL using the name from verified metadata.
func SingleFileSeed(seeds []string, name string) string {
	for _, raw := range seeds {
		u, err := url.Parse(raw)
		if err != nil || !allowedSeed(u) {
			continue
		}
		if strings.HasSuffix(u.Path, "/") || u.Path == "" {
			if name == "" || name == "." || name == ".." || strings.ContainsAny(name, "/\\") {
				continue
			}
			u.Path += name
			u.RawPath = ""
		}
		return u.String()
	}
	return ""
}

func allowedSeed(u *url.URL) bool {
	return (u.Scheme == "https" || u.Scheme == "http") && u.Hostname() != "" && u.User == nil && u.Fragment == ""
}

func dialPublic(ctx context.Context, network, address string) (net.Conn, error) {
	host, port, err := net.SplitHostPort(address)
	if err != nil {
		return nil, err
	}
	ips, err := net.DefaultResolver.LookupNetIP(ctx, "ip", host)
	if err != nil {
		return nil, err
	}
	for _, ip := range ips {
		ip = ip.Unmap()
		if !ip.IsGlobalUnicast() || ip.IsPrivate() || netip.MustParsePrefix("100.64.0.0/10").Contains(ip) || ip.Is6() && !netip.MustParsePrefix("2000::/3").Contains(ip) {
			continue
		}
		c, e := (&net.Dialer{}).DialContext(ctx, network, net.JoinHostPort(ip.String(), port))
		if e == nil {
			return c, nil
		}
	}
	return nil, errors.New("no reachable public web seed address")
}

func (r Report) VerifyWithWebSeed(parent context.Context, hash [20]byte, m Metadata, seed string) Trial {
	transport := &http.Transport{DialContext: dialPublic, DisableCompression: true, DisableKeepAlives: true, MaxResponseHeaderBytes: 32768}
	defer transport.CloseIdleConnections()
	client := &http.Client{Transport: transport, CheckRedirect: func(req *http.Request, via []*http.Request) error {
		if req.Method == http.MethodHead && len(via) <= 4 && allowedSeed(req.URL) {
			return nil
		}
		return http.ErrUseLastResponse
	}}
	return r.verifyWithWebSeed(parent, hash, m, seed, client)
}

func (r Report) verifyWithWebSeed(parent context.Context, hash [20]byte, m Metadata, seed string, client *http.Client) Trial {
	start := time.Now()
	ctx, cancel := context.WithTimeout(parent, 30*time.Second)
	defer cancel()
	trial := r.Verify(ctx, hash, m)
	if trial.Status == "piece verified" {
		trial.Source = "peer"
	}
	if seed == "" || trial.Status != "inconclusive" || trial.Requested != 0 || ctx.Err() != nil {
		return trial
	}
	previousReceived := trial.Received
	trial = webPiece(ctx, client, seed, m)
	trial.Received += previousReceived
	trial.Milliseconds = time.Since(start).Milliseconds()
	return trial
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
	head, err := http.NewRequestWithContext(ctx, http.MethodHead, seed, nil)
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
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, res.Request.URL.String(), nil)
	if err != nil {
		t.Detail = "Invalid web seed destination"
		return t
	}
	interval := fmt.Sprintf("%d-%d", start, start+size-1)
	req.Header.Set("Range", "bytes="+interval)
	req.Header.Set("Accept-Encoding", "identity")
	t.Requested = int(size)
	res, err = client.Do(req)
	if err != nil {
		t.Detail = "Web seed range request failed"
		return t
	}
	defer res.Body.Close()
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
