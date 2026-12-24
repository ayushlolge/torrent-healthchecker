"""Compare DHT observations with an isolated qBittorrent metadata-only session."""
from concurrent.futures import ThreadPoolExecutor
import json
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from thc.paths import EXE, metadata_cache_dir
from thc.worker_client import CheckerWorker

DEBIAN_HASH = "e75a1a6b922815d64cfa9b8904208d3a85143495"


def run(client, window=30):
    metadata = metadata_cache_dir() / (DEBIAN_HASH + ".torrent")
    if not metadata.is_file():
        raise ValueError("Retrieve the official Debian 13.8 amd64 netinst metadata first")
    if json.loads(client.call("torrents/info")):
        raise ValueError("Network diagnostic requires an empty temporary profile")
    client.check_network()
    # This documented API fetches metadata without creating a content download.
    client.call("torrents/fetchMetadata", source="magnet:?xt=urn:btih:" + DEBIAN_HASH)
    worker = CheckerWorker(EXE)
    observations, samples = [], []
    started = time.monotonic()
    pending = None
    next_check = 0
    rows = {"fileName":"debian-13.8.0-amd64-netinst.iso"}

    def collect(job):
        try:
            checked = job.result()
            try:
                samples.append({"seconds":round(time.monotonic()-started,3), "report":checked["report"]})
            finally:
                checked["process"].terminate()
        except Exception as exc:
            samples.append({"seconds":round(time.monotonic()-started,3), "error":str(exc)})

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            while time.monotonic()-started < window:
                elapsed = time.monotonic()-started
                if pending is not None and pending.done():
                    collect(pending)
                    pending = None
                if pending is None and elapsed >= next_check and next_check < window:
                    pending = pool.submit(worker.start_session, rows,
                        ["-torrent",str(metadata),"-magnet","magnet:?xt=urn:btih:"+DEBIAN_HASH])
                    next_check += 10
                state = json.loads(client.call("transfer/info"))
                observations.append({"seconds":round(time.monotonic()-started,3),
                    "dht_nodes":state.get("dht_nodes"), "connection_status":state.get("connection_status")})
                time.sleep(.5)
            if pending is not None:
                collect(pending)
        if json.loads(client.call("torrents/info")):
            raise RuntimeError("Metadata diagnostic unexpectedly created a content transfer")
        return {"window_seconds":window, "hash":DEBIAN_HASH,
            "payload_requested_bytes":0, "checker_samples":samples, "qbittorrent":observations,
            "scope":"Independent DHT node counts and repeated non-announcing checker lookups; native client uses its metadata-only discovery. Counts do not establish torrent availability or identify the cause of missing replies."}
    finally:
        worker.close()
