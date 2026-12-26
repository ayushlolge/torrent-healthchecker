package netutil

import (
	"context"
	"net"
	"net/netip"
	"strings"
	"testing"
	"time"
)

func TestIsPublicUnicast(t *testing.T) {
	tests := []struct {
		name string
		addr netip.Addr
		want bool
	}{
		// Invalid
		{name: "invalid", addr: netip.Addr{}, want: false},

		// Public IPv4
		{name: "cloudflare_dns", addr: netip.MustParseAddr("1.1.1.1"), want: true},
		{name: "google_dns", addr: netip.MustParseAddr("8.8.8.8"), want: true},
		{name: "mapped_public_v4", addr: netip.MustParseAddr("::ffff:1.1.1.1"), want: true},

		// Non-public IPv4 (stdlib categories)
		{name: "v4_unspecified", addr: netip.MustParseAddr("0.0.0.0"), want: false},
		{name: "v4_this_net", addr: netip.MustParseAddr("0.1.2.3"), want: false},
		{name: "v4_private_10", addr: netip.MustParseAddr("10.0.0.1"), want: false},
		{name: "v4_private_172", addr: netip.MustParseAddr("172.16.0.1"), want: false},
		{name: "v4_private_192", addr: netip.MustParseAddr("192.168.1.1"), want: false},
		{name: "v4_loopback", addr: netip.MustParseAddr("127.0.0.1"), want: false},
		{name: "v4_mapped_loopback", addr: netip.MustParseAddr("::ffff:127.0.0.1"), want: false},
		{name: "v4_link_local", addr: netip.MustParseAddr("169.254.1.1"), want: false},
		{name: "v4_multicast", addr: netip.MustParseAddr("224.0.0.1"), want: false},
		{name: "v4_broadcast", addr: netip.MustParseAddr("255.255.255.255"), want: false},

		// IPv4 special prefixes
		{name: "v4_cgnat_start", addr: netip.MustParseAddr("100.64.0.1"), want: false},
		{name: "v4_cgnat_end", addr: netip.MustParseAddr("100.127.255.254"), want: false},
		{name: "v4_outside_cgnat", addr: netip.MustParseAddr("100.128.0.1"), want: true},
		{name: "v4_ietf_protocol", addr: netip.MustParseAddr("192.0.0.1"), want: false},
		{name: "v4_test_net_1", addr: netip.MustParseAddr("192.0.2.1"), want: false},
		{name: "v4_benchmarking", addr: netip.MustParseAddr("198.18.0.1"), want: false},
		{name: "v4_benchmarking_high", addr: netip.MustParseAddr("198.19.255.254"), want: false},
		{name: "v4_test_net_2", addr: netip.MustParseAddr("198.51.100.1"), want: false},
		{name: "v4_test_net_3", addr: netip.MustParseAddr("203.0.113.1"), want: false},
		{name: "v4_reserved_240", addr: netip.MustParseAddr("240.0.0.1"), want: false},
		{name: "v4_reserved_254", addr: netip.MustParseAddr("254.0.0.1"), want: false},

		// Public IPv6
		{name: "v6_google_dns", addr: netip.MustParseAddr("2001:4860:4860::8888"), want: true},
		{name: "v6_cloudflare_dns", addr: netip.MustParseAddr("2606:4700:4700::1111"), want: true},

		// Non-public IPv6
		{name: "v6_unspecified", addr: netip.MustParseAddr("::"), want: false},
		{name: "v6_loopback", addr: netip.MustParseAddr("::1"), want: false},
		{name: "v6_ula", addr: netip.MustParseAddr("fc00::1"), want: false},
		{name: "v6_ula_fd", addr: netip.MustParseAddr("fd12:3456:789a::1"), want: false},
		{name: "v6_link_local", addr: netip.MustParseAddr("fe80::1"), want: false},
		{name: "v6_multicast", addr: netip.MustParseAddr("ff02::1"), want: false},
		{name: "v6_non_2000_3", addr: netip.MustParseAddr("4000::1"), want: false},
		{name: "v6_teredo", addr: netip.MustParseAddr("2001::1"), want: false},
		{name: "v6_benchmarking", addr: netip.MustParseAddr("2001:2::1"), want: false},
		{name: "v6_amt", addr: netip.MustParseAddr("2001:3::1"), want: false},
		{name: "v6_orchid_deprecated", addr: netip.MustParseAddr("2001:10::1"), want: false},
		{name: "v6_orchid_v2", addr: netip.MustParseAddr("2001:20::1"), want: false},
		{name: "v6_drone_remote_id", addr: netip.MustParseAddr("2001:30::1"), want: false},
		{name: "v6_documentation", addr: netip.MustParseAddr("2001:db8::1"), want: false},
		{name: "v6_6to4", addr: netip.MustParseAddr("2002::1"), want: false},
		{name: "v6_doc_rfc9637", addr: netip.MustParseAddr("3fff::1"), want: false},
		{name: "v6_zoned_link_local", addr: netip.MustParseAddr("fe80::1%eth0"), want: false},
		{name: "v6_zoned_global", addr: netip.MustParseAddr("2606:4700::1%lo"), want: false},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			if got := IsPublicUnicast(tc.addr); got != tc.want {
				t.Fatalf("IsPublicUnicast(%v) = %v, want %v", tc.addr, got, tc.want)
			}
		})
	}
}

