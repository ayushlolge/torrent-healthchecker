package main

import (
	"bufio"
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/torrent-healthchecker/torrent-healthchecker/internal/discovery"
)

func main() {
	magnetURI := flag.String("magnet", "", "BitTorrent v1 magnet URI to inspect")
	timeout := flag.Duration("timeout", 8*time.Second, "maximum DHT lookup time (up to 8s)")
	maxPeers := flag.Int("max-peers", 64, "maximum peer endpoints to collect (up to 256)")
	check := flag.Bool("check-peers", false, "sample up to eight TCP peers for four seconds")
	metadata := flag.String("torrent", "", "matching public .torrent file for piece availability (implies -check-peers)")
	jsonReport := flag.Bool("json", false, "emit a machine-readable peer sample")
	identify := flag.Bool("identify", false, "print the v1 info hash without network access")
	session := flag.Bool("session", false, "emit sample and wait for verify on standard input")
	worker := flag.Bool("worker", false, "serve local comparison requests over standard input")
	merge := flag.Bool("merge-metadata", false, "merge checked sources from JSON into pinned metadata or one magnet")
	flag.Parse()
	if *merge {
		if err := mergeMetadata(os.Stdin, os.Stdout); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(2)
		}
		return
	}
	if *magnetURI == "" && flag.NArg() == 1 {
		*magnetURI = flag.Arg(0)
	}
	if *magnetURI == "" && *metadata == "" && !*worker {
		fmt.Fprintln(os.Stderr, "usage: healthchecker [-magnet <magnet-uri>] [-torrent <path>] [-timeout 8s] [-max-peers 64] [-check-peers] [-json] [-identify] [-session] [-worker] [-merge-metadata]")
		os.Exit(2)
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if *worker {
		if err := runWorker(ctx, os.Stdin, os.Stdout); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		return
	}
	state, err := inspect(ctx, inspectInput{Magnet: *magnetURI, Torrent: *metadata, Timeout: *timeout, MaxPeers: *maxPeers, Check: *check, JSON: *jsonReport, Session: *session, Identify: *identify}, discovery.Discover)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		if errors.Is(err, errDiscovery) {
			os.Exit(1)
		}
		os.Exit(2)
	}
	if *identify {
		fmt.Printf("%x\n", state.parsed.InfoHash[:])
		return
	}
	parsed, pieces, sample, result := state.parsed, state.pieces, state.sample, state.result
	if *jsonReport || *session {
		enc := json.NewEncoder(os.Stdout)
		if err := enc.Encode(state.report()); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		if *session {
			input := bufio.NewScanner(os.Stdin)
			for input.Scan() {
				if input.Text() == "verify" {
					if err := enc.Encode(state.verify(ctx)); err != nil {
						fmt.Fprintln(os.Stderr, err)
						os.Exit(1)
					}
					break
				}
				var req workerRequest
				if json.Unmarshal(input.Bytes(), &req) != nil || req.Action != "metadata" {
					break
				}
				if err := state.attachTorrent(req.Torrent); err != nil {
					if err := enc.Encode(map[string]string{"error": err.Error()}); err != nil {
						fmt.Fprintln(os.Stderr, err)
						os.Exit(1)
					}
				} else {
					if err := enc.Encode(state.report()); err != nil {
						fmt.Fprintln(os.Stderr, err)
						os.Exit(1)
					}
				}
			}
			if err := input.Err(); err != nil {
				fmt.Fprintln(os.Stderr, err)
				os.Exit(1)
			}
		}
		return
	}

	fmt.Printf("name: %s\n", parsed.DisplayName)
	fmt.Printf("info hash: %s\n", hex.EncodeToString(parsed.InfoHash[:]))
	fmt.Printf("DHT nodes contacted: %d\n", result.NodesContacted)
	fmt.Printf("DHT responses received: %d\n", result.DHTResponses)
	fmt.Printf("reported peer endpoints: %d\n", len(result.Peers))
	for _, peer := range result.Peers {
		fmt.Printf("  %s\n", peer.Address())
	}
	switch {
	case result.PeerLimitReached:
		fmt.Println("lookup stopped at the configured peer limit; results may be partial")
	case result.TimedOut:
		fmt.Println("lookup window ended; results may be partial")
	case !result.TraversalComplete:
		fmt.Println("lookup did not complete; results are inconclusive")
	}
	if len(result.Peers) == 0 {
		fmt.Println("No peers were reported in this lookup; this does not establish that the torrent is inactive.")
	}
	if *check || pieces > 0 {
		r := sample
		fmt.Printf("Peers answering for this torrent: %d of %d sampled TCP endpoints\n", r.Active, r.Checked)
		if r.Maps > 0 {
			fmt.Printf("Peers advertising every piece: %d of %d valid bitfields. Combined coverage: %d/%d pieces.\n", r.Complete, r.Maps, r.Covered, pieces)
		} else {
			fmt.Println("Piece availability unknown. A matching .torrent file and a peer bitfield are required.")
		}
		fmt.Println("Payload transfer untested.")
	} else {
		fmt.Println("Peer endpoints are unverified. Use -check-peers to sample them.")
	}
}
