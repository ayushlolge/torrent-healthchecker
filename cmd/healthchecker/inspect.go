package main

import (
	"context"
	"encoding/hex"
	"errors"
	"fmt"
	"github.com/anacrolix/torrent/metainfo"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/discovery"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/magnet"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/peercheck"
	"os"
	"path/filepath"
	"strings"
	"time"
)

var errDiscovery = errors.New("DHT lookup")
var errPrivateTorrent = errors.New("private torrent excluded")

type inspectInput struct {
	Magnet                         string        `json:"magnet"`
	Torrent                        string        `json:"torrent"`
	Timeout                        time.Duration `json:"-"`
	MaxPeers                       int           `json:"-"`
	Check, JSON, Session, Identify bool
}
type inspection struct {
	parsed         magnet.Magnet
	meta           peercheck.Metadata
	size           int64
	pieces         int
	seed           string
	sample         peercheck.Report
	result         discovery.Result
	routingNodes   *int
	metadataSource string
	metadataName   string
	files          []metadataFile
	fileCount      int
}

type metadataFile struct {
	Path   string `json:"path"`
	Length int64  `json:"length"`
}

func describeFiles(info metainfo.Info) ([]metadataFile, int) {
	if len(info.Files) == 0 {
		return []metadataFile{{info.BestName(), info.TotalLength()}}, 1
	}
	files := make([]metadataFile, 0, min(len(info.Files), 20))
	for _, file := range info.Files[:min(len(info.Files), 20)] {
		files = append(files, metadataFile{strings.Join(file.BestPath(), "/"), file.Length})
	}
	return files, len(info.Files)
}

func (s *inspection) report() map[string]any {
	report := map[string]any{"hash": hex.EncodeToString(s.parsed.InfoHash[:]), "size": s.size, "pieces": s.pieces, "sample": s.sample, "nodes_contacted": s.result.NodesContacted, "discovery_timed_out": s.result.TimedOut, "endpoints": len(s.result.Peers)}
	report["dht_responses"] = s.result.DHTResponses
	report["traversal_complete"] = s.result.TraversalComplete
	report["peer_limit_reached"] = s.result.PeerLimitReached
	if s.routingNodes != nil {
		report["routing_nodes"] = *s.routingNodes
	}
	report["piece_length"] = s.meta.PieceLength
	report["metadata_source"] = s.metadataSource
	report["metadata_name"] = s.metadataName
	report["files"] = s.files
	report["file_count"] = s.fileCount
	report["eligible_trial_pieces"] = nil
	if s.meta.Valid() {
		report["eligible_trial_pieces"] = s.meta.EligiblePieces()
	}
	return report
}
func (s *inspection) verify(ctx context.Context) peercheck.Trial {
	return s.sample.VerifyWithWebSeed(ctx, s.parsed.InfoHash, s.meta, s.seed)
}

func (s *inspection) applyTorrent(mi *metainfo.MetaInfo, info metainfo.Info) {
	s.metadataName = info.BestName()
	s.files, s.fileCount = describeFiles(info)
	s.meta = peercheck.Metadata{Total: info.TotalLength(), PieceLength: info.PieceLength, Hashes: info.Pieces}
	s.pieces, s.size = len(info.Pieces)/20, info.TotalLength()
	if len(info.Files) == 0 {
		s.seed = peercheck.SingleFileSeed(append(mi.UrlList, s.parsed.WebSeeds...), info.BestName())
	}
	s.parsed.InfoHash = mi.HashInfoBytes()
	if s.parsed.DisplayName == "" {
		s.parsed.DisplayName = info.BestName()
	}
	s.metadataSource = "torrent file"
	s.sample = s.sample.WithPieceCount(s.pieces)
}

func (s *inspection) attachTorrent(path string) error {
	mi, info, err := loadPublicTorrent(path, &s.parsed.InfoHash)
	if err == nil {
		s.applyTorrent(mi, info)
	}
	return err
}
func inspect(ctx context.Context, input inspectInput, lookup func(context.Context, [20]byte, discovery.Options) (discovery.Result, error)) (*inspection, error) {
	return inspectWithMetadata(ctx, input, lookup, peercheck.FetchInfoStreamChecked)
}

