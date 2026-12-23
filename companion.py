"""Local qBittorrent search and one-piece comparison. Python standard library only."""
from __future__ import annotations

import http.cookiejar
import base64
import json
import os
import queue
import secrets
import subprocess
import tempfile
import threading
import time
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from fractions import Fraction
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from urllib.parse import urlencode, urlsplit
from urllib.request import (build_opener, HTTPCookieProcessor, HTTPRedirectHandler,
                            ProxyHandler, Request)
from checker_worker import CheckerWorker

ROOT = Path(__file__).resolve().parent
EXE = ROOT / ("healthchecker.exe" if os.name == "nt" else "healthchecker")
METADATA_CACHE = ROOT / ".metadata-cache"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Client:
    def __init__(self, port):
        self.origin = f"http://127.0.0.1:{int(port)}"
        self.http = build_opener(ProxyHandler({}), NoRedirect(),
                                 HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def call(self, route, **values):
        read = route in {"app/version","app/preferences","search/plugins","search/results","torrents/info",
                         "torrents/pieceStates","torrents/trackers","torrents/webseeds","sync/torrentPeers",
                         "torrents/saveMetadata","transfer/info"}
        query = urlencode(values)
        url = self.origin + "/api/v2/" + route
        if read and query:
            url += "?" + query
        req = Request(url, None if read else query.encode(),
                      headers={"Referer": self.origin + "/"})
        with self.http.open(req, timeout=8) as response:
            data = response.read(8 * 1024 * 1024 + 1)
        if len(data) > 8 * 1024 * 1024:
            raise ValueError("qBittorrent response too large")
        return data

    def check_network(self):
        p = json.loads(self.call("app/preferences"))
        if type(p.get("encryption")) is not int or p["encryption"] not in (0, 2):
            raise ValueError("Direct checks need permission for unencrypted peer connections. "
                             "qBittorrent requires encryption or its encryption setting is unknown.")
        if type(p.get("bittorrent_protocol")) is not int or p["bittorrent_protocol"] not in (0, 1):
            raise ValueError("Direct checks use TCP. qBittorrent is set to µTP only or its transport setting is unknown.")
        if (p.get("proxy_type") != "None" or p.get("current_network_interface") != ""
                or p.get("current_interface_address") != "" or p.get("i2p_enabled") is not False
                or p.get("dht") is not True):
            raise ValueError("Direct peer checks require unrestricted interface and address, "
                             "no proxy or I2P, and DHT enabled. Your settings were preserved.")

    def add_metadata(self, metadata, **fields):
        boundary = secrets.token_hex(24)
        parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
                 for key, value in fields.items()]
        parts.extend([f'--{boundary}\r\nContent-Disposition: form-data; name="torrents"; filename="checked.torrent"\r\n'
                      'Content-Type: application/x-bittorrent\r\n\r\n'.encode(), metadata,
                      f'\r\n--{boundary}--\r\n'.encode()])
        req = Request(self.origin + "/api/v2/torrents/add", b"".join(parts),
                      headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "Referer": self.origin + "/"})
        with self.http.open(req, timeout=8) as response:
            return response.read(1 << 20)

    def search(self, query):
        job = json.loads(self.call("search/start", pattern=query, plugins="enabled", category="all"))["id"]
        try:
            end = time.monotonic() + 45
            while True:
                page = json.loads(self.call("search/results", id=job, limit=500))
                if page["status"] == "Stopped" or time.monotonic() >= end:
                    return page["results"]
                time.sleep(0.4)
        finally:
            try:
                self.call("search/stop", id=job)
            finally:
                self.call("search/delete", id=job)


def add_message(response):
    if response.strip() in (b"", b"Ok."):
        return "Sent to qBittorrent stopped."
    try:
        result = json.loads(response)
        if result.get("failure_count") == 0 and (result.get("success_count", 0) or result.get("pending_count", 0)):
            return "qBittorrent accepted the stopped add request."
    except (ValueError, AttributeError):
        pass
    return "qBittorrent declined the result."


def rank(row):
    report = row["report"]
    s = report["sample"]
    coverage = Fraction(s["Covered"], report["pieces"]) if s["Maps"] and report["pieces"] else -1
    return (row.get("trial", {}).get("Status") == "piece verified", coverage, s["Complete"], s["Active"])


def completion_leaders(rows):
    full = [row for row in rows if "report" in row and rank(row)[1] == 1]
    if not full:
        return []
    copies = max(row["report"]["sample"]["Complete"] for row in full)
    return [row for row in full if row["report"]["sample"]["Complete"] == copies]


