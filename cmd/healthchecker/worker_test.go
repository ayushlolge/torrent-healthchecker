package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha1"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"sync/atomic"
	"testing"
	"time"
)

func TestWorkerRoutesConcurrentRepliesAndEnforcesOneTrial(t *testing.T) {
	inputR, inputW := io.Pipe()
	outputR, outputW := io.Pipe()
	done := make(chan error, 1)
	var active, peak atomic.Int32
	check := func(ctx context.Context, _ inspectInput) (*inspection, error) {
		n := active.Add(1)
		for old := peak.Load(); n > old; old = peak.Load() {
			if peak.CompareAndSwap(old, n) {
				break
			}
		}
		defer active.Add(-1)
		select {
		case <-time.After(20 * time.Millisecond):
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
			return v
		case <-time.After(time.Second):
			t.Fatal("worker did not respond")
			return nil
		}
	}
	for i := 1; i <= 5; i++ {
		encoder.Encode(workerRequest{ID: i, Action: "sample", Magnet: "fixture"})
	}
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
