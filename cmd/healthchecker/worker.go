package main

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"sync"

	"github.com/torrent-healthchecker/torrent-healthchecker/internal/cacheutil"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/discovery"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/peercheck"
)

var (
	loadPublicTorrentFn = loadPublicTorrent
	verifyInspection    = func(s *inspection, ctx context.Context) peercheck.Trial {
		return s.verify(ctx)
	}
)

type workerRequest struct {
	V       int    `json:"v,omitempty"`
	ID      int    `json:"id"`
	Action  string `json:"action"`
	Sample  int    `json:"sample"`
	Magnet  string `json:"magnet"`
	Torrent string `json:"torrent"`
}

type workerSample struct {
	ctx         context.Context
	cancel      context.CancelFunc
	state       *inspection
	used        bool
	loadingMeta bool
}

// runWorker retains only a routing table and the current comparison's samples.
// stdin EOF cancels outstanding checks and releases all sockets.
func runWorker(parent context.Context, in io.Reader, out io.Writer) error {
	cachePath, _ := cacheutil.DHTNodesPath()
	session := discovery.NewSessionWithCache(cachePath)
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
	activeTrials := 0
	slots := make(chan struct{}, 3)
	encoder := json.NewEncoder(out)
	send := func(id int, key string, value any) {
		writeMu.Lock()
		defer writeMu.Unlock()
		if encoder.Encode(map[string]any{"v": 1, "id": id, key: value}) != nil {
			cancel()
		}
	}
	scanner := bufio.NewScanner(in)
	scanner.Buffer(make([]byte, 4096), 64<<10)
	for scanner.Scan() {
		var req workerRequest
		if err := json.Unmarshal(scanner.Bytes(), &req); err != nil {
			req.ID = 0
			send(req.ID, "error", "Invalid worker request")
			continue
		}
		if req.V != 0 && req.V != 1 {
			send(req.ID, "error", fmt.Sprintf("Unsupported protocol version %d", req.V))
			continue
		}
		if req.ID <= 0 {
			send(req.ID, "error", "Invalid worker request")
			continue
		}
		if req.Action == "identify" {
			state, err := inspect(ctx, inspectInput{Magnet: req.Magnet, Torrent: req.Torrent, Identify: true}, nil)
			if err != nil {
				send(req.ID, "error", err.Error())
				continue
			}
			send(req.ID, "hash", fmt.Sprintf("%x", state.parsed.InfoHash[:]))
			continue
		}
		mu.Lock()
		switch req.Action {
		case "sample":
			if jobs[req.ID] != nil {
				mu.Unlock()
				send(req.ID, "error", "Duplicate sample ID")
				continue
			}
			if len(jobs) >= 5 {
				mu.Unlock()
				send(req.ID, "error", "Comparison already has five samples")
				continue
			}
			if len(jobs) == 0 && activeTrials == 0 {
				trials = 0
			}
			reqID, reqMagnet, reqTorrent := req.ID, req.Magnet, req.Torrent
			jobCtx, jobCancel := context.WithCancel(ctx)
			job := &workerSample{ctx: jobCtx, cancel: jobCancel}
			jobs[reqID] = job
			workers.Add(1)
			go func() {
				defer workers.Done()
				select {
				case slots <- struct{}{}:
				case <-jobCtx.Done():
					send(reqID, "error", "Sample cancelled")
					return
				}
				defer func() { <-slots }()
				state, err := check(jobCtx, inspectInput{Magnet: reqMagnet, Torrent: reqTorrent, Session: true, JSON: true})
				var report map[string]any
				mu.Lock()
				if err != nil {
					if jobs[reqID] == job {
						delete(jobs, reqID)
					}
					job.cancel()
				} else {
					report = state.report()
					if jobs[reqID] == job {
						job.state = state
					}
				}
				mu.Unlock()
				if err != nil {
					send(reqID, "error", err.Error())
					return
				}
				send(reqID, "report", report)
			}()
		case "metadata":
			job := jobs[req.Sample]
			if job == nil || job.state == nil || job.used || job.ctx.Err() != nil || job.loadingMeta {
				mu.Unlock()
				send(req.ID, "error", "Sample unavailable for metadata")
				continue
			}
			job.loadingMeta = true
			expected := job.state.parsed.InfoHash
			reqID, sampleID, torrentPath, jobCtx := req.ID, req.Sample, req.Torrent, job.ctx
			workers.Add(1)
			mu.Unlock()
			go func() {
				defer workers.Done()
				releaseLoading := func() {
					mu.Lock()
					job.loadingMeta = false
					mu.Unlock()
				}
				select {
				case slots <- struct{}{}:
				case <-jobCtx.Done():
					releaseLoading()
					send(reqID, "error", "Sample unavailable for metadata")
					return
				}
				defer func() { <-slots }()
				mi, info, err := loadPublicTorrentFn(torrentPath, &expected)
				if err != nil {
					releaseLoading()
					send(reqID, "error", err.Error())
					return
				}
				mu.Lock()
				job.loadingMeta = false
				current := jobs[sampleID]
				if current != job || job.state == nil || job.used || job.ctx.Err() != nil {
					mu.Unlock()
					send(reqID, "error", "Sample unavailable for metadata")
					return
				}
				job.state.applyTorrent(mi, info)
				report := job.state.report()
				mu.Unlock()
				send(reqID, "report", report)
			}()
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
			activeTrials++
			reqID, jobState, jobCtx := req.ID, job.state, job.ctx
			workers.Add(1)
			go func() {
				defer workers.Done()
				decremented := false
				releaseTrial := func() {
					mu.Lock()
					if !decremented {
						decremented = true
						activeTrials--
					}
					mu.Unlock()
				}
				defer releaseTrial()
				trial := verifyInspection(jobState, jobCtx)
				releaseTrial()
				send(reqID, "trial", trial)
			}()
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