def recommendation(rows):
    verified = [row["fileName"] + (f' (from {row["trial"]["Source"]})' if row["trial"].get("Source") else "")
                for row in rows if "report" in row and rank(row)[0]]
    untested = [row["fileName"] for row in rows if "report" in row and "trial" not in row]
    attempted = [row["fileName"] for row in rows if "trial" in row and not rank(row)[0]]
    leaders = completion_leaders(rows)
    finish = "Completion coverage is incomplete in this sample"
    if len(leaders) == 1:
        finish = leaders[0]["fileName"] + " (all pieces advertised in this sample)"
    elif leaders:
        finish = (", ".join(row["fileName"] for row in leaders)
                  + " (equally supported · all pieces advertised in each sample)")
    elif not any(row.get("report", {}).get("sample", {}).get("Maps", 0) for row in rows):
        finish = "Coverage unknown · no sampled peer supplied a usable piece map"
    transfer = "Checker received one valid piece · " + ", ".join(verified) if verified else "No verified transfer yet"
    return (transfer
            + ("\nTransfer untested · " + ", ".join(untested) if untested else "")
            + ("\nTried, inconclusive · " + ", ".join(attempted) if attempted else "")
            + "\nStrongest evidence of finishing · " + finish)


def add_result(client, row, **fields):
    if row.get("_torrent_bytes") is not None:
        metadata = merged_metadata(row) if "report" in row else row["_torrent_bytes"]
        return client.add_metadata(metadata, **fields)
    if "report" in row and urlsplit(row["fileUrl"]).scheme != "magnet":
        raise ValueError("Checked torrent metadata is unavailable. Compare this result again.")
    magnet = merged_metadata(row).decode("utf-8") if "report" in row else row["fileUrl"]
    return client.call("torrents/add", urls=magnet, **fields)