func inspectWithMetadata(ctx context.Context, input inspectInput, lookup func(context.Context, [20]byte, discovery.Options) (discovery.Result, error), fetch func(context.Context, [20]byte, <-chan discovery.Peer) peercheck.InfoResult) (*inspection, error) {
	if input.Magnet == "" && input.Torrent == "" {
		return nil, fmt.Errorf("missing magnet or torrent")
	}
	var parsed magnet.Magnet
	if input.Magnet != "" {
		m, err := magnet.Parse(input.Magnet)
		if err != nil {
			return nil, fmt.Errorf("parse magnet: %w", err)
		}
		parsed = m
	}

	state := &inspection{parsed: parsed, metadataSource: "unknown"}
	expected := (*[20]byte)(nil)
	if input.Magnet != "" {
		expected = &parsed.InfoHash
	}
	metadataPath := input.Torrent
	fromCache := false
	if metadataPath == "" && input.Magnet != "" && !input.Identify && (input.Session || input.Check || input.JSON) {
		if executable, err := os.Executable(); err == nil {
			cached := filepath.Join(filepath.Dir(executable), ".metadata-cache", fmt.Sprintf("%x.torrent", parsed.InfoHash))
			if stat, err := os.Stat(cached); err == nil && stat.Mode().IsRegular() && stat.Size() <= 2<<20 {
				metadataPath = cached
				fromCache = true
			}
		}
	}
	if metadataPath != "" {
		mi, info, err := loadPublicTorrent(metadataPath, expected)
		if err != nil && (!fromCache || errors.Is(err, errPrivateTorrent)) {
			return nil, err
		}
		if err == nil {
			state.applyTorrent(mi, info)
			if fromCache {
				state.metadataSource = "cache"
			}
			input.Torrent = metadataPath
		}
	}
	parsed = state.parsed
	meta, size, pieces, seed := state.meta, state.size, state.pieces, state.seed
	if input.Identify {
		return state, nil
	}
	options := discovery.Options{Timeout: input.Timeout, MaxPeers: input.MaxPeers}
	var incoming chan discovery.Peer
	var sampled chan peercheck.Report
	var metadataIncoming chan discovery.Peer
	var metadataFetched chan peercheck.InfoResult
	var stopMetadata context.CancelFunc
	// Magnets needing metadata keep the metadata-then-bitfield path, since the
	// piece count is required to validate bitfields correctly.
	if pieces > 0 || (!input.Session && (input.Check || input.JSON)) {
		incoming = make(chan discovery.Peer, 256)
		sampled = make(chan peercheck.Report, 1)
		go func() { sampled <- peercheck.SampleStream(ctx, parsed.InfoHash, incoming, pieces) }()
	}
	if input.Session && input.Torrent == "" {
		metadataIncoming = make(chan discovery.Peer, 256)
		metadataFetched = make(chan peercheck.InfoResult, 1)
		var metadataCtx context.Context
		metadataCtx, stopMetadata = context.WithCancel(ctx)
		defer stopMetadata()
		go func() { metadataFetched <- fetch(metadataCtx, parsed.InfoHash, metadataIncoming) }()
	}
	if incoming != nil || metadataIncoming != nil {
		options.OnPeer = func(p discovery.Peer) {
			if incoming != nil {
				incoming <- p
			}
			if metadataIncoming != nil {
				metadataIncoming <- p
			}
		}
	}
	result, err := lookup(ctx, parsed.InfoHash, options)
	if incoming != nil {
		close(incoming)
	}
	if metadataIncoming != nil {
		close(metadataIncoming)
	}
	if err != nil && (!input.Session || seed == "" || ctx.Err() != nil) {
		if sampled != nil {
			<-sampled
		}
		if metadataFetched != nil {
			stopMetadata()
			<-metadataFetched
		}
		return nil, fmt.Errorf("%w: %w", errDiscovery, err)
	}

	if input.Session && input.Torrent == "" {
		result := <-metadataFetched
		if result.Err != nil {
			return nil, result.Err
		}
		raw := result.Bytes
		info, validationErr := peercheck.PublicInfo(raw)
		if raw != nil && validationErr == nil {
			candidate := peercheck.Metadata{Total: info.TotalLength(), PieceLength: info.PieceLength, Hashes: info.Pieces}
			if candidate.Valid() {
				state.metadataSource = "peer"
				state.metadataName = info.BestName()
				state.files, state.fileCount = describeFiles(info)
				if len(info.Files) == 0 {
					seed = peercheck.SingleFileSeed(parsed.WebSeeds, info.BestName())
				}
				meta = candidate
				pieces = len(meta.Hashes) / 20
				size = meta.Total
			}
		}
	}
	var sample peercheck.Report
	if sampled != nil {
		sample = <-sampled
	} else if input.Check || pieces > 0 || input.JSON || input.Session {
		count := pieces
		if input.Session && pieces == 0 {
			count = peercheck.PendingPieceCount
		}
		sample = peercheck.Sample(ctx, parsed.InfoHash, result.Peers, count)
	}
	state.meta, state.size, state.pieces, state.seed = meta, size, pieces, seed
	state.sample, state.result = sample, result
	return state, nil
}

func loadPublicTorrent(path string, expected *[20]byte) (*metainfo.MetaInfo, metainfo.Info, error) {
	mi, err := metainfo.LoadFromFile(path)
	if err != nil || expected != nil && mi.HashInfoBytes() != *expected {
		return nil, metainfo.Info{}, fmt.Errorf("Cannot read matching torrent metadata")
	}
	info, err := peercheck.PublicInfo(mi.InfoBytes)
	if info.Private != nil && *info.Private {
		return nil, metainfo.Info{}, errPrivateTorrent
	}
	candidate := peercheck.Metadata{Total: info.TotalLength(), PieceLength: info.PieceLength, Hashes: info.Pieces}
	if err != nil || !candidate.Valid() {
		return nil, metainfo.Info{}, fmt.Errorf("Expected valid public v1 torrent metadata with at most 8 million pieces")
	}
	return mi, info, nil
}
