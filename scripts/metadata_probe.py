"""Bounded magnet metadata probe for a temporary qBittorrent profile."""
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from thc.paths import EXE, evict_metadata_cache, metadata_cache_dir, write_atomic
from thc.ranking import normalize_url_scheme
from thc.worker_client import CheckerWorker, extract_minimal_torrent

_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")


def probe(client, case, folder, window=8, after_metadata=None):
    if json.loads(client.call("torrents/info")):
        raise ValueError("Metadata probe requires an empty temporary profile")
    client.check_network()
    rows = case["candidates"]
    if not 1 <= len(rows) <= 5:
        raise ValueError("Expected up to five magnets")
    results = []
    pending = {}
    resolved = []
    started = time.monotonic()
    for index, row in enumerate(rows):
        source = row["fileUrl"]
        if normalize_url_scheme(source) != "magnet":
            raise ValueError("Metadata probe expects magnets")
        client.call("torrents/fetchMetadata", source=source)
        pending[index] = source
    while pending and time.monotonic() - started < window:
        for index, source in tuple(pending.items()):
            if time.monotonic() - started >= window:
                break
            try:
                data = client.call("torrents/saveMetadata", source=source)
            except HTTPError as exc:
                if exc.code in (404, 409):
                    continue
                raise
            if len(data) > 2 << 20:
                raise ValueError("Metadata exceeds 2 MiB")
            path = Path(folder) / f"metadata-probe-{index}.torrent"
            path.write_bytes(data)
            identity = subprocess.run(
                [str(EXE), "-identify", "-magnet", source, "-torrent", str(path)],
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if identity.returncode:
                raise ValueError("qBittorrent metadata failed public v1 info-hash validation")
            key = identity.stdout.strip()
            if not _HEX40_RE.fullmatch(key):
                raise ValueError(f"Invalid info hash returned by validator: {key!r}")
            minimal = extract_minimal_torrent(data)
            path.write_bytes(minimal)
            cache_dir = metadata_cache_dir()
            cache = cache_dir / (key + ".torrent")
            # A complete atomic replacement keeps concurrent readers on either
            # the previous validated file or this validated metadata.
            write_atomic(cache, minimal)
            evict_metadata_cache(cache_dir)
            results.append({
                "name": rows[index]["fileName"],
                "hash": key,
                "metadata_bytes": len(minimal),
                "seconds": round(time.monotonic() - started, 3),
                "status": "metadata verified",
            })
            resolved.append((index, path))
            del pending[index]
        if pending:
            time.sleep(0.25)
    for index in pending:
        results.append({"name": rows[index]["fileName"], "status": "metadata unavailable within window"})
    if json.loads(client.call("torrents/info")):
        raise RuntimeError("Metadata-only requests unexpectedly added a transfer")
    if after_metadata is not None:
        after_metadata()
    output = {
        "window_seconds": window,
        "source_links": case.get("link_capture", "Original links"),
        "results": results,
    }
    worker = CheckerWorker(EXE)
    try:
        for index, path in resolved:
            try:
                checked = worker.start_session(
                    rows[index], ["-torrent", str(path), "-magnet", rows[index]["fileUrl"]]
                )
            except Exception as exc:
                output.setdefault("metadata_backed_peer_samples", []).append(
                    {"name": rows[index]["fileName"], "error": str(exc)}
                )
                continue
            try:
                output.setdefault("metadata_backed_peer_samples", []).append(
                    {"name": rows[index]["fileName"], "report": checked["report"]}
                )
            finally:
                checked["process"].terminate()
    finally:
        worker.close()
    print(json.dumps(output, indent=2), flush=True)
    return output
