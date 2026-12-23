"""Bounded magnet metadata probe for a temporary qBittorrent profile."""
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from companion import EXE, METADATA_CACHE
from checker_worker import CheckerWorker


def probe(client, case, folder, window=8, after_metadata=None):
    if json.loads(client.call("torrents/info")):
        raise ValueError("Metadata probe requires an empty temporary profile")
    client.check_network()
    rows=case["candidates"]
    if not 1<=len(rows)<=5:
        raise ValueError("Expected up to five magnets")
    results=[]
    pending={}
    resolved=[]
    started=time.monotonic()
    for index,row in enumerate(rows):
        source=row["fileUrl"]
        if not source.startswith("magnet:"):
            raise ValueError("Metadata probe expects magnets")
        client.call("torrents/fetchMetadata",source=source)
        pending[index]=source
    while pending and time.monotonic()-started<window:
        for index,source in tuple(pending.items()):
            if time.monotonic()-started>=window:
                break
            try:
                data=client.call("torrents/saveMetadata",source=source)
            except HTTPError as exc:
                if exc.code in (404,409):
                    continue
                raise
            if len(data)>2<<20:
                raise ValueError("Metadata exceeds 2 MiB")
            path=Path(folder)/f"metadata-probe-{index}.torrent"
            path.write_bytes(data)
            identity=subprocess.run([str(EXE),"-identify","-magnet",source,"-torrent",str(path)],
                capture_output=True,text=True,timeout=5,
                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            if identity.returncode:
                raise ValueError("qBittorrent metadata failed public v1 info-hash validation")
            METADATA_CACHE.mkdir(exist_ok=True)
            cache=METADATA_CACHE/(identity.stdout.strip()+".torrent")
            # A complete atomic replacement keeps concurrent readers on either
            # the previous validated file or this validated metadata.
            temporary_path=None
            try:
                with tempfile.NamedTemporaryFile(dir=METADATA_CACHE,delete=False) as temporary:
                    temporary_path=Path(temporary.name)
                    temporary.write(data)
                temporary_path.replace(cache)
            finally:
                if temporary_path is not None:
                    temporary_path.unlink(missing_ok=True)
            results.append({"name":rows[index]["fileName"],"hash":identity.stdout.strip(),
                            "metadata_bytes":len(data),"seconds":round(time.monotonic()-started,3),
                            "status":"metadata verified"})
            resolved.append((index,path))
            del pending[index]
        if pending:
            time.sleep(.25)
    for index in pending:
        results.append({"name":rows[index]["fileName"],"status":"metadata unavailable within window"})
    if json.loads(client.call("torrents/info")):
        raise RuntimeError("Metadata-only requests unexpectedly added a transfer")
    if after_metadata is not None:
        after_metadata()
    output={"window_seconds":window,"source_links":case.get("link_capture","Original links"),
            "results":results}
    worker=CheckerWorker(EXE)
    try:
        for index,path in resolved:
            checked=worker.start_session(rows[index],["-torrent",str(path),"-magnet",rows[index]["fileUrl"]])
            try:
                output.setdefault("metadata_backed_peer_samples",[]).append(
                    {"name":rows[index]["fileName"],"report":checked["report"]})
            finally:
                checked["process"].terminate()
    finally:
        worker.close()
    print(json.dumps(output,indent=2),flush=True)
    return output