def merged_metadata(row):
    torrents = [row["_torrent_bytes"]] if row.get("_torrent_bytes") is not None else []
    for raw in row.get("_torrent_sources", []):
        if raw not in torrents:
            torrents.append(raw)
    magnets = list(dict.fromkeys(source["fileUrl"] for source in [row, *row.get("sources", [])]
                                 if urlsplit(source["fileUrl"]).scheme.lower() == "magnet"))
    request = {"Hash": row["report"]["hash"], "Torrents": [base64.b64encode(raw).decode("ascii") for raw in torrents],
               "Magnets": magnets}
    result = subprocess.run([str(EXE), "-merge-metadata"], input=json.dumps(request).encode(),
                            capture_output=True, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise ValueError(result.stderr.decode("utf-8", errors="replace").strip() or "Cannot merge torrent sources")
    return result.stdout


def evidence(row):
    availability = row.get("error", "")
    if "report" in row:
        r = row["report"]
        s = r["sample"]
        availability = (f'{s["Covered"]}/{r["pieces"]} pieces advertised'
                        if s["Maps"] else "coverage unknown")
        availability += f', {s["Complete"]} reported complete, {s["Active"]}/{s["Checked"]} answered'
        if s["Maps"] and "Singles" in s:
            availability += f', {s["Singles"]} pieces advertised by only one sampled peer'
        if r.get("nodes_contacted", 0) > 0 and r.get("dht_responses") == 0:
            availability += " · discovery received no replies"
    transfer = "Awaiting verification"
    if "report" in row:
        if row["report"].get("eligible_trial_pieces")==0:
            transfer="Trial unavailable · every piece exceeds 4 MiB"
        elif row["report"].get("pieces")==0:
            transfer="Awaiting metadata"
    if "trial" in row:
        t = row["trial"]
        source = f' from {t["Source"]}' if t.get("Source") else ""
        transfer = (f'{t["Status"]}{source} in {t["Milliseconds"]/1000:.1f}s '
                    f'({t["Requested"]} bytes requested) {t["Detail"]}')
        if "Received" in t:
            transfer += f' · {t["Received"]} payload bytes received'
    return transfer, availability


def provider_number(row, field):
    value = row.get(field)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else -1


def provider_error(row):
    """Recognize Jackett's diagnostic pseudo-result without hiding movie titles."""
    return (row.get("fileName", "").startswith("Jackett:")
            and "error" in row["fileName"].lower()
            and provider_number(row, "fileSize") < 0 and provider_number(row, "nbSeeders") < 0)


def provider_fields(row):
    fields = ("fileName", "fileUrl", "fileSize", "nbSeeders", "nbLeechers", "siteUrl", "engineName", "descrLink", "provider_observed_at", "provider_selected_at")
    return {key: row[key] for key in fields if key in row}


def comparison_input(rows, query):
    if not 1 <= len(rows) <= 5 or any(provider_error(row) for row in rows):
        raise ValueError("Select one to five torrent results")
    return {"captured_at": datetime.now(timezone.utc).isoformat(), "query": query,
            "candidates": [provider_fields(row) for row in rows],
            "observations": [{key:row[key] for key in ("report","trial","error","sources") if key in row}
                             for row in rows]}


def write_shortlist(path, case):
    """Replace a local shortlist only after the whole new snapshot is written."""
    destination = Path(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent,
                                         delete=False, suffix=".tmp") as output:
            temporary = Path(output.name)
            json.dump(case, output, indent=2, ensure_ascii=False)
        os.replace(temporary, destination)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def read_shortlist(path):
    with Path(path).open(encoding="utf-8") as source:
        case = json.load(source)
    if case.get("shortlist_version") != 1 or not 2 <= len(case.get("candidates", [])) <= 5:
        raise ValueError("Expected a saved shortlist of two to five releases.")
    rows = []
    for row, observation in zip(case["candidates"], case.get("observations", [])):
        if not all(isinstance(row.get(key), str) for key in ("fileName", "fileUrl", "siteUrl")):
            raise ValueError("Shortlist contains an invalid release.")
        if urlsplit(row["fileUrl"]).scheme not in ("magnet", "https", "http"):
            raise ValueError("Shortlist contains an unsupported link.")
        rows.append(dict(provider_fields(row), previous_observation=observation))
    if len(rows) != len(case["candidates"]):
        raise ValueError("Shortlist observations do not match its releases.")
    return case, rows


def observation_age(value):
    try:
        observed = datetime.fromisoformat(value)
        seconds = max(0, (datetime.now(timezone.utc)-observed).total_seconds())
        return f"{int(seconds // 60)} minutes ago" if seconds < 3600 else f"{seconds / 3600:.1f} hours ago"
    except (ValueError, TypeError):
        return "time unknown"


def metadata_details(row):
    report=row.get("report",{})
    if not report.get("files"):
        raise ValueError("Compare this result and retrieve its metadata to inspect the files.")
    lines=[report.get("metadata_name",""),
           f'Total files {report["file_count"]} · Total size {report["size"]} bytes',
           f'Piece length {report["piece_length"]} bytes',
           f'{report["eligible_trial_pieces"]} pieces fit the verification limit',""]
    lines.extend(f'{file["path"]} ({file["length"]} bytes)' for file in report["files"])
    if report["file_count"]>len(report["files"]):
        lines.append(f'Showing {len(report["files"])} of {report["file_count"]} files.')
    if row.get("sources"):
        lines.extend(["", "Original search results"])
        lines.extend(f'{source.get("fileName","")} · {source.get("fileUrl","")}' for source in row["sources"])
    return "\n".join(lines)


def prepare_candidate(row, folder, number):
    url = row["fileUrl"]
    scheme = urlsplit(url).scheme.lower()
    if "_torrent_bytes" in row:
        path = Path(folder) / f"{number}.torrent"
        path.write_bytes(row["_torrent_bytes"])
        args = ["-torrent", str(path)]
        if scheme == "magnet":
            args.extend(["-magnet", url])
    elif scheme == "magnet":
        args = ["-magnet", url]
    elif scheme == "https":
        # Keep the local API cookie jar completely separate from providers.
        with build_opener(ProxyHandler({}), NoRedirect()).open(url, timeout=6) as reply:
            data = reply.read((2 << 20) + 1)
        if len(data) > 2 << 20:
            raise ValueError("Torrent metadata exceeds 2 MiB")
        path = Path(folder) / f"{number}.torrent"
        path.write_bytes(data)
        args = ["-torrent", str(path)]
    else:
        raise ValueError("Expected a magnet or direct HTTPS torrent link")
    identity = subprocess.run([str(EXE), "-identify", *args], capture_output=True,
                              text=True, timeout=5, creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    if identity.returncode:
        raise ValueError(identity.stderr.strip() or "Invalid torrent")
    key=identity.stdout.strip()
    if scheme=="magnet" and "-torrent" not in args:
        cached=METADATA_CACHE/(key+".torrent")
        if cached.is_file() and cached.stat().st_size<=2<<20:
            # Pin the bytes across identification, sampling and adding to the client.
            path = Path(folder) / f"{number}.torrent"
            with cached.open("rb") as cache_file:
                data = cache_file.read((2 << 20) + 1)
            if len(data) > 2 << 20:
                return args, key
            path.write_bytes(data)
            with_metadata=args+["-torrent",str(path)]
            validated=subprocess.run([str(EXE),"-identify",*with_metadata],capture_output=True,
                text=True,timeout=5,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            if validated.returncode==0 and validated.stdout.strip()==key:
                args=with_metadata
    return args, key


def start_session(row, args):
    proc = subprocess.Popen([str(EXE), "-session", *args], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    watchdog = threading.Timer(20, proc.terminate)
    watchdog.start()
    try:
        line = proc.stdout.readline()
        if not line:
            raise ValueError(proc.stderr.read().strip() or "Checker exited")
        return dict(row, report=json.loads(line), process=proc)
    except BaseException:
        close(proc)
        raise
    finally:
        watchdog.cancel()


def open_session(row, folder, number, seen=None):
    args, key = prepare_candidate(row, folder, number)
    if seen is not None and key in seen:
        return None
    result = start_session(row, args)
    if "-torrent" in args:
        result["_torrent_bytes"] = Path(args[args.index("-torrent")+1]).read_bytes()
    return result


@dataclass
class ComparisonGroup:
    indices: list = field(default_factory=list)
    result: dict | None = None
    metadata: str | None = None
    metadata_priority: tuple = (2, 0)
    applied: str | None = None
    torrent_bytes: bytes | None = None
    finished_ms: int = 0
    torrent_sources: list = field(default_factory=list)

    def row(self, selected):
        indices = sorted(self.indices)
        row = dict(selected[indices[0]], **self.result)
        sources = []
        for i in indices:
            for source in selected[i].get("sources", [provider_fields(selected[i])]):
                if source not in sources:
                    sources.append(source)
        if len(sources) > 1:
            row["sources"] = sources
        if self.metadata and "report" in row:
            row["_torrent_bytes"] = self.torrent_bytes
            row["_torrent_sources"] = list(self.torrent_sources)
        return row

    def apply_metadata(self):
        if not self.result or "process" not in self.result or not self.metadata or self.metadata == self.applied:
            return
        handle = self.result["process"]
        if isinstance(handle, subprocess.Popen):
            watchdog = threading.Timer(5, handle.terminate)
            watchdog.start()
            try:
                handle.stdin.write(json.dumps({"action": "metadata", "torrent": self.metadata}) + "\n")
                handle.stdin.flush()
                report = json.loads(handle.stdout.readline())
                if "error" in report:
                    raise ValueError(report["error"])
            finally:
                watchdog.cancel()
        else:
            report = handle.attach_metadata(self.metadata)
        self.result["report"] = report
        self.applied = self.metadata


def compare_candidates(selected, check_network, on_progress=None, workers=3, worker=None):
    """Overlap provider preparation with one peer sample per distinct info hash."""
    if not 1 <= len(selected) <= 5 or workers not in (1, 3):
        raise ValueError("Expected one to five candidates and one or three workers")
    started = time.monotonic()
    check_network()
    metrics = {"workers": workers, "selected": len(selected), "first_result_ms": None}
    groups, errors, completed_at = {}, {}, {}
    samples = {}
    launch = worker.start_session if worker is not None else start_session

    def snapshot():
        indexed = dict(errors)
        for group in groups.values():
            if group.result is not None:
                indexed[min(group.indices)] = group.row(selected)
        rows = [indexed[i] for i in sorted(indexed)]
        good = sorted((r for r in rows if "report" in r), key=rank, reverse=True)
        return good + [r for r in rows if "error" in r]

    try:
        with tempfile.TemporaryDirectory() as folder, ThreadPoolExecutor(workers) as prep_pool, ThreadPoolExecutor(workers) as sample_pool:
            preparing = {prep_pool.submit(prepare_candidate, row, folder, i): i
                         for i, row in enumerate(selected)}
            pending = set(preparing)
            while pending:
                done, pending = wait(pending, return_when=FIRST_COMPLETED)
                elapsed = round((time.monotonic() - started) * 1000)
                for future in sorted(done, key=lambda f: preparing.get(f, len(selected))):
                    if future in preparing:
                        i = preparing[future]
                        try:
                            args, key = future.result()
                            path = args[args.index("-torrent") + 1] if "-torrent" in args else None
                            data = Path(path).read_bytes() if path else None
                        except Exception as exc:
                            errors[i] = dict(selected[i], error=str(exc))
                            completed_at[i] = elapsed
                            continue
                        if key not in groups:
                            group = ComparisonGroup(applied=path)
                            groups[key] = group
                            sample = sample_pool.submit(launch, selected[i], args)
                            samples[sample] = key
                            pending.add(sample)
                        group = groups[key]
                        group.indices.append(i)
                        if data is not None and data not in group.torrent_sources:
                            group.torrent_sources.append(data)
                        priority = (urlsplit(selected[i].get("fileUrl","")).scheme != "https", i)
                        if path and priority < group.metadata_priority:
                            group.metadata, group.torrent_bytes = path, data
                            group.metadata_priority = priority
                    else:
                        key = samples[future]
                        group = groups[key]
                        try:
                            result = future.result()
                            group.result = {k: result[k] for k in ("report", "process")}
                        except Exception as exc:
                            group.result = {"error": str(exc)}
                    try:
                        group.apply_metadata()
                    except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
                        close(group.result["process"])
                        group.result = {"error": f"Could not apply matching metadata: {exc}"}
                    if group.result is not None:
                        group.finished_ms = round((time.monotonic() - started) * 1000)
                rows = snapshot()
                if rows:
                    if metrics["first_result_ms"] is None:
                        metrics["first_result_ms"] = round((time.monotonic() - started) * 1000)
                    if on_progress:
                        duplicates = sum(len(g.indices) - 1 for g in groups.values())
                        on_progress(rows, len(rows), len(selected) - duplicates)
        metrics["unique"] = len(groups)
        metrics["candidates"] = []
        by_index = {i: (row, completed_at[i]) for i, row in errors.items()}
        for group in groups.values():
            by_index[min(group.indices)] = group.result, group.finished_ms
        for i, (row, finished_ms) in sorted(by_index.items()):
            sample = row.get("report", {}).get("sample", {})
            metrics["candidates"].append({"selected_index": i, "finished_ms": finished_ms,
                "checked": sample.get("Checked", 0), "responding": sample.get("Active", 0),
                "coverage_unknown": sample.get("Maps", 0) == 0, "error": row.get("error")})
        metrics["ranking_ms"] = round((time.monotonic() - started) * 1000)
        return rows, metrics
    except BaseException:
        for future in samples:
            if not future.cancelled() and future.exception() is None:
                close(future.result()["process"])
        raise


def close(proc):
    if proc.poll() is None:
        proc.terminate()
    proc.communicate()


def trial_candidates(ordered):
    return [row for row in ordered if row["report"].get("eligible_trial_pieces") != 0
            and row["report"].get("pieces", 0) > 0][:2]


def verify_best(rows, check_network):
    for row in trial_candidates(sorted(rows, key=rank, reverse=True)):
        check_network()
        output, _ = row["process"].communicate("verify\n", timeout=33)
        trial = json.loads(output)
        row["trial"] = trial
        if trial["Status"] == "piece verified":
            break


class Window:
    def __init__(self, root):
        self.root = root
        root.title("Torrent HealthChecker")
        self.client = Client(os.environ.get("QBT_PORT", "8080"))
        self.rows = []
        self.row_choices = []
        self.choices = set()
        self.sessions = []
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.busy = False
        self.used = False
        self.metrics = None
        self.shortlist = None
        self.shortlist_path = None
        self.worker = CheckerWorker(EXE)
        self.query = ttk.Entry(root, width=55)
        self.query.pack(fill="x")
        bar = ttk.Frame(root)
        bar.pack(fill="x")
        for text, action in [("Search", self.search), ("Compare selected", self.compare),
                             ("Verify best match", self.verify), ("Add selected stopped", self.add),
                             ("Inspect files", self.inspect_files),("Save comparison", self.save_comparison)]:
            ttk.Button(bar, text=text, command=action).pack(side="left")
        shortlist_bar = ttk.Frame(root)
        shortlist_bar.pack(fill="x")
        for text, action in [("Save shortlist", self.save_shortlist), ("Open shortlist", self.open_shortlist),
                             ("Recheck alternatives", self.recheck_alternatives)]:
            ttk.Button(shortlist_bar, text=text, command=action).pack(side="left")
        self.shortlist_status = tk.StringVar()
        ttk.Label(shortlist_bar, textvariable=self.shortlist_status).pack(side="left", padx=6)
        selection_bar = ttk.Frame(root)
        selection_bar.pack(fill="x", pady=4)
        self.selection_count = tk.StringVar(value="0 / 5 selected")
        ttk.Label(selection_bar, textvariable=self.selection_count).pack(side="left", padx=6)
        ttk.Button(selection_bar, text="Clear selection", command=self.clear_selection).pack(side="left", padx=6)
        ttk.Label(selection_bar, text="Click rows to check or uncheck · Arrow keys and Space also work").pack(side="left", padx=6)
        self.decision = tk.StringVar()
        ttk.Label(root, textvariable=self.decision, wraplength=1050).pack(fill="x", padx=6)
        self.table = ttk.Treeview(root, columns=("chosen","name","size","seeds","source","link","transfer","availability"),
                                  show="headings", selectmode="none")
        for col, name, width in zip(self.table["columns"], ("Select","Original name","Bytes","Listed seeds",
                "Provider","Original link","Observed transfer","Completion evidence"), (52,190,80,80,110,160,260,390)):
            self.table.heading(col, text=name)
            self.table.column(col, width=width)
        self.table.column("chosen", width=52, minwidth=52, stretch=False, anchor="center")
        self.table.bind("<Button-1>", self.click_selection)
        self.table.bind("<Double-1>", lambda event: "break")
        self.table.bind("<space>", self.keyboard_selection)
        self.table.bind("<Up>", lambda event: self.move_focus(-1))
        self.table.bind("<Down>", lambda event: self.move_focus(1))
        self.table.pack(fill="both", expand=True)
        scroll = ttk.Scrollbar(root,orient="horizontal",command=self.table.xview)
        self.table.configure(xscrollcommand=scroll.set)
        scroll.pack(fill="x")
        self.status = tk.StringVar(value="Search your installed providers, then select up to five acceptable alternatives.")
        ttk.Label(root, textvariable=self.status, wraplength=950).pack(fill="x")
        root.protocol("WM_DELETE_WINDOW", self.quit)

    def quit(self):
        if self.busy:
            self.status.set("A bounded check is running. Close after it finishes.")
            return
        self.clear()
        self.worker.close()
        self.pool.shutdown()
        self.root.destroy()

    def clear(self):
        self.decision.set("")
        for row in self.sessions:
            if row["process"].poll() is None:
                close(row["process"])
        self.sessions = []
        self.used = False
        self.metrics = None

    def check_network(self):
        try:
            self.client.check_network()
        except Exception:
            self.worker.close()
            raise

    def run(self, label, task, finish, progress=None):
        self.busy = True
        self.status.set(label)
        job = self.pool.submit(task)
        def poll():
            if progress:
                progress()
            if not job.done():
                self.root.after(120, poll)
                return
            self.busy = False
            try:
                finish(job.result())
            except Exception as exc:
                self.status.set(str(exc))
        poll()

    def render(self, rows):
        focused = self.table.focus()
        focused_key = self.row_choices[int(focused)] if focused else None
        self.rows = rows
        self.row_choices = self.choice_keys(rows)
        self.table.delete(*self.table.get_children())
        for i, row in enumerate(rows):
            transfer, availability = evidence(row)
            seeds = provider_number(row, "nbSeeders")
            seeds = seeds if seeds >= 0 else "Unknown"
            if row.get("provider_observed_at"):
                seeds = f"{seeds} · {observation_age(row['provider_observed_at'])}"
            if "previous_observation" in row:
                previous = row["previous_observation"]
                age = observation_age(previous.get("checked_at"))
                transfer = f"Previous check {age} · {previous.get('transfer', 'No transfer observation')}"
                availability = f"Previous check · {previous.get('availability', 'Coverage unknown')}"
            self.table.insert("", "end", iid=str(i), values=("☐", row["fileName"], provider_number(row, "fileSize") if provider_number(row, "fileSize")>=0 else row.get("report",{}).get("size","Unknown"),
                              seeds,row["siteUrl"],row["fileUrl"],transfer,availability))
            if self.row_choices[i] == focused_key:
                self.table.focus(str(i))
        if not self.busy:
            self.choices.intersection_update(self.row_choices)
        self.refresh_selection()

    @staticmethod
    def choice_keys(rows):
        occurrences = {}
        keys = []
        for row in rows:
            key = row["fileUrl"], row["fileName"], row.get("siteUrl", "")
            ordinal = occurrences.get(key, 0)
            occurrences[key] = ordinal + 1
            keys.append((*key, ordinal))
        return keys

    def refresh_selection(self):
        selected = []
        for i, key in enumerate(self.row_choices):
            checked = key in self.choices
            self.table.set(str(i), "chosen", "☑" if checked else "☐")
            if checked:
                selected.append(str(i))
        self.table.selection_set(selected)
        self.selection_count.set(f"{len(selected)} / 5 selected")

    def toggle_selection(self, item):
        if self.busy or not item:
            return
        key = self.row_choices[int(item)]
        if key in self.choices:
            self.choices.remove(key)
        elif len(self.choices) < 5:
            self.choices.add(key)
        else:
            self.status.set("Five torrents are already selected. Uncheck one to choose another.")
            return
        self.refresh_selection()

    def click_selection(self, event):
        if self.table.identify_region(event.x, event.y) != "cell":
            return
        item = self.table.identify_row(event.y)
        self.table.focus_set()
        self.table.focus(item)
        self.toggle_selection(item)
        return "break"

    def keyboard_selection(self, event):
        self.toggle_selection(self.table.focus())
        return "break"

    def move_focus(self, direction):
        items = self.table.get_children()
        if items:
            focused = self.table.focus()
            position = items.index(focused) + direction if focused in items else (0 if direction > 0 else len(items)-1)
            item = items[max(0, min(position, len(items)-1))]
            self.table.focus(item)
            self.table.see(item)
        return "break"

    def clear_selection(self):
        if not self.busy:
            self.choices.clear()
            self.refresh_selection()

    def search(self):
        query = self.query.get().strip()
        if self.busy or not query:
            return
        self.clear()
        self.shortlist = self.shortlist_path = None
        self.shortlist_status.set("")
        def ready(rows):
            captured = datetime.now(timezone.utc).isoformat()
            rows = [dict(row, provider_observed_at=captured) for row in rows]
            warnings = sum(provider_error(row) for row in rows)
            rows = [row for row in rows if not provider_error(row)]
            self.choices.clear()
            self.render(rows)
            self.status.set(f"{len(rows)} results shown. Select one to five acceptable alternatives.")
            if warnings:
                self.status.set(self.status.get()+" Jackett needs configuration; its error row was excluded.")
        try:
            self.client.call("app/version")
        except Exception:
            user = simpledialog.askstring("Local qBittorrent Web UI","Username")
            if user is None:
                return
            password = simpledialog.askstring("Local qBittorrent Web UI","Password",show="*")
            if password is None:
                return
            try:
                if self.client.call("auth/login",username=user,password=password).strip() not in (b"",b"Ok."):
                    raise ValueError("Login failed")
            except Exception as exc:
                self.status.set(f"Local Web UI unavailable: {exc}")
                return
        self.run("Searching installed providers…",lambda:self.client.search(query),ready)

    def compare(self):
        if self.busy:
            return
        selected = [{k:v for k,v in self.rows[int(i)].items() if k not in ("error","trial","process","report")}
                    for i in self.table.selection()]
        if not 1 <= len(selected) <= 5:
            self.status.set("Select one to five rows.")
            return
        captured = datetime.now(timezone.utc).isoformat()
        selected = [dict(row, provider_selected_at=captured) for row in selected]
        self.clear()
        updates = queue.Queue()
        display_started = time.monotonic()
        first_visible = None

        def progress():
            nonlocal first_visible
            while not updates.empty():
                rows, completed, total = updates.get_nowait()
                self.render(rows)
                if first_visible is None:
                    first_visible = round((time.monotonic() - display_started) * 1000)
                self.status.set(f"{completed} of {total} checked. Ranking is provisional.")

        def ready(result):
            rows, self.metrics = result
            checked_at = datetime.now(timezone.utc).isoformat()
            for row in rows:
                row["checked_at"] = checked_at
            self.sessions = [r for r in rows if "process" in r]
            self.decision.set(recommendation(self.sessions))
            self.render(rows)
            self.update_shortlist()
            visible_ms = round((time.monotonic() - display_started) * 1000)
            self.metrics["first_visible_ms"] = first_visible if first_visible is not None else visible_ms
            self.metrics["final_visible_ms"] = visible_ms
            self.status.set(f"Comparison complete in {visible_ms / 1000:.1f}s. "
                            f"First results shown in {self.metrics['first_visible_ms'] / 1000:.1f}s. "
                            "Verify best match checks one piece.")
        self.run("Preparing selected torrents…",
                 lambda: compare_candidates(selected, self.check_network,
                                             lambda *event: updates.put(event), worker=self.worker), ready, progress)

    def verify(self):
        if self.busy or self.used or not self.sessions:
            return
        if not trial_candidates(self.sessions):
            self.status.set("Trial unavailable. None of the compared results has a known piece within 4 MiB.")
            return
        self.used = True
        started = time.monotonic()
        def ready(_):
            for row in self.sessions:
                row["checked_at"] = datetime.now(timezone.utc).isoformat()
            self.decision.set(recommendation(self.sessions))
            self.render(sorted(self.sessions,key=rank,reverse=True)+[r for r in self.rows if "error" in r])
            self.update_shortlist()
            elapsed = round((time.monotonic() - started) * 1000)
            trials = [r["trial"] for r in self.sessions if "trial" in r]
            if self.metrics is not None:
                self.metrics["verification_ms"] = elapsed
                self.metrics["inconclusive_trials"] = sum(t["Status"] == "inconclusive" for t in trials)
                self.metrics["first_verified_ms"] = (self.metrics.get("final_visible_ms", self.metrics["ranking_ms"]) + elapsed
                    if any(t["Status"] == "piece verified" for t in trials) else None)
            self.status.set(f"Verification finished in {elapsed / 1000:.1f}s. Select the result you want to add.")
        self.run("Verifying one advertised piece…",lambda:verify_best(self.sessions,self.check_network),ready)

    def add(self):
        selection = self.table.selection()
        if self.busy or len(selection)!=1:
            if not self.busy:
                self.status.set("Check exactly one result to add. Use Clear selection to start again.")
            return
        row = self.rows[int(selection[0])]
        if urlsplit(row["fileUrl"]).scheme not in ("https","http","magnet"):
            self.status.set("Unsupported download link.")
            return
        def ready(result):
            if self.shortlist is not None and add_message(result) != "qBittorrent declined the result.":
                self.shortlist["chosen"] = {"fileName":row["fileName"], "fileUrl":row["fileUrl"],
                    "hash":row.get("report", {}).get("hash"), "added_at":datetime.now(timezone.utc).isoformat()}
                self.update_shortlist()
            self.status.set(add_message(result))
        self.run("Adding selected result…",lambda:add_result(self.client, row, stopped="true"), ready)

    def save_shortlist(self):
        if self.busy:
            return
        selected = [self.rows[int(i)] for i in self.table.selection()]
        rows = selected if len(selected) >= 2 else self.rows if self.shortlist else selected
        if not 2 <= len(rows) <= 5:
            self.status.set("Check two to five acceptable releases to save a shortlist.")
            return
        destination = filedialog.asksaveasfilename(parent=self.root, title="Save shortlist",
            defaultextension=".json", initialfile="torrent-shortlist.json")
        if not destination:
            return
        case = comparison_input(rows, self.query.get())
        case.update(shortlist_version=1, chosen=self.shortlist.get("chosen") if self.shortlist else None)
        for row, observation in zip(rows, case["observations"]):
            observation.update(row.get("previous_observation", {}))
            if "checked_at" in row:
                transfer, availability = evidence(row)
                observation.update(checked_at=row["checked_at"], transfer=transfer, availability=availability)
        try:
            write_shortlist(destination, case)
        except OSError as exc:
            self.status.set(str(exc))
            return
        self.shortlist, self.shortlist_path = case, destination
        self.show_shortlist()
        self.status.set("Shortlist saved. Checks and your next choice will update this file.")

    def show_shortlist(self):
        chosen = self.shortlist.get("chosen")
        self.shortlist_status.set("Chosen · " + chosen["fileName"] if chosen else "No release chosen yet")

    def open_shortlist(self):
        if self.busy:
            return
        path = filedialog.askopenfilename(parent=self.root, title="Open shortlist", filetypes=[("Shortlist", "*.json")])
        if not path:
            return
        try:
            case, rows = read_shortlist(path)
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            self.status.set(str(exc))
            return
        self.clear()
        self.shortlist, self.shortlist_path = case, path
        self.query.delete(0, "end")
        self.query.insert(0, case.get("query", ""))
        self.choices = set(self.choice_keys(rows))
        self.render(rows)
        self.show_shortlist()
        self.status.set("Saved observations shown. Recheck alternatives for fresh evidence.")

    def recheck_alternatives(self):
        if self.busy or self.shortlist is None:
            return
        rows = [dict(candidate, previous_observation=observation)
                for candidate, observation in zip(self.shortlist["candidates"], self.shortlist["observations"])]
        self.render(rows)
        self.choices = set(self.row_choices)
        self.refresh_selection()
        self.compare()

    def update_shortlist(self):
        if self.shortlist is None:
            return
        for row in self.rows:
            if "checked_at" not in row:
                continue
            transfer, availability = evidence(row)
            for index, candidate in enumerate(self.shortlist["candidates"]):
                links = [row["fileUrl"]] + [source["fileUrl"] for source in row.get("sources", [])]
                if candidate["fileUrl"] in links:
                    self.shortlist["observations"][index] = {
                        key:row[key] for key in ("report", "trial", "error", "checked_at") if key in row}
                    self.shortlist["observations"][index].update(transfer=transfer, availability=availability)
        try:
            write_shortlist(self.shortlist_path, self.shortlist)
            self.show_shortlist()
        except OSError as exc:
            self.shortlist_status.set(f"Shortlist could not be saved · {exc}")
            self.status.set(f"Could not update shortlist · {exc}")

    def save_comparison(self):
        if self.busy:
            return
        selected = self.table.selection()
        rows = [self.rows[int(i)] for i in selected] if selected else self.rows if self.sessions else []
        try:
            case = comparison_input(rows, self.query.get())
            destination = filedialog.asksaveasfilename(parent=self.root, title="Save comparison",
                defaultextension=".json", initialfile="torrent-comparison.json",
                filetypes=[("Comparison data", "*.json")])
            if destination:
                Path(destination).write_text(json.dumps(case, indent=2, ensure_ascii=False)+"\n", encoding="utf-8")
                self.status.set("Comparison saved with original links, seed estimates and observations.")
        except (OSError, ValueError) as exc:
            self.status.set(str(exc))

    def inspect_files(self):
        selected=self.table.selection()
        if self.busy or len(selected)!=1:
            self.status.set("Select one result to inspect its files.")
            return
        try:
            messagebox.showinfo("Torrent files",metadata_details(self.rows[int(selected[0])]),parent=self.root)
        except ValueError as exc:
            self.status.set(str(exc))


if __name__ == "__main__":
    root = tk.Tk()
    Window(root)
    root.mainloop()








