package netutil

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/netip"
	"strconv"
	"time"
)

const (
	maxDialPublicIPs    = 8
	maxPerIPDialTimeout = 2 * time.Second
)

var (
	blockedV4Prefixes = []netip.Prefix{
		netip.MustParsePrefix("0.0.0.0/8"),       // "This" network (RFC 1122)
		netip.MustParsePrefix("100.64.0.0/10"),   // CGNAT (RFC 6598)
		netip.MustParsePrefix("192.0.0.0/24"),    // IETF Protocol Assignments
		netip.MustParsePrefix("192.0.2.0/24"),    // TEST-NET-1
		netip.MustParsePrefix("198.18.0.0/15"),   // Benchmarking
		netip.MustParsePrefix("198.51.100.0/24"), // TEST-NET-2
		netip.MustParsePrefix("203.0.113.0/24"),  // TEST-NET-3
		netip.MustParsePrefix("240.0.0.0/4"),     // Reserved
	}

	v6GlobalUnicastRange = netip.MustParsePrefix("2000::/3")
	blockedV6Prefixes    = []netip.Prefix{
		netip.MustParsePrefix("2001::/32"),     // Teredo
		netip.MustParsePrefix("2001:2::/48"),   // Benchmarking
		netip.MustParsePrefix("2001:3::/32"),   // AMT
		netip.MustParsePrefix("2001:10::/28"),  // Deprecated ORCHID
		netip.MustParsePrefix("2001:20::/28"),  // ORCHIDv2
		netip.MustParsePrefix("2001:30::/28"),  // Drone Remote ID
		netip.MustParsePrefix("2001:db8::/32"), // Documentation
		netip.MustParsePrefix("2002::/16"),     // 6to4
		netip.MustParsePrefix("3fff::/20"),     // Documentation (RFC 9637)
	}
)

// IsPublicUnicast reports whether addr is a globally routable public unicast IP.
func IsPublicUnicast(addr netip.Addr) bool {
	if !addr.IsValid() || addr.Zone() != "" {
		return false
	}
	addr = addr.Unmap()
	if !addr.IsGlobalUnicast() ||
		addr.IsPrivate() ||
		addr.IsLoopback() ||
		addr.IsLinkLocalUnicast() ||
		addr.IsLinkLocalMulticast() ||
		addr.IsMulticast() ||
		addr.IsUnspecified() {
		return false
	}

	if addr.Is4() {
		for _, p := range blockedV4Prefixes {
			if p.Contains(addr) {
				return false
			}
		}
		return true
	}

	if !v6GlobalUnicastRange.Contains(addr) {
		return false
	}
	for _, p := range blockedV6Prefixes {
		if p.Contains(addr) {
			return false
		}
	}
	return true
}

// CanonicalAddrPort normalizes addr (unmapping IPv4-mapped IPv6) and returns its
// canonical "ip:port" representation if addr is a public unicast IP and port is 1..65535.
func CanonicalAddrPort(addr netip.Addr, port int) (string, bool) {
	if port < 1 || port > 65535 {
		return "", false
	}
	addr = addr.Unmap()
	if !IsPublicUnicast(addr) {
		return "", false
	}
	return netip.AddrPortFrom(addr, uint16(port)).String(), true
}

// ParseCanonicalPeer parses ip and delegates to CanonicalAddrPort.
func ParseCanonicalPeer(ip string, port int) (string, bool) {
	addr, err := netip.ParseAddr(ip)
	if err != nil {
		return "", false
	}
	return CanonicalAddrPort(addr, port)
}

// DialPublic resolves address, filters out non-public-unicast IPs, and dials
// the validated IP directly to prevent DNS-rebinding attacks.
func DialPublic(ctx context.Context, network, address string) (net.Conn, error) {
	switch network {
	case "tcp", "tcp4", "tcp6":
	default:
		return nil, fmt.Errorf("unsupported network %q", network)
	}
	host, portStr, err := net.SplitHostPort(address)
	if err != nil {
		return nil, fmt.Errorf("invalid address %q: %w", address, err)
	}
	port, err := strconv.Atoi(portStr)
	if err != nil || port < 1 || port > 65535 {
		return nil, fmt.Errorf("invalid port %q", portStr)
	}

	ips, err := net.DefaultResolver.LookupNetIP(ctx, "ip", host)
	if err != nil {
		return nil, fmt.Errorf("resolve %q: %w", host, err)
	}

	var public []netip.Addr
	for _, ip := range ips {
		ip = ip.Unmap()
		if IsPublicUnicast(ip) {
			public = append(public, ip)
			if len(public) == maxDialPublicIPs {
				break
			}
		}
	}
	if len(public) == 0 {
		return nil, fmt.Errorf("no public unicast address for %q", host)
	}

	dialer := &net.Dialer{}
	var errs []error
	for _, ip := range public {
		if ctx.Err() != nil {
			errs = append(errs, ctx.Err())
			break
		}
		attemptTimeout := maxPerIPDialTimeout
		if deadline, ok := ctx.Deadline(); ok {
			remaining := time.Until(deadline)
			if remaining <= 0 {
				errs = append(errs, context.DeadlineExceeded)
				break
			}
			attemptTimeout = min(attemptTimeout, remaining)
		}
		attemptCtx, cancelAttempt := context.WithTimeout(ctx, attemptTimeout)
		target := netip.AddrPortFrom(ip, uint16(port)).String()
		conn, dialErr := dialer.DialContext(attemptCtx, network, target)
		cancelAttempt()
		if dialErr == nil {
			return conn, nil
		}
		errs = append(errs, dialErr)
	}
	return nil, errors.Join(errs...)
}
