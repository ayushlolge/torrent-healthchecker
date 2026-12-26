package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha1"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/anacrolix/torrent/metainfo"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/peercheck"
)

func TestWorkerRoutesConcurrentRepliesAndEnforcesOneTrial(t *testing.T) {
	inputR, inputW := io.Pipe()
	outputR, outputW := io.Pipe()
	done := make(chan error, 1)
	var active, peak atomic.Int32
	entered := make(chan struct{}, 5)
	release := make(chan struct{})
	check := func(ctx context.Context, _ inspectInput) (*inspection, error) {
		n := active.Add(1)
		for old := peak.Load(); n > old; old = peak.Load() {
			if peak.CompareAndSwap(old, n) {
				break
			}
		}
		defer active.Add(-1)
		entered <- struct{}{}
		select {
		case <-release:
		case <-ctx.Done():
			return nil, ctx.Err()
		}
		return &inspection{}, nil
	}
	go func() { done <- serveWorker(context.Background(), inputR, outputW, check); outputW.Close() }()
	encoder := json.NewEncoder(inputW)
	responses := make(chan map[string]any, 10)
	go func() {
		scanner := bufio.NewScanner(outputR)
		for scanner.Scan() {
			var v map[string]any
			json.Unmarshal(scanner.Bytes(), &v)
			responses <- v
		}
		close(responses)
	}()
	read := func() map[string]any {
		select {
		case v := <-responses:
			if v["v"] != float64(1) {
				t.Fatalf("expected protocol v=1, got %v", v)
			}
			return v
		case <-time.After(time.Second):
			t.Fatal("worker did not respond")
			return nil
		}
	}
	for i := 1; i <= 5; i++ {
		encoder.Encode(workerRequest{ID: i, Action: "sample", Magnet: "fixture"})
	}
	for range 3 {
		select {
		case <-entered:
		case <-time.After(time.Second):
			t.Fatal("expected 3 concurrent samples to enter check")
		}
	}
	if active.Load() != 3 {
		t.Fatalf("expected 3 active samples at barrier, got %d", active.Load())
	}
	select {
	case <-entered:
		t.Fatal("fourth sample entered before slot released")
	default:
	}
	close(release)
	seen := make(map[int]bool)
	for range 5 {
		v := read()
		if v["error"] != nil {
			t.Fatal(v)
		}
		seen[int(v["id"].(float64))] = true
	}
	if len(seen) != 5 || peak.Load() != 3 {
		t.Fatal(seen, peak.Load())
	}
	encoder.Encode(workerRequest{ID: 6, Action: "verify", Sample: 1})
	if v := read(); v["trial"] == nil {
		t.Fatal(v)
	}
	encoder.Encode(workerRequest{ID: 7, Action: "verify", Sample: 1})
	if v := read(); v["error"] == nil {
		t.Fatal("repeated trial accepted", v)
	}
	encoder.Encode(workerRequest{ID: 8, Action: "drop", Sample: 1})
	read()
	encoder.Encode(workerRequest{ID: 9, Action: "verify", Sample: 2})
	if v := read(); v["trial"] == nil {
		t.Fatal("runner-up trial rejected", v)
	}
	encoder.Encode(workerRequest{ID: 10, Action: "verify", Sample: 3})
	if v := read(); v["error"] != "Comparison already used its two verification attempts" {
		t.Fatal("third trial accepted", v)
	}
	for i := 2; i <= 5; i++ {
		encoder.Encode(workerRequest{ID: 10 + i, Action: "drop", Sample: i})
		read()
	}
	encoder.Encode(workerRequest{ID: 16, Action: "sample", Magnet: "next comparison"})
	if v := read(); v["report"] == nil {
		t.Fatal(v)
	}
	encoder.Encode(workerRequest{ID: 17, Action: "verify", Sample: 16})
	if v := read(); v["trial"] == nil {
		t.Fatal("new comparison did not regain its trial budget", v)
	}
	inputW.Close()
	select {
	case err := <-done:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(time.Second):
		t.Fatal("worker did not exit")
	}
	outputR.Close()
}

