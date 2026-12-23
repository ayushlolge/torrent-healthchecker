package peercheck

import (
	"bytes"
	"context"
	"crypto/rand"
	"github.com/anacrolix/torrent/metainfo"
	"net"
	"os"
	"testing"
	"time"
)

// The live smoke test supplies a locally authored torrent and an ephemeral loopback port.
// This entry point is compiled only for tests.
func TestInstalledClientSeed(t *testing.T) {
	path := os.Getenv("HEALTHCHECK_FIXTURE_TORRENT")
	if path == "" {
		t.Skip("requires live_smoke.py")
	}
	mi, err := metainfo.LoadFromFile(path)
	if err != nil {
		t.Fatal(err)
	}
	info, err := mi.UnmarshalInfo()
	if err != nil {
		t.Fatal(err)
	}
	addr := net.JoinHostPort("127.0.0.1", os.Getenv("HEALTHCHECK_FIXTURE_PORT"))
	c, err := net.DialTimeout("tcp", addr, 3*time.Second)
	if err != nil {
		t.Fatal(err)
	}
	c.SetDeadline(time.Now().Add(5 * time.Second))
	if raw := readInfo(c, mi.HashInfoBytes()); !bytes.Equal(raw, mi.InfoBytes) {
		c.Close()
		t.Fatal("installed client did not deliver matching metadata")
	}
	c.Close()
	c, err = net.DialTimeout("tcp", addr, 3*time.Second)
	if err != nil {
		t.Fatal(err)
	}
	c.SetDeadline(time.Now().Add(5 * time.Second))
	var id [20]byte
	rand.Read(id[:])
	active, bits := exchange(c, mi.HashInfoBytes(), id, len(info.Pieces)/20)
	c.Close()
	if !active || bits == nil {
		t.Fatal("fixture seeder did not provide a piece map")
	}
	var r Report
	r.observe(nil, active, source{addr, bits}, len(info.Pieces)/20)
	dialer := &net.Dialer{Timeout: 3 * time.Second}
	trial := r.verify(context.Background(), mi.HashInfoBytes(), Metadata{info.TotalLength(), info.PieceLength, info.Pieces}, func(ctx context.Context, address string) (net.Conn, error) {
		return dialer.DialContext(ctx, "tcp", address)
	})
	t.Logf("%s; %d requested bytes; %d received bytes; %d ms; %s", trial.Status, trial.Requested, trial.Received, trial.Milliseconds, trial.Detail)
	if trial.Status != "piece verified" {
		t.Fail()
	}
	if trial.Requested <= 0 || trial.Requested > maxPiece || trial.Received != trial.Requested {
		t.Fatal("invalid complete-piece byte accounting", trial)
	}
}
