package main

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"sync"

	"github.com/torrent-healthchecker/torrent-healthchecker/internal/discovery"
)

type workerRequest struct {
	ID      int    `json:"id"`
	Action  string `json:"action"`
	Sample  int    `json:"sample"`
	Magnet  string `json:"magnet"`
	Torrent string `json:"torrent"`
}

type workerSample struct {
	ctx    context.Context
	cancel context.CancelFunc
	state  *inspection
	used   bool
}

// runWorker retains only a routing table and the current comparison's samples.
// stdin EOF cancels outstanding checks and releases all sockets.
func runWorker(parent context.Context, in io.Reader, out io.Writer) error {
	session := discovery.NewSession()
	defer session.Close()
	return serveWorker(parent, in, out, func(ctx context.Context, input inspectInput) (*inspection, error) {
		state, err := inspect(ctx, input, session.Discover)
		if state != nil {
			count := session.NodeCount()
			state.routingNodes = &count
		}
		return state, err
	})
}

func serveWorker(parent context.Context, in io.Reader, out io.Writer, check func(context.Context, inspectInput) (*inspection, error)) error {
	ctx, cancel := context.WithCancel(parent)
	defer cancel()
	var mu, writeMu sync.Mutex
	var workers sync.WaitGroup
	jobs := make(map[int]*workerSample)
	trials := 0
	slots := make(chan struct{}, 3)
	encoder := json.NewEncoder(out)
	send := func(id int, key string, value any) {
		writeMu.Lock()
		defer writeMu.Unlock()
		if encoder.Encode(map[string]any{"id": id, key: value}) != nil {
			cancel()
		}
	}
	scanner := bufio.NewScanner(in)
	scanner.Buffer(make([]byte, 4096), 64<<10)
	for scanner.Scan() {
		var req workerRequest
		if err := json.Unmarshal(scanner.Bytes(), &req); err != nil || req.ID <= 0 {
			send(req.ID, "error", "Invalid worker request")
			continue
		}
		mu.Lock()
		switch req.Action {
		case "sample":
			if jobs[req.ID] != nil || len(jobs) >= 5 {
				mu.Unlock()
				send(req.ID, "error", "Comparison already has five samples")
				continue
			}
			if len(jobs) == 0 {
				trials = 0
			}
			jobCtx, jobCancel := context.WithCancel(ctx)
			job := &workerSample{ctx: jobCtx, cancel: jobCancel}
			jobs[req.ID] = job
			workers.Add(1)
			go func() {
				defer workers.Done()
				select {
				case slots <- struct{}{}:
				case <-jobCtx.Done():
					send(req.ID, "error", "Sample cancelled")
					return
				}
				defer func() { <-slots }()
				state, err := check(jobCtx, inspectInput{Magnet: req.Magnet, Torrent: req.Torrent, Session: true, JSON: true})
				var report map[string]any
				mu.Lock()
				if err != nil {
					if jobs[req.ID] == job {
						delete(jobs, req.ID)
					}
					job.cancel()
				} else {
					report = state.report()
					if jobs[req.ID] == job {
						job.state = state
					}
				}
				mu.Unlock()
				if err != nil {
					send(req.ID, "error", err.Error())
					return
				}
				send(req.ID, "report", report)
			}()
		case "metadata":
			job := jobs[req.Sample]
			if job == nil || job.state == nil || job.used {
				mu.Unlock()
				send(req.ID, "error", "Sample unavailable for metadata")
				continue
			}
			err := job.state.attachTorrent(req.Torrent)
			if err != nil {
				mu.Unlock()
				send(req.ID, "error", err.Error())
				continue
			}
			report := job.state.report()
			mu.Unlock()
			send(req.ID, "report", report)
			continue
		case "verify":
			job := jobs[req.Sample]
			if job == nil || job.state == nil || job.used {
				mu.Unlock()
				send(req.ID, "error", "Sample unavailable or already verified")
				continue
			}
			if trials >= 2 {
				mu.Unlock()
				send(req.ID, "error", "Comparison already used its two verification attempts")
				continue
			}
			job.used = true
			trials++
			workers.Add(1)
			go func() { defer workers.Done(); send(req.ID, "trial", job.state.verify(job.ctx)) }()
		case "drop":
			if job := jobs[req.Sample]; job != nil {
				job.cancel()
				delete(jobs, req.Sample)
			}
			mu.Unlock()
			send(req.ID, "dropped", true)
			continue
		default:
			mu.Unlock()
			send(req.ID, "error", fmt.Sprintf("Unknown action %q", req.Action))
			continue
		}
		mu.Unlock()
	}
	cancel()
	workers.Wait()
	return scanner.Err()
}
