"""Paired public discovery diagnostic for the isolated qBittorrent smoke profile."""
import json
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import build_opener, ProxyHandler

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from companion import EXE, NoRedirect


def run_pair(client, profile, row):
    url = row["fileUrl"]
    if not url.startswith("https://cdimage.debian.org/") or not url.endswith(".torrent"):
        raise ValueError("Expected official Debian torrent metadata")
    with build_opener(ProxyHandler({}), NoRedirect()).open(url, timeout=8) as reply:
        data = reply.read((2 << 20) + 1)
    if len(data) > 2 << 20:
        raise ValueError("Metadata too large")
    path = profile / "paired.torrent"
    path.write_bytes(data)
    key = subprocess.check_output([str(EXE), "-identify", "-torrent", str(path)],
                                  timeout=5, text=True).strip()
    client.check_network()
    client.call("torrents/add", urls=url, stopped="true", dlLimit=32768,
                savepath=str(profile / "paired-download"))
    for _ in range(40):
        rows = json.loads(client.call("torrents/info", hashes=key))
        if rows and rows[0]["state"] == "stoppedDL":
            break
        time.sleep(0.25)
    else:
        raise RuntimeError("Matching stopped torrent unavailable")
    if rows[0]["completed"] or rows[0]["dl_limit"] != 32768:
        raise RuntimeError("Expected an empty, rate-limited reference download")

    transports = set()
    carrying_data = set()
    max_tracker_peers = None
    observation = {"peak_connected_peers": 0, "peak_connected_seeds": 0,
                   "first_piece_seconds": None, "downloaded_bytes": 0}
    client.check_network()
    started = time.monotonic()
    helper = subprocess.Popen([str(EXE), "-session", "-torrent", str(path)],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True)
    try:
        helper.stdin.write("verify\n")
        helper.stdin.flush()
        client.call("torrents/start", hashes=key)
        try:
            while time.monotonic() - started < 40:
                rows = json.loads(client.call("torrents/info", hashes=key))
                states = json.loads(client.call("torrents/pieceStates", hash=key))
                if not rows or not states:
                    raise RuntimeError("Reference torrent missing")
                current = rows[0]
                observation["peak_connected_peers"] = max(observation["peak_connected_peers"],
                                                          current["num_leechs"] + current["num_seeds"])
                observation["peak_connected_seeds"] = max(observation["peak_connected_seeds"], current["num_seeds"])
                observation["downloaded_bytes"] = current["downloaded"]
                peers = json.loads(client.call("sync/torrentPeers", hash=key, rid=0)).get("peers", {})
                for peer in peers.values():
                    kind = peer.get("connection", "unknown")
                    transports.add(kind)
                    if peer.get("downloaded", 0) > 0:
                        carrying_data.add(kind)
                trackers = json.loads(client.call("torrents/trackers", hash=key))
                counts = [t["num_peers"] for t in trackers if "://" in t["url"] and t["num_peers"] >= 0]
                if counts:
                    max_tracker_peers = max(counts + [max_tracker_peers or 0])
                if 2 in states:
                    observation["first_piece_seconds"] = round(time.monotonic()-started, 2)
                    break
                time.sleep(0.25)
        finally:
            client.call("torrents/stop", hashes=key)
        stdout, stderr = helper.communicate(timeout=max(1, 42-(time.monotonic()-started)))
        if helper.returncode:
            raise RuntimeError(stderr.strip() or "Checker failed")
        sample, trial = map(json.loads, stdout.splitlines())
        if sample["hash"] != key:
            raise RuntimeError("Different torrent measured")
        webseeds = json.loads(client.call("torrents/webseeds", hash=key))
        report = {"torrent": row["fileName"], "window_seconds": 40, "checker": sample,
                  "trial": trial, "qbittorrent": observation, "web_seed_urls": len(webseeds),
                  "peak_tracker_peer_report": max_tracker_peers, "observed_transports": sorted(transports),
                  "transports_with_downloaded_bytes": sorted(carrying_data)}
        print(json.dumps(report, indent=2), flush=True)
        return report
    finally:
        if helper.poll() is None:
            helper.kill()
            helper.communicate()