func TestCanonicalAddrPort(t *testing.T) {
	tests := []struct {
		name     string
		addr     netip.Addr
		port     int
		wantStr  string
		wantOK   bool
	}{
		{
			name:    "mapped_v4_canonicalized",
			addr:    netip.MustParseAddr("::ffff:1.1.1.1"),
			port:    6881,
			wantStr: "1.1.1.1:6881",
			wantOK:  true,
		},
		{
			name:    "v6_public",
			addr:    netip.MustParseAddr("2001:4860:4860::8888"),
			port:    443,
			wantStr: "[2001:4860:4860::8888]:443",
			wantOK:  true,
		},
		{
			name:   "port_zero",
			addr:   netip.MustParseAddr("1.1.1.1"),
			port:   0,
			wantOK: false,
		},
		{
			name:   "port_negative",
			addr:   netip.MustParseAddr("1.1.1.1"),
			port:   -1,
			wantOK: false,
		},
		{
			name:   "port_too_high",
			addr:   netip.MustParseAddr("1.1.1.1"),
			port:   65536,
			wantOK: false,
		},
		{
			name:   "private_rejected",
			addr:   netip.MustParseAddr("192.168.1.1"),
			port:   6881,
			wantOK: false,
		},
		{
			name:   "invalid_addr",
			addr:   netip.Addr{},
			port:   6881,
			wantOK: false,
		},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			got, ok := CanonicalAddrPort(tc.addr, tc.port)
			if ok != tc.wantOK || got != tc.wantStr {
				t.Fatalf("CanonicalAddrPort(%v, %d) = (%q, %v), want (%q, %v)", tc.addr, tc.port, got, ok, tc.wantStr, tc.wantOK)
			}
		})
	}
}

func TestParseCanonicalPeer(t *testing.T) {
	got, ok := ParseCanonicalPeer("::ffff:1.1.1.1", 6881)
	if !ok || got != "1.1.1.1:6881" {
		t.Fatalf("ParseCanonicalPeer(::ffff:1.1.1.1, 6881) = (%q, %v), want (%q, true)", got, ok, "1.1.1.1:6881")
	}

	for _, bad := range []struct {
		ip   string
		port int
	}{
		{"not-an-ip", 6881},
		{"127.0.0.1", 6881},
		{"10.0.0.1", 6881},
		{"1.1.1.1", 0},
		{"1.1.1.1", 70000},
	} {
		if got, ok := ParseCanonicalPeer(bad.ip, bad.port); ok || got != "" {
			t.Fatalf("ParseCanonicalPeer(%q, %d) = (%q, %v), want (\"\", false)", bad.ip, bad.port, got, ok)
		}
	}
}

func TestDialPublicRejectsNonPublicAndBadInputs(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen loopback: %v", err)
	}
	defer ln.Close()

	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()

	// Even with a live loopback listener, DialPublic must refuse loopback / private / invalid inputs.
	badAddrs := []string{
		ln.Addr().String(),
		"localhost:80",
		"127.0.0.1:80",
		"[::1]:80",
		"[::ffff:127.0.0.1]:80",
		"10.0.0.1:80",
		"169.254.169.254:80",
		"1.1.1.1:0",
		"1.1.1.1:65536",
		"1.1.1.1:abc",
		"missingport",
	}

	for _, addr := range badAddrs {
		conn, err := DialPublic(ctx, "tcp", addr)
		if err == nil {
			conn.Close()
			t.Fatalf("DialPublic(%q) succeeded unexpectedly", addr)
		}
		if strings.TrimSpace(err.Error()) == "" {
			t.Fatalf("DialPublic(%q) returned empty error", addr)
		}
	}

	for _, network := range []string{"udp", "udp4", "udp6", "ip"} {
		conn, err := DialPublic(ctx, network, "1.1.1.1:53")
		if err == nil {
			conn.Close()
			t.Fatalf("DialPublic(%q) succeeded unexpectedly", network)
		}
		if !strings.Contains(err.Error(), "unsupported network") {
			t.Fatalf("DialPublic(%q) error = %v, want unsupported network", network, err)
		}
	}
}
