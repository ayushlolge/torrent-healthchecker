"""Capture installed-provider searches in an owned qBittorrent profile."""
from datetime import datetime, timezone
import json
import hashlib
from pathlib import Path
import sys
import tempfile
import tkinter as tk
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import live_smoke
from companion import Window, prepare_candidate

OUT = Path(__file__).resolve().parent
ENGINES = Path("C:/Users/hp/AppData/Local/qBittorrent/nova3/engines")
PROVIDERS = ("piratebay.py", "thepiratebay.py", "solidtorrents.py", "torrentscsv.py", "limetorrents.py")
copy_file = live_smoke.shutil.copy


def install_existing(source, destination):
    result = copy_file(source, destination)
    if Path(source).name == "healthchecker.py":
        for name in PROVIDERS:
            if (ENGINES / name).is_file():
                copy_file(ENGINES / name, destination)
    return result


def capture(client, case, policy, folder, reference_rate):
    plugins = json.loads(client.call("search/plugins"))
    (OUT / "plugins.json").write_text(json.dumps(plugins, indent=2))
    attempts = []
    for query in ("Sintel 720p", "Big Buck Bunny 720p"):
        started = datetime.now(timezone.utc).isoformat()
        rows = client.search(query)
        captured = datetime.now(timezone.utc).isoformat()
        attempts.append(dict(query=query, started_at=started, observed_at=captured, results=rows))
        (OUT / "search-attempts.json").write_text(json.dumps(attempts, indent=2))
        print(query, "rows", len(rows), flush=True)
        title = "sintel" if query.startswith("Sintel") else "big buck bunny"
        accepted = [row for row in rows if title in row["fileName"].lower()
                    and "720" in row["fileName"].lower()
                    and not any(term in row["fileName"].lower() for term in ("trailer", "3d", "soundtrack"))]
        selected, hashes = [], set()
        for row in accepted:
            with tempfile.TemporaryDirectory() as temporary:
                try:
                    _, key = prepare_candidate(row, temporary, len(selected))
                except (OSError, ValueError, RuntimeError) as exc:
                    print("Identity unavailable", str(exc), flush=True)
                    continue
            if key in hashes:
                continue
            hashes.add(key)
            selected.append(dict(row, provider_observed_at=captured,
                                 provider_selected_at=datetime.now(timezone.utc).isoformat(),
                                 report={"hash":key}))
            if len(selected) == 2:
                break
        if len(selected) < 2:
            continue
        root = tk.Tk()
        root.withdraw()
        window = Window(root)
        try:
            window.rows, window.sessions = selected, selected
            window.query.insert(0, query)
            with patch("companion.filedialog.asksaveasfilename", return_value=str(OUT / "case.json")):
                window.save_comparison()
        finally:
            window.worker.close()
            window.pool.shutdown(wait=True)
            root.destroy()
        saved = json.loads((OUT / "case.json").read_text(encoding="utf-8"))
        saved.update(acceptance_criteria=f"Full conventional 2D {title} film in 720p; common video containers accepted; exclude trailers, 3D and soundtracks.",
                     preliminary_check="Identity only; no peer sample or payload trial",
                     metadata_cache_present=(ROOT / ".metadata-cache").is_dir())
        (OUT / "case.json").write_text(json.dumps(saved, indent=2))
        cache = []
        for row in selected:
            key = row["report"]["hash"]
            path = ROOT / ".metadata-cache" / (key + ".torrent")
            cache.append({"hash":key, "present":path.is_file(),
                          "bytes":path.stat().st_size if path.is_file() else None,
                          "sha256":hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None})
        (OUT / "cache-before-workflow.json").write_text(json.dumps(cache, indent=2))
        print("Saved two distinct identities", flush=True)
        break
    return {"eligible_pair_saved":(OUT / "case.json").exists(), "queries":len(attempts)}


if __name__ == "__main__":
    with patch("live_smoke.shutil.copy", side_effect=install_existing), patch("benchmark.time_workflow", side_effect=capture):
        result = live_smoke.main(workflow=({}, "capture"))
    (OUT / "capture-outcome.json").write_text(json.dumps(result, indent=2))
