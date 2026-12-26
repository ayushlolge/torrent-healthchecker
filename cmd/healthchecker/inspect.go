package main

import (
	"bytes"
	"context"
	"crypto/sha1"
	"encoding/hex"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"time"

	"github.com/anacrolix/torrent/bencode"
	"github.com/anacrolix/torrent/metainfo"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/bencodeguard"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/cacheutil"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/discovery"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/magnet"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/peercheck"
	"github.com/torrent-healthchecker/torrent-healthchecker/internal/scrape"
)

var errDiscovery = errors.New("DHT lookup")
var errPrivateTorrent = peercheck.ErrPrivateTorrent
var scrapeFn = scrape.Scrape

var (
	defaultInspectTimeout = 12 * time.Second
	defaultDHTTimeout     = 8 * time.Second
	defaultPostDHTTail    = 4 * time.Second
)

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
	seeds          []string
	sample         peercheck.Report
	result         discovery.Result
	scrape         *scrape.Result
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
	if s.scrape != nil {
		report["tracker_scrape"] = s.scrape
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
	return s.sample.VerifyWithWebSeeds(ctx, s.parsed.InfoHash, s.meta, s.seeds)
}

func (s *inspection) applyTorrent(mi *metainfo.MetaInfo, info metainfo.Info) {
	s.metadataName = info.BestName()
	s.files, s.fileCount = describeFiles(info)
	s.meta = peercheck.Metadata{Total: info.TotalLength(), PieceLength: info.PieceLength, Hashes: info.Pieces}
	s.pieces, s.size = len(info.Pieces)/20, info.TotalLength()
	if len(info.Files) == 0 {
		combined := make([]string, 0, len(mi.UrlList)+len(s.parsed.WebSeeds))
		combined = append(combined, mi.UrlList...)
		combined = append(combined, s.parsed.WebSeeds...)
		s.seeds = peercheck.SingleFileSeeds(combined, info.BestName(), 3)
	} else {
		s.seeds = nil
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
		if dir, err := cacheutil.MetadataDir(); err == nil {
			cached := filepath.Join(dir, fmt.Sprintf("%x.torrent", parsed.InfoHash))
			if stat, err := os.Lstat(cached); err == nil && stat.Mode()&os.ModeSymlink == 0 && stat.Mode().IsRegular() && stat.Size() <= 2<<20 {
				metadataPath = cached
				fromCache = true
			}
		}
	}
	var loadedMetaInfo *metainfo.MetaInfo
	if metadataPath != "" {
		mi, info, err := loadPublicTorrent(metadataPath, expected)
		if err != nil && (!fromCache || errors.Is(err, peercheck.ErrPrivateTorrent)) {
			return nil, err
		}
		if err == nil {
			loadedMetaInfo = mi
			state.applyTorrent(mi, info)
			if fromCache {
				state.metadataSource = "cache"
			}
			input.Torrent = metadataPath
		}
	}
	parsed = state.parsed
	meta, size, pieces, seeds := state.meta, state.size, state.pieces, state.seeds
	if input.Identify {
		return state, nil
	}
	trackers := collectTrackers(state.parsed.Trackers, loadedMetaInfo)
	inspectCtx, cancelInspect := context.WithTimeout(ctx, defaultInspectTimeout)
	defer cancelInspect()
	var scrapeDone chan struct{}
	var scrapeResult scrape.Result
	var stopScrape context.CancelFunc
	if len(trackers) == 0 {
		state.scrape = &scrape.Result{Trackers: []scrape.Entry{}}
	} else {
		scrapeDone = make(chan struct{})
		var scrapeCtx context.Context
		scrapeCtx, stopScrape = context.WithCancel(inspectCtx)
		defer func() {
			stopScrape()
			if scrapeDone != nil {
				<-scrapeDone
			}
		}()
		go func() {
			defer close(scrapeDone)
			scrapeResult = scrapeFn(scrapeCtx, parsed.InfoHash, trackers)
		}()
	}
	dhtTimeout := input.Timeout
	if dhtTimeout <= 0 || dhtTimeout > defaultDHTTimeout {
		dhtTimeout = defaultDHTTimeout
	}
	options := discovery.Options{Timeout: dhtTimeout, MaxPeers: input.MaxPeers}
	lookupCtx, cancelLookup := context.WithTimeout(inspectCtx, dhtTimeout)
	defer cancelLookup()
	var incoming chan discovery.Peer
	var sampled chan peercheck.Report
	var stopSample context.CancelFunc
	var metadataIncoming chan discovery.Peer
	var metadataDone chan struct{}
	var metaResult peercheck.InfoResult
	var stopMetadata context.CancelFunc
	var privateRejected atomic.Bool
	// Magnets needing metadata keep the metadata-then-bitfield path, since the
	// piece count is required to validate bitfields correctly.
	if pieces > 0 || (!input.Session && (input.Check || input.JSON)) {
		incoming = make(chan discovery.Peer, 256)
		sampled = make(chan peercheck.Report, 1)
		var sampleCtx context.Context
		sampleCtx, stopSample = context.WithCancel(inspectCtx)
		defer stopSample()
		go func() { sampled <- peercheck.SampleStream(sampleCtx, parsed.InfoHash, incoming, pieces) }()
	}
	if input.Session && input.Torrent == "" {
		metadataIncoming = make(chan discovery.Peer, 256)
		metadataDone = make(chan struct{})
		var metadataCtx context.Context
		metadataCtx, stopMetadata = context.WithCancel(inspectCtx)
		defer stopMetadata()
		go func() {
			defer close(metadataDone)
			res := fetch(metadataCtx, parsed.InfoHash, metadataIncoming)
			metaResult = res
			if errors.Is(res.Err, peercheck.ErrPrivateTorrent) {
				privateRejected.Store(true)
				if stopScrape != nil {
					stopScrape()
				}
				cancelLookup()
			}
		}()
	}
	if incoming != nil || metadataIncoming != nil {
		options.OnPeer = func(p discovery.Peer) {
			if incoming != nil {
				select {
				case incoming <- p:
				default:
				}
			}
			if metadataIncoming != nil {
				select {
				case metadataIncoming <- p:
				default:
				}
			}
		}
	}
	result, err := lookup(lookupCtx, parsed.InfoHash, options)
	if incoming != nil {
		close(incoming)
	}
	if metadataIncoming != nil {
		close(metadataIncoming)
	}
	tailCtx, cancelTail := context.WithTimeout(inspectCtx, defaultPostDHTTail)
	defer cancelTail()
	if stopMetadata != nil {
		stopTailMeta := context.AfterFunc(tailCtx, stopMetadata)
		defer stopTailMeta()
	}
	if stopSample != nil {
		stopTailSample := context.AfterFunc(tailCtx, stopSample)
		defer stopTailSample()
	}
	if err != nil {
		if metadataDone != nil {
			if !privateRejected.Load() {
				stopMetadata()
			}
			<-metadataDone
			if errors.Is(metaResult.Err, peercheck.ErrPrivateTorrent) {
				if stopSample != nil {
					stopSample()
				}
				if sampled != nil {
					<-sampled
				}
				return nil, metaResult.Err
			}
		}
		if !input.Session || len(seeds) == 0 || inspectCtx.Err() != nil {
			if stopSample != nil {
				stopSample()
			}
			if sampled != nil {
				<-sampled
			}
			return nil, fmt.Errorf("%w: %w", errDiscovery, err)
		}
	}

	if input.Session && input.Torrent == "" {
		<-metadataDone
		if metaResult.Err != nil {
			if stopSample != nil {
				stopSample()
			}
			if sampled != nil {
				<-sampled
			}
			if errors.Is(metaResult.Err, context.Canceled) && errors.Is(tailCtx.Err(), context.DeadlineExceeded) {
				return nil, tailCtx.Err()
			}
			return nil, metaResult.Err
		}
		raw := metaResult.Bytes
		if len(raw) > 0 && sha1.Sum(raw) == parsed.InfoHash && bencodeguard.Validate(raw, bencodeguard.DefaultOptions()) == nil {
			info, validationErr := peercheck.PublicInfo(raw)
			if errors.Is(validationErr, peercheck.ErrPrivateTorrent) {
				if stopSample != nil {
					stopSample()
				}
				if sampled != nil {
					<-sampled
				}
				return nil, peercheck.ErrPrivateTorrent
			}
			if validationErr == nil {
				candidate := peercheck.Metadata{Total: info.TotalLength(), PieceLength: info.PieceLength, Hashes: info.Pieces}
				if candidate.Valid() {
					state.metadataSource = "peer"
					state.metadataName = info.BestName()
					state.files, state.fileCount = describeFiles(info)
					if len(info.Files) == 0 {
						seeds = peercheck.SingleFileSeeds(parsed.WebSeeds, info.BestName(), 3)
					} else {
						seeds = nil
					}
					meta = candidate
					pieces = len(meta.Hashes) / 20
					size = meta.Total
					if encoded, err := bencode.Marshal(map[string]any{"info": bencode.Bytes(raw)}); err == nil {
						if dir, err := cacheutil.MetadataDir(); err == nil {
							target := filepath.Join(dir, fmt.Sprintf("%x.torrent", parsed.InfoHash))
							if cacheutil.WriteAtomic(target, encoded) == nil {
								_ = cacheutil.EvictOld(dir, cacheutil.DefaultMetadataMaxAge, cacheutil.DefaultMetadataMaxFiles, cacheutil.DefaultMetadataMaxBytes)
							}
						}
					}
				}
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
		sample = peercheck.Sample(tailCtx, parsed.InfoHash, result.Peers, count)
	}
	if scrapeDone != nil {
		<-scrapeDone
		scrapeDone = nil
		res := scrapeResult
		state.scrape = &res
	}
	state.meta, state.size, state.pieces, state.seeds = meta, size, pieces, seeds
	state.sample, state.result = sample, result
	return state, nil
}

func collectTrackers(magnetTrackers []string, mi *metainfo.MetaInfo) []string {
	trackers := make([]string, 0, len(magnetTrackers))
	for _, u := range magnetTrackers {
		if u != "" {
			trackers = append(trackers, u)
		}
	}
	if mi != nil {
		if mi.Announce != "" {
			trackers = append(trackers, mi.Announce)
		}
		for _, tier := range mi.UpvertedAnnounceList() {
			for _, u := range tier {
				if u != "" {
					trackers = append(trackers, u)
				}
			}
		}
	}
	return trackers
}

func loadPublicTorrent(path string, expected *[20]byte) (*metainfo.MetaInfo, metainfo.Info, error) {
	raw, err := cacheutil.ReadBoundedFile(path, 2<<20)
	if err != nil {
		return nil, metainfo.Info{}, fmt.Errorf("cannot read torrent metadata: %w", err)
	}
	if err := bencodeguard.Validate(raw, bencodeguard.DefaultOptions()); err != nil {
		return nil, metainfo.Info{}, fmt.Errorf("invalid torrent metadata bencode: %w", err)
	}
	mi, err := metainfo.Load(bytes.NewReader(raw))
	if err != nil || expected != nil && mi.HashInfoBytes() != *expected {
		return nil, metainfo.Info{}, fmt.Errorf("Cannot read matching torrent metadata")
	}
	info, err := peercheck.PublicInfo(mi.InfoBytes)
	if errors.Is(err, peercheck.ErrPrivateTorrent) {
		return nil, metainfo.Info{}, peercheck.ErrPrivateTorrent
	}
	candidate := peercheck.Metadata{Total: info.TotalLength(), PieceLength: info.PieceLength, Hashes: info.Pieces}
	if err != nil || !candidate.Valid() {
		return nil, metainfo.Info{}, fmt.Errorf("Expected valid public v1 torrent metadata with at most 8 million pieces")
	}
	return mi, info, nil
}