func TestWorkerEOFStopsPendingSample(t *testing.T) {
	reader, writer := io.Pipe()
	var output bytes.Buffer
	started := make(chan struct{})
	done := make(chan error, 1)
	go func() {
		done <- serveWorker(context.Background(), reader, &output, func(ctx context.Context, _ inspectInput) (*inspection, error) {
			close(started)
			<-ctx.Done()
			return nil, ctx.Err()
		})
	}()
	json.NewEncoder(writer).Encode(workerRequest{ID: 1, Action: "sample", Magnet: "fixture"})
	select {
	case <-started:
	case <-time.After(time.Second):
		t.Fatal("sample did not start")
	}
	writer.Close()
	select {
	case err := <-done:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(time.Second):
		t.Fatal("EOF left an active sample")
	}
}

func TestWorkerAttachesLateMetadataToOriginalSample(t *testing.T) {
	raw := []byte("d6:lengthi4e4:name4:test12:piece lengthi4e6:pieces20:12345678901234567890e")
	path := filepath.Join(t.TempDir(), "duplicate.torrent")
	if err := os.WriteFile(path, append(append([]byte("d4:info"), raw...), 'e'), 0600); err != nil {
		t.Fatal(err)
	}
	in, requests := io.Pipe()
	replies, out := io.Pipe()
	var discoveries atomic.Int32
	done := make(chan error, 1)
	go func() {
		done <- serveWorker(context.Background(), in, out, func(context.Context, inspectInput) (*inspection, error) {
			discoveries.Add(1)
			state := new(inspection)
			state.parsed.InfoHash = sha1.Sum(raw)
			return state, nil
		})
		out.Close()
	}()
	defer requests.Close()
	defer replies.Close()
	writer, reader := json.NewEncoder(requests), json.NewDecoder(replies)
	for index, req := range []workerRequest{{ID: 1, Action: "sample"}, {ID: 2, Action: "metadata", Sample: 1, Torrent: path}} {
		if err := writer.Encode(req); err != nil {
			t.Fatal(err)
		}
		var response struct{ Report struct{ Pieces int } }
		if err := reader.Decode(&response); err != nil || response.Report.Pieces != index {
			t.Fatal(err, response)
		}
	}
	requests.Close()
	if err := <-done; err != nil || discoveries.Load() != 1 {
		t.Fatal(err, discoveries.Load())
	}
}

func runWorkerSession(t *testing.T, lines []string, check func(context.Context, inspectInput) (*inspection, error)) []map[string]any {
	t.Helper()
	var out bytes.Buffer
	in := strings.NewReader(strings.Join(lines, "\n") + "\n")
	if err := serveWorker(context.Background(), in, &out, check); err != nil {
		t.Fatal(err)
	}
	var replies []map[string]any
	scanner := bufio.NewScanner(&out)
	for scanner.Scan() {
		var v map[string]any
		if err := json.Unmarshal(scanner.Bytes(), &v); err != nil {
			t.Fatal(err)
		}
		replies = append(replies, v)
	}
	return replies
}

func TestWorkerIdentifyReturnsVersionAndHashWithoutNetwork(t *testing.T) {
	raw := []byte("d6:lengthi4e4:name4:test12:piece lengthi4e6:pieces20:12345678901234567890e")
	wantHash := fmt.Sprintf("%x", sha1.Sum(raw))
	torrentPath := filepath.Join(t.TempDir(), "sample.torrent")
	if err := os.WriteFile(torrentPath, append(append([]byte("d4:info"), raw...), 'e'), 0o600); err != nil {
		t.Fatal(err)
	}
	torrentReq, _ := json.Marshal(map[string]any{"v": 1, "id": 2, "action": "identify", "torrent": torrentPath})
	replies := runWorkerSession(t, []string{
		`{"v":1,"id":1,"action":"identify","magnet":"magnet:?xt=urn:btih:` + wantHash + `"}`,
		string(torrentReq),
		`{"v":1,"id":3,"action":"identify","magnet":"not-a-magnet"}`,
	}, func(context.Context, inspectInput) (*inspection, error) {
		t.Fatal("identify must not invoke network discovery")
		return nil, nil
	})
	if len(replies) != 3 {
		t.Fatalf("expected 3 replies, got %d: %#v", len(replies), replies)
	}
	for i := 0; i < 2; i++ {
		if replies[i]["v"] != float64(1) || replies[i]["hash"] != wantHash {
			t.Fatalf("unexpected identify reply %d: %#v", i, replies[i])
		}
	}
	if replies[2]["v"] != float64(1) || replies[2]["error"] == nil {
		t.Fatalf("expected error for invalid magnet, got %#v", replies[2])
	}
}

func TestWorkerDuplicateSampleIDError(t *testing.T) {
	inputR, inputW := io.Pipe()
	outputR, outputW := io.Pipe()
	done := make(chan error, 1)
	go func() {
		done <- serveWorker(context.Background(), inputR, outputW, func(context.Context, inspectInput) (*inspection, error) {
			return &inspection{}, nil
		})
		outputW.Close()
	}()
	enc := json.NewEncoder(inputW)
	dec := json.NewDecoder(outputR)
	if err := enc.Encode(map[string]any{"v": 1, "id": 1, "action": "sample", "magnet": "fixture"}); err != nil {
		t.Fatal(err)
	}
	var first map[string]any
	if err := dec.Decode(&first); err != nil {
		t.Fatal(err)
	}
	if err := enc.Encode(map[string]any{"v": 1, "id": 1, "action": "sample", "magnet": "fixture"}); err != nil {
		t.Fatal(err)
	}
	var second map[string]any
	if err := dec.Decode(&second); err != nil {
		t.Fatal(err)
	}
	inputW.Close()
	<-done
	outputR.Close()
	if second["v"] != float64(1) || second["error"] != "Duplicate sample ID" {
		t.Fatalf("expected Duplicate sample ID, got %#v", second)
	}
}

func TestWorkerMalformedJSONEchoesZeroID(t *testing.T) {
	replies := runWorkerSession(t, []string{
		`{"id": 42, "action": 123}`,
	}, func(context.Context, inspectInput) (*inspection, error) {
		return &inspection{}, nil
	})
	if len(replies) != 1 {
		t.Fatalf("expected 1 reply, got %#v", replies)
	}
	if replies[0]["v"] != float64(1) || replies[0]["id"] != float64(0) || replies[0]["error"] == nil {
		t.Fatalf("expected v=1, id=0, error; got %#v", replies[0])
	}
}

func TestWorkerRejectsUnsupportedVersion(t *testing.T) {
	replies := runWorkerSession(t, []string{
		`{"v": 99, "id": 7, "action": "identify", "magnet": "magnet:?xt=urn:btih:0123456789012345678901234567890123456789"}`,
	}, func(context.Context, inspectInput) (*inspection, error) {
		t.Fatal("unsupported version must not run check")
		return nil, nil
	})
	if len(replies) != 1 {
		t.Fatalf("expected 1 reply, got %#v", replies)
	}
	if replies[0]["v"] != float64(1) || replies[0]["id"] != float64(7) || replies[0]["error"] == nil {
		t.Fatalf("expected v=1, id=7, error; got %#v", replies[0])
	}
}

func TestWorkerDoesNotResetTrialsWhileVerifyActiveAfterDrop(t *testing.T) {
	origVerify := verifyInspection
	t.Cleanup(func() { verifyInspection = origVerify })

	verifyEntered := make(chan struct{}, 2)
	verifyRelease := make(chan struct{})
	var firstVerify atomic.Bool
	firstVerify.Store(true)
	verifyInspection = func(_ *inspection, _ context.Context) peercheck.Trial {
		if firstVerify.Swap(false) {
			verifyEntered <- struct{}{}
			<-verifyRelease
		}
		return peercheck.Trial{Status: "inconclusive"}
	}

	inputR, inputW := io.Pipe()
	outputR, outputW := io.Pipe()
	done := make(chan error, 1)
	go func() {
		done <- serveWorker(context.Background(), inputR, outputW, func(context.Context, inspectInput) (*inspection, error) {
			return &inspection{}, nil
		})
		outputW.Close()
	}()
	enc := json.NewEncoder(inputW)
	replies := make(chan map[string]any, 16)
	go func() {
		sc := bufio.NewScanner(outputR)
		for sc.Scan() {
			var v map[string]any
			_ = json.Unmarshal(sc.Bytes(), &v)
			replies <- v
		}
		close(replies)
	}()
	read := func() map[string]any {
		t.Helper()
		select {
		case v := <-replies:
			return v
		case <-time.After(time.Second):
			t.Fatal("timed out waiting for worker reply")
			return nil
		}
	}

	enc.Encode(workerRequest{ID: 1, Action: "sample", Magnet: "a"})
	enc.Encode(workerRequest{ID: 2, Action: "sample", Magnet: "b"})
	read()
	read()

	enc.Encode(workerRequest{ID: 3, Action: "verify", Sample: 1})
	select {
	case <-verifyEntered:
	case <-time.After(time.Second):
		t.Fatal("verify #1 did not start")
	}

	enc.Encode(workerRequest{ID: 4, Action: "drop", Sample: 1})
	read()
	enc.Encode(workerRequest{ID: 5, Action: "drop", Sample: 2})
	read()

	// New comparison starts while verify #1 is still in flight: trials must remain 1!
	enc.Encode(workerRequest{ID: 6, Action: "sample", Magnet: "c"})
	read()
	enc.Encode(workerRequest{ID: 7, Action: "sample", Magnet: "d"})
	read()

	close(verifyRelease)
	if v := read(); v["id"] != float64(3) || v["trial"] == nil {
		t.Fatalf("expected trial #1 reply, got %#v", v)
	}

	enc.Encode(workerRequest{ID: 8, Action: "verify", Sample: 6})
	if v := read(); v["id"] != float64(8) || v["trial"] == nil {
		t.Fatalf("expected trial #2 reply, got %#v", v)
	}

	enc.Encode(workerRequest{ID: 9, Action: "verify", Sample: 7})
	if v := read(); v["id"] != float64(9) || v["error"] != "Comparison already used its two verification attempts" {
		t.Fatalf("trials was reset while verify was active! got %#v", v)
	}

	inputW.Close()
	<-done
	outputR.Close()
}

func TestWorkerAttachTorrentDoesNotBlockConcurrentDrop(t *testing.T) {
	origLoad := loadPublicTorrentFn
	t.Cleanup(func() { loadPublicTorrentFn = origLoad })

	loadEntered := make(chan struct{})
	loadRelease := make(chan struct{})
	loadPublicTorrentFn = func(path string, expected *[20]byte) (*metainfo.MetaInfo, metainfo.Info, error) {
		close(loadEntered)
		<-loadRelease
		return &metainfo.MetaInfo{}, metainfo.Info{}, nil
	}

	inputR, inputW := io.Pipe()
	outputR, outputW := io.Pipe()
	done := make(chan error, 1)
	go func() {
		done <- serveWorker(context.Background(), inputR, outputW, func(context.Context, inspectInput) (*inspection, error) {
			return &inspection{}, nil
		})
		outputW.Close()
	}()
	enc := json.NewEncoder(inputW)
	replies := make(chan map[string]any, 10)
	go func() {
		sc := bufio.NewScanner(outputR)
		for sc.Scan() {
			var v map[string]any
			_ = json.Unmarshal(sc.Bytes(), &v)
			replies <- v
		}
		close(replies)
	}()
	read := func() map[string]any {
		t.Helper()
		select {
		case v := <-replies:
			return v
		case <-time.After(500 * time.Millisecond):
			close(loadRelease)
			t.Fatal("worker blocked on concurrent drop while loading metadata")
			return nil
		}
	}

	enc.Encode(workerRequest{ID: 1, Action: "sample", Magnet: "a"})
	read()

	enc.Encode(workerRequest{ID: 2, Action: "metadata", Sample: 1, Torrent: "dummy.torrent"})
	select {
	case <-loadEntered:
	case <-time.After(time.Second):
		t.Fatal("loadPublicTorrentFn was not called")
	}

	dropSent := make(chan error, 1)
	go func() {
		dropSent <- enc.Encode(workerRequest{ID: 3, Action: "drop", Sample: 1})
	}()
	select {
	case err := <-dropSent:
		if err != nil {
			close(loadRelease)
			t.Fatal(err)
		}
	case <-time.After(500 * time.Millisecond):
		close(loadRelease)
		t.Fatal("worker blocked on reading drop while loading metadata")
	}
	dropReply := read()
	if dropReply["id"] != float64(3) || dropReply["dropped"] != true {
		close(loadRelease)
		t.Fatalf("expected dropped reply before metadata finished, got %#v", dropReply)
	}
	close(loadRelease)
	metaReply := read()
	if metaReply["id"] != float64(2) || metaReply["error"] != "Sample unavailable for metadata" {
		t.Fatalf("expected stale metadata to be rejected after drop, got %#v", metaReply)
	}

	inputW.Close()
	<-done
	outputR.Close()
}

func TestWorkerRejectsConcurrentRepeatedMetadataForSameSample(t *testing.T) {
	origLoad := loadPublicTorrentFn
	t.Cleanup(func() { loadPublicTorrentFn = origLoad })

	var calls atomic.Int32
	entered := make(chan struct{})
	release := make(chan struct{})
	loadPublicTorrentFn = func(path string, expected *[20]byte) (*metainfo.MetaInfo, metainfo.Info, error) {
		n := calls.Add(1)
		if n == 1 {
			close(entered)
			<-release
			return nil, metainfo.Info{}, fmt.Errorf("temporary failure")
		}
		return &metainfo.MetaInfo{}, metainfo.Info{}, nil
	}

	inputR, inputW := io.Pipe()
	outputR, outputW := io.Pipe()
	done := make(chan error, 1)
	go func() {
		done <- serveWorker(context.Background(), inputR, outputW, func(context.Context, inspectInput) (*inspection, error) {
			return &inspection{}, nil
		})
		outputW.Close()
	}()
	enc := json.NewEncoder(inputW)
	replies := make(chan map[string]any, 16)
	go func() {
		sc := bufio.NewScanner(outputR)
		for sc.Scan() {
			var v map[string]any
			_ = json.Unmarshal(sc.Bytes(), &v)
			replies <- v
		}
		close(replies)
	}()
	read := func() map[string]any {
		t.Helper()
		select {
		case v := <-replies:
			return v
		case <-time.After(time.Second):
			t.Fatal("timed out waiting for worker reply")
			return nil
		}
	}

	enc.Encode(workerRequest{ID: 1, Action: "sample", Magnet: "a"})
	read()

	enc.Encode(workerRequest{ID: 2, Action: "metadata", Sample: 1, Torrent: "a.torrent"})
	<-entered

	// Repeated metadata calls while #2 is still running must be rejected immediately.
	enc.Encode(workerRequest{ID: 3, Action: "metadata", Sample: 1, Torrent: "a.torrent"})
	enc.Encode(workerRequest{ID: 4, Action: "metadata", Sample: 1, Torrent: "a.torrent"})
	for _, wantID := range []float64{3, 4} {
		r := read()
		if r["id"] != wantID || r["error"] != "Sample unavailable for metadata" {
			t.Fatalf("expected immediate rejection for repeated metadata, got %#v", r)
		}
	}
	if calls.Load() != 1 {
		close(release)
		t.Fatalf("expected only 1 loadPublicTorrentFn call, got %d", calls.Load())
	}

	close(release)
	if r := read(); r["id"] != float64(2) || r["error"] != "temporary failure" {
		t.Fatalf("expected error from first metadata load, got %#v", r)
	}

	// After the first load finishes, a retry is allowed.
	enc.Encode(workerRequest{ID: 5, Action: "metadata", Sample: 1, Torrent: "b.torrent"})
	if r := read(); r["id"] != float64(5) || r["report"] == nil {
		t.Fatalf("expected retry metadata load to succeed, got %#v", r)
	}

	inputW.Close()
	<-done
	outputR.Close()
}
